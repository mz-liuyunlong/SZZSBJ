"""把沃尔玛对账报表的每期打款额写到 mart_walmart_bill_periods（0097）。

一次同步：每家店 1 次「可用日期」+ 缺期和不完整期逐页补齐，只读 GET。
严格模式和并存模式下已选店走公共执行网关。仅允许 recon_payout.ALLOWED_PATHS。
- 只拉账单日 ≥ RECON_PAYOUT_START（2026-11-01）的期：10 月及以前已人工对完，不碰
  （Rocky 2026-11-26）。
- 每页先原样落 raw_walmart_recon_report_pages（RAW），再解析写期表。
- 每期先把原始页单独落 RAW（独立保存点，拉到就留下），再开第二个保存点解析写期表：解析失败只回滚
  期表改动，RAW 保留；各期独立提交（限流时这家店已拉到的 RAW 和已写的期也保留）。
- 领星比沃尔玛晚 1~3 天出账单：沃尔玛有、领星还没有这期的先跳过，下次再补。
- 这期已配对或审核过、应付变化 > 0.01：照改应付，追加一条 reset 审核事件退回待初审，任务结果列出。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.walmart_bills import payout_match as rules
from app.modules.walmart_bills.models import WalmartBillPeriod, WalmartReconReportPage
from app.modules.walmart_bills.payout_models import WalmartPayoutMatch, WalmartPayoutReviewEvent
from app.modules.walmart_bills.periods import period_status
from app.modules.walmart_bills.recon_evidence import DetailEvidence
from app.modules.walmart_bills.recon_payout import (
    ALLOWED_PATHS,
    RECON_DATES_PATH,
    RECON_FILE_PATH,
    RECON_PAGE_SIZE,
    SUMMARY_TYPE,
    PaymentSummary,
    ReconPayoutError,
    account_lines,
    extract_payment_summary,
    lingxing_payable,
    parse_available_dates,
    report_date_param,
    utc_now,
)

ENABLED_ENV: Final = "SZZSBJ_WALMART_RECON_PAYOUT_ENABLED"
# 只拉这一天起的账单日（Rocky 2026-11-26：10 月已人工对完，不拉、不改）
RECON_PAYOUT_START: Final = date(2026, 11, 1)
MAX_DATES_PER_STORE: Final = 40
MAX_PAGES_PER_REPORT: Final = 500
SOURCE_REF: Final = "primary"
TOLERANCE: Final = Decimal("0.01")
SYNC_ACTOR: Final = "walmart-recon-payout-sync"

# 和 call_walmart 同形：store_code, method, path, query=, response_kind=
# → 带 status_code / data / request_id 的结果
WalmartCall = Callable[..., Any]


@dataclass(slots=True)
class PeriodOutcome:
    report_date: date
    status: str  # written / skipped_no_period / reset / error
    error: str | None = None


@dataclass(slots=True)
class StoreOutcome:
    store_code: str
    periods: list[PeriodOutcome] = field(default_factory=list)
    error: str | None = None

    @property
    def written(self) -> int:
        return sum(1 for p in self.periods if p.status in ("written", "reset"))

    @property
    def reset(self) -> list[date]:
        return [p.report_date for p in self.periods if p.status == "reset"]

    @property
    def failed_periods(self) -> list[tuple[date, str]]:
        return [(p.report_date, p.error or "") for p in self.periods if p.status == "error"]


@dataclass(slots=True)
class ReconPayoutSyncResult:
    started_at: datetime
    finished_at: datetime | None = None
    stores: list[StoreOutcome] = field(default_factory=list)

    @property
    def written(self) -> int:
        return sum(s.written for s in self.stores)

    @property
    def failed(self) -> list[str]:
        return [s.store_code for s in self.stores if s.error]

    @property
    def reset(self) -> list[tuple[str, date]]:
        return [(s.store_code, d) for s in self.stores for d in s.reset]


def _error_code(exc: BaseException) -> str:
    """ReconPayoutError / GatewayRejected 的 args[0] 都是过滤过的稳定码；别的只记类名。"""
    text = str(exc.args[0]) if exc.args else ""
    if type(exc).__name__ in ("ReconPayoutError", "GatewayRejected") and text:
        return text[:128]
    return type(exc).__name__


def _get(call: WalmartCall, store_code: str, path: str, query: Mapping[str, Any]) -> Any:
    if path not in ALLOWED_PATHS:
        raise ReconPayoutError("WALMART_RECON_PATH_NOT_ALLOWED")
    result = call(store_code, "GET", path, query=dict(query), response_kind="json")
    code = getattr(result, "status_code", None)
    if code == 429:
        raise ReconPayoutError("WALMART_RECON_RATE_LIMITED")
    if code != 200:
        raise ReconPayoutError(f"WALMART_RECON_HTTP_{code}")
    return result


def _store_raw_page(
    session: Session,
    *,
    source_account_ref: str,
    store_id: str,
    store_code: str,
    report_date: date,
    page_offset: int,
    payload: Any,
    request_id: str | None,
    now: datetime,
) -> WalmartReconReportPage:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    existing = session.get(
        WalmartReconReportPage, (source_account_ref, store_id, report_date, page_offset)
    )
    page = WalmartReconReportPage(
        source_account_ref=source_account_ref,
        store_id=store_id,
        store_code=store_code,
        report_date=report_date,
        page_offset=page_offset,
        payload=payload,
        payload_bytes=len(body.encode("utf-8")),
        sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        request_id=request_id,
        received_at=now,
        previous_sha256=existing.sha256 if existing and existing.sha256 else None,
    )
    return session.merge(page)


def _period_is_in_review(session: Session, row: WalmartBillPeriod) -> bool:
    """有生效配对，或审核阶段不是待初审。"""
    matched = session.scalar(
        select(WalmartPayoutMatch.id)
        .where(
            WalmartPayoutMatch.source_account_ref == row.source_account_ref,
            WalmartPayoutMatch.store_id == row.store_id,
            WalmartPayoutMatch.report_key == row.report_key,
            WalmartPayoutMatch.undone_at.is_(None),
        )
        .limit(1)
    )
    if matched is not None:
        return True
    kinds = session.scalars(
        select(WalmartPayoutReviewEvent.kind)
        .where(
            WalmartPayoutReviewEvent.source_account_ref == row.source_account_ref,
            WalmartPayoutReviewEvent.store_id == row.store_id,
            WalmartPayoutReviewEvent.report_key == row.report_key,
        )
        .order_by(WalmartPayoutReviewEvent.seq_no)
    ).all()
    return rules.stage_of(kinds) != rules.STAGE_TODO


# 账期结束日期允许的差（天）；起始日期不比，见 apply_summary
PERIOD_END_TOLERANCE_DAYS = 3


def _verify_sparse_period(
    session: Session,
    row: WalmartBillPeriod,
    summary: PaymentSummary,
    evidence: DetailEvidence | None,
) -> None:
    from app.modules.settlement_profit.order_review.calc import month_is_closed
    from app.modules.settlement_profit.store_month.calc import try_lock

    if not (
        evidence
        and not summary.has_more
        and row.report_date == summary.report_date
        and row.currency_code == summary.currency_code
        and row.period_start_date == summary.period_start_date
        and summary.period_start_date
        and summary.period_end_date
        and row.period_end_date
        and summary.posted_date == summary.period_end_date
        and evidence.first
        and evidence.last
        and summary.period_start_date <= evidence.first <= evidence.last <= summary.period_end_date
        and summary.period_start_date
        <= row.period_end_date
        < summary.period_end_date
        <= row.report_date
        and row.walmart_total_payable is None
        and lingxing_payable(row) == row.amount_sum
        and evidence.matches(row, summary.total_payable)
    ):
        raise ReconPayoutError("WALMART_RECON_PERIOD_MISMATCH")
    month = row.report_date.replace(day=1)
    if not try_lock(session, row.store_id, month) or month_is_closed(
        session, store_id=row.store_id, bill_month=month
    ):
        raise ReconPayoutError("WALMART_RECON_MONTH_LOCKED")
    if row.payable_amount != summary.total_payable and _period_is_in_review(session, row):
        raise ReconPayoutError("WALMART_RECON_HISTORY_CHANGED")


def apply_summary(
    session: Session,
    row: WalmartBillPeriod,
    summary: PaymentSummary,
    *,
    now: datetime,
    evidence: DetailEvidence | None = None,
) -> bool:
    """写到这一期：应付 = 沃尔玛打款额，差额 = 沃尔玛 − 领星，状态按沃尔玛金额重算。

    结束日期差 > 3 天且无明细佐证，或币种和领星对不上就拒绝（ReconPayoutError）。起始日期不比：
    领星按账单里最早一笔交易定起始日，对账单带了计费区间更早的广告服务费时会比沃尔玛早，
    同一张对账单不该因此被拒（Rocky 2026-11-27）；两边起始日都存着，页面备注里写明。
    返回是否追加了 reset 事件。
    """
    if row.currency_code and summary.currency_code and row.currency_code != summary.currency_code:
        raise ReconPayoutError("WALMART_RECON_CURRENCY_MISMATCH")
    if (
        row.period_end_date
        and summary.period_end_date
        and abs((row.period_end_date - summary.period_end_date).days) > PERIOD_END_TOLERANCE_DAYS
    ):
        _verify_sparse_period(session, row, summary, evidence)
    before = row.payable_amount
    lingxing = lingxing_payable(row)
    row.walmart_total_payable = summary.total_payable
    row.walmart_diff = summary.total_payable - lingxing
    row.payable_source = "walmart"
    row.payable_amount = summary.total_payable
    row.walmart_period_start_date = summary.period_start_date
    row.walmart_period_end_date = summary.period_end_date
    row.walmart_posted_date = summary.posted_date
    row.walmart_account_rows = list(summary.account_rows)
    row.walmart_account_rows_complete = not summary.has_more
    row.walmart_synced_at = now
    row.status = period_status(valid_lines=row.line_count, payable=summary.total_payable)
    session.add(row)
    changed = abs(before - summary.total_payable) > TOLERANCE
    if changed and _period_is_in_review(session, row):
        session.add(
            WalmartPayoutReviewEvent(
                source_account_ref=row.source_account_ref,
                store_id=row.store_id,
                report_key=row.report_key,
                kind=rules.KIND_RESET,
                reason="沃尔玛对账报表打款额与原应付不一致，退回待初审",
                payload={
                    "payable_before": str(before),
                    "payable_after": str(summary.total_payable),
                },
                actor=SYNC_ACTOR,
            )
        )
        return True
    return False


def _digest(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _read_report(
    session: Session,
    *,
    call: WalmartCall,
    store_id: str,
    store_code: str,
    source_account_ref: str,
    report_date: date,
    now: datetime,
    resume: bool,
    cache_only: bool = False,
    evidence: DetailEvidence | None = None,
) -> PaymentSummary:
    # 同店同期仅一个写者。网络请求期间不锁业务行。
    if not session.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"recon:{source_account_ref}:{store_id}:{report_date}"},
    ):
        raise ReconPayoutError("WALMART_RECON_BUSY")
    key = (source_account_ref, store_id, report_date)
    generation: datetime | None = None
    summary: PaymentSummary | None = None
    lines: list[dict[str, Any]] = []
    seen: set[str] = set()
    offset = 0
    count = 0
    for _ in range(MAX_PAGES_PER_REPORT):
        cached = session.get(WalmartReconReportPage, (*key, offset))
        if cache_only and not offset and cached:
            generation = cached.received_at
        if (
            generation is not None
            and cached
            and cached.received_at == generation
            and cached.store_code == store_code
            and cached.sha256 == _digest(cached.payload)
        ):
            payload = cached.payload
            raw = cached
        else:
            if cache_only:
                raise ReconPayoutError("WALMART_RECON_CACHE_INCOMPLETE")
            result = _get(
                call,
                store_code,
                RECON_FILE_PATH,
                {
                    "reportDate": report_date_param(report_date),
                    "offset": offset,
                    "noOfRecords": RECON_PAGE_SIZE,
                },
            )
            payload = result.data
            # 每次重新读取首页。只有同一份首页和同一批次的连续前缀才可复用。
            generation = (
                cached.received_at
                if resume
                and offset == 0
                and cached
                and cached.store_code == store_code
                and cached.sha256 == _digest(payload)
                else None
            )
            with session.begin_nested():
                raw = _store_raw_page(
                    session,
                    source_account_ref=source_account_ref,
                    store_id=store_id,
                    store_code=store_code,
                    report_date=report_date,
                    page_offset=offset,
                    payload=payload,
                    request_id=getattr(result, "request_id", None),
                    now=utc_now(),
                )
        if offset == 0:
            summary = extract_payment_summary(report_date, payload)
        rows = payload.get("reportData") if isinstance(payload, dict) else None
        if (
            not isinstance(rows, list)
            or len(rows) > RECON_PAGE_SIZE
            or type(payload.get("totalRecords")) is not int
            or payload["totalRecords"] != len(rows)
            or any(not isinstance(r, dict) or not r.get("Transaction Type") for r in rows)
        ):
            raise ReconPayoutError("WALMART_RECON_REPORT_INVALID")
        fingerprint = _digest(rows)
        if fingerprint in seen or (
            offset and any(r["Transaction Type"] == SUMMARY_TYPE for r in rows)
        ):
            raise ReconPayoutError("WALMART_RECON_REPEATED_PAGE")
        seen.add(fingerprint)
        if evidence is not None:
            assert summary is not None
            evidence.collect(rows, summary.currency_code)
        lines.extend(account_lines(rows))
        count += len(rows)
        cursor = payload.get("nextOffset")
        if type(cursor) is int and cursor == -1 and rows:
            if not cache_only:
                raw.received_at = now
            assert summary is not None
            return replace(summary, account_rows=lines, page_rows=count, has_more=False)
        if not rows or type(cursor) is not int or not offset < cursor <= 2147483647:
            raise ReconPayoutError("WALMART_RECON_CURSOR_INVALID")
        if not cache_only:
            raw.received_at = now
        offset = cursor
    raise ReconPayoutError("WALMART_RECON_PAGE_LIMIT")


def _repair(row: WalmartBillPeriod, summary: PaymentSummary, now: datetime) -> None:
    """补齐历史证据，不重算应付、不变更配对或审核。"""
    if (
        row.walmart_total_payable != summary.total_payable
        or row.currency_code != summary.currency_code
        or row.walmart_period_start_date != summary.period_start_date
        or row.walmart_period_end_date != summary.period_end_date
        or row.walmart_posted_date != summary.posted_date
        or summary.account_rows[: len(row.walmart_account_rows)] != row.walmart_account_rows
    ):
        raise ReconPayoutError("WALMART_RECON_HISTORY_CHANGED")
    row.walmart_account_rows = summary.account_rows
    row.walmart_account_rows_complete = True
    row.walmart_synced_at = now


def _sync_store(
    session: Session,
    *,
    call: WalmartCall,
    store_id: str,
    store_code: str,
    source_account_ref: str,
    now: datetime,
    refresh_existing: bool,
    outcome: StoreOutcome,
    repair_date: date | None,
    commit_between_periods: bool,
) -> None:
    rows = session.scalars(
        select(WalmartBillPeriod).where(
            WalmartBillPeriod.source_account_ref == source_account_ref,
            WalmartBillPeriod.store_id == store_id,
            WalmartBillPeriod.report_date >= RECON_PAYOUT_START,
        )
    ).all()
    periods: dict[date, WalmartBillPeriod] = {}
    duplicated: set[date] = set()
    for row in rows:
        if row.report_date in periods:
            duplicated.add(row.report_date)
        periods[row.report_date] = row
    dates = parse_available_dates(
        _get(call, store_code, RECON_DATES_PATH, {"reportVersion": "v1"}).data
    )
    picked = [
        d
        for d in dates
        if d >= RECON_PAYOUT_START
        and d in periods
        and (
            (repair_date is None and (refresh_existing or periods[d].walmart_total_payable is None))
            or (
                (repair_date is None or repair_date == d)
                and periods[d].walmart_total_payable is not None
                and not periods[d].walmart_account_rows_complete
            )
        )
    ][-MAX_DATES_PER_STORE:]
    for index, report_date in enumerate(picked):
        # 发布一期的账户行后先释放行锁，再请求下一期，避免跨期持锁。
        if index and commit_between_periods:
            try:
                session.commit()
            except Exception as exc:
                session.rollback()
                outcome.periods[-1] = PeriodOutcome(
                    picked[index - 1], "error", f"COMMIT_FAILED:{type(exc).__name__}"
                )
                raise
        if report_date in duplicated:
            outcome.periods.append(
                PeriodOutcome(report_date, "error", "WALMART_RECON_DUPLICATE_PERIOD")
            )
            continue
        repair = periods[report_date].walmart_total_payable is not None and not refresh_existing
        try:
            snapshot = periods[report_date]
            expected_key = snapshot.report_key
            evidence = DetailEvidence()
            summary = _read_report(
                session,
                call=call,
                store_id=store_id,
                store_code=store_code,
                source_account_ref=source_account_ref,
                report_date=report_date,
                now=now,
                resume=not refresh_existing,
                evidence=evidence,
            )
            with session.begin_nested():
                current = session.scalars(
                    select(WalmartBillPeriod)
                    .where(
                        WalmartBillPeriod.source_account_ref == source_account_ref,
                        WalmartBillPeriod.store_id == store_id,
                        WalmartBillPeriod.report_date == report_date,
                    )
                    .execution_options(populate_existing=True)
                    .with_for_update()
                ).one()
                if current.report_key != expected_key:
                    raise ReconPayoutError("WALMART_RECON_HISTORY_CHANGED")
                reset = False
                if current.walmart_total_payable is not None and not refresh_existing:
                    if current.walmart_account_rows_complete:
                        raise ReconPayoutError("WALMART_RECON_ALREADY_COMPLETE")
                    _repair(current, summary, now)
                elif repair_date is not None or repair:
                    raise ReconPayoutError("WALMART_RECON_HISTORY_CHANGED")
                else:
                    reset = apply_summary(session, current, summary, now=now, evidence=evidence)
            outcome.periods.append(PeriodOutcome(report_date, "reset" if reset else "written"))
        except Exception as exc:
            code = _error_code(exc)
            outcome.periods.append(PeriodOutcome(report_date, "error", code))
            if code == "WALMART_RECON_RATE_LIMITED":
                raise


def sync_recon_payouts(
    session: Session,
    *,
    call: WalmartCall,
    store_codes: Mapping[str, str],
    source_account_ref: str = SOURCE_REF,
    now: datetime | None = None,
    refresh_existing: bool = False,
    commit_each_store: bool = True,
    repair_date: date | None = None,
) -> ReconPayoutSyncResult:
    """store_codes: 领星 store_id → 沃尔玛店铺编码（reviewed_store_id_map）。

    各期独立提交。可用日期拉不到 / 限流 → 这家店记错误停止，已落的 RAW 和已写的期保留，
    其他店照常。
    """
    if repair_date is not None and refresh_existing:
        raise ValueError("repair_date excludes refresh_existing")
    now = now or utc_now()
    result = ReconPayoutSyncResult(started_at=now)
    for store_id, store_code in sorted(store_codes.items(), key=lambda item: item[1]):
        outcome = StoreOutcome(store_code=store_code)
        result.stores.append(outcome)
        try:
            _sync_store(
                session,
                call=call,
                store_id=store_id,
                store_code=store_code,
                source_account_ref=source_account_ref,
                now=now,
                refresh_existing=refresh_existing,
                outcome=outcome,
                repair_date=repair_date,
                commit_between_periods=commit_each_store,
            )
        except Exception as exc:
            outcome.error = _error_code(exc)
        if commit_each_store:
            try:
                session.commit()
            except Exception as exc:
                session.rollback()
                outcome.error = outcome.error or f"COMMIT_FAILED:{type(exc).__name__}"
                if outcome.periods and outcome.periods[-1].status != "error":
                    outcome.periods.pop()
    result.finished_at = utc_now()
    return result


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(ENABLED_ENV, "").strip() == "1"


def production_call() -> WalmartCall:
    from functools import cache

    from app.integrations.walmart.gateway import Actor, GatewayError
    from app.integrations.walmart.generic_client import call_walmart
    from app.modules.finance_walmart.routing import gateway_stores, uses_gateway

    migrated = gateway_stores("RECON")
    if not migrated:
        return call_walmart

    @cache
    def production_gateway() -> Any:
        from app.db.session import get_session_factory
        from app.modules.walmart_scf.persistence import build_production_gateway

        return build_production_gateway(get_session_factory())

    operations = {
        RECON_DATES_PATH: "recon_report_dates",
        RECON_FILE_PATH: "recon_report_json",
    }

    def protected_call(
        store_code: str,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any],
        response_kind: str,
    ) -> Any:
        operation = operations.get(path)
        if method != "GET" or operation is None or response_kind != "json":
            raise ReconPayoutError("WALMART_RECON_PATH_NOT_ALLOWED")
        if not uses_gateway(migrated, store_code):
            return call_walmart(store_code, method, path, query=query, response_kind=response_kind)
        try:
            gateway = production_gateway()
            actor = Actor.system(
                "walmart-finance-recon", operations=operations.values(), store_codes=gateway.stores
            )
            return gateway.call(store_code, operation, actor=actor, params=query)
        except GatewayError as error:
            # No fallback to V4; preserve the stable error for the existing sync results.
            raise ReconPayoutError(error.code) from None

    return protected_call


def production_store_codes(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    from app.integrations.walmart.gateway import reviewed_store_id_map

    return reviewed_store_id_map(environ)
