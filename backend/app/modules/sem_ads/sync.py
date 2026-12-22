"""沃尔玛 SEM 同步的取数和写库（PR-SEM-1，Rocky 2026-12-01）。任务编排在任务中心的处理器里
（integration_sync/handlers/walmart_sem_sync.py），这里不管运行记录。

严格模式走 V3 公共网关，不回落 V4；共存模式仅未切店保留原线路。
只允许 parsing 里这四个路径（path_allowed），全部只读（报表请求只是生成报表）。

- 扣费记录：每页 200 条翻到最后一页，接口每次返回全部历史（2026-12-01 实测最早到 2025-11）。
  按「店铺 + 扣费时间」upsert；全部拉齐（条数 = totalCount）才把本次没再返回的旧行记
  missing_since（不删）。
- 效果报表：提交时带日期范围（rowFilters），范围记在请求行上；下载后按「店铺 + 日期 + 广告活动 +
  商品 ID」upsert，这个范围内本次没再出现的旧行记 missing_since，范围外的不动；空报表什么都不改。
- 临时故障重试（2026-12-14）：只读的三类调用（扣费记录翻页、查报表状态、下载报表）碰上
  网关没答复（WALMART_GATEWAY_UNAVAILABLE）或沃尔玛 5xx（TRANSIENT_HTTP），隔一会儿原样再发，
  最多再发 2 次（等 RETRY_WAITS 秒）；提交报表请求不重试（是新建，没答复时可能已经建了）。
  429 不重试（同店同小时限流，马上再发没用）。12-12～12-13 定时运行 5 次失败都是这两类一次性故障。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from typing import Any, Final
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.gateway import (
    Actor,
    GatewayError,
    WalmartGateway,
)
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.finance_walmart.routing import gateway_stores, uses_gateway
from app.modules.sem_ads.models import (
    WalmartSemBillingRecord,
    WalmartSemPerformanceDaily,
    WalmartSemReportRequest,
)
from app.modules.sem_ads.parsing import (
    BILLING_PATH,
    MAX_BILLING_PAGES,
    REPORT_DOWNLOAD_PATH,
    REPORT_QUERY,
    REPORT_REQUEST_PATH,
    REPORT_STATUS_PATH,
    BillingRow,
    PerformanceReport,
    billing_body,
    parse_billing_page,
    parse_report_csv,
    read_report_csv,
    report_body,
    request_id_of,
    request_status_of,
)
from app.modules.walmart_scf.persistence import DbWriteLedger

SOURCE_REF: Final = "primary"
READY: Final = "READY"
FAILED_STATUSES: Final = frozenset({"ERROR", "FAILED"})
REQUEST_ID_PATTERN: Final = re.compile(r"[A-Za-z0-9-]{1,128}")
GATEWAY_UNAVAILABLE: Final = "WALMART_GATEWAY_UNAVAILABLE"
TRANSIENT_HTTP: Final = frozenset({500, 502, 503, 504, 520, 522, 524})
RETRY_WAITS: Final = (15.0, 45.0)

# 和 call_walmart 同形：store_code, method, path, query=, body=, response_kind=
# → 带 status_code / data / zip_bytes / provider_error 的结果
WalmartCall = Callable[..., Any]


class SemSyncError(RuntimeError):
    """args[0] 是稳定错误码。"""


def _no_beat() -> None:
    return None


@dataclass(frozen=True, slots=True)
class Retry:
    """只读调用碰上临时故障时的重试：每次等之前先续租（beat 抛错就原样抛出，不再重发）。"""

    sleep: Callable[[float], None]
    beat: Callable[[], None] = _no_beat
    waits: tuple[float, ...] = RETRY_WAITS


def utc_now() -> datetime:
    return datetime.now(UTC)


def error_code(exc: BaseException) -> str:
    """稳定码（SemSyncError / SemParseError / GatewayRejected 的 args[0]）原样记；别的只记类名。"""
    text = str(exc.args[0]) if exc.args else ""
    if type(exc).__name__ in ("SemSyncError", "SemParseError", "GatewayRejected") and text:
        return text[:128]
    return type(exc).__name__


def path_allowed(path: str) -> bool:
    """只允许这四个路径；查状态的路径里请求号只能是字母、数字、短横线。"""
    if path in (BILLING_PATH, REPORT_REQUEST_PATH, REPORT_DOWNLOAD_PATH):
        return True
    prefix = REPORT_REQUEST_PATH + "/"
    return path.startswith(prefix) and REQUEST_ID_PATTERN.fullmatch(path[len(prefix) :]) is not None


def call(
    walmart: WalmartCall,
    store_code: str,
    method: str,
    path: str,
    *,
    query: Mapping[str, Any] | None = None,
    body: Any = None,
    response_kind: str = "json",
    retry: Retry | None = None,
) -> Any:
    """非 2xx 抛 SemSyncError：429 → WALMART_SEM_RATE_LIMITED（实测同店同小时第二次提交报表就是
    429，沃尔玛码 REQUEST_THRESHOLD_VIOLATED），其他 → WALMART_SEM_HTTP_<码>。

    给了 retry 且不是提交报表请求：网关没答复或 5xx（TRANSIENT_HTTP）时按 retry.waits 等完再发，
    次数用完仍失败就照常抛出最后一次的错误。"""
    if not path_allowed(path):
        raise SemSyncError("WALMART_SEM_PATH_NOT_ALLOWED")
    plan = retry if retry is not None and path != REPORT_REQUEST_PATH else None
    waits = plan.waits if plan is not None else ()
    result: Any = None
    for attempt in range(len(waits) + 1):
        last = attempt == len(waits)
        try:
            result = walmart(
                store_code,
                method,
                path,
                query=dict(query) if query is not None else None,
                body=body,
                response_kind=response_kind,
            )
        except Exception as error:
            if last or error_code(error) != GATEWAY_UNAVAILABLE:
                raise
        else:
            if last or getattr(result, "status_code", None) not in TRANSIENT_HTTP:
                break
        if plan is None:  # 不会到这里：没有 plan 时 waits 为空，第一次就是 last
            break
        plan.beat()
        plan.sleep(waits[attempt])
    code = getattr(result, "status_code", None)
    if code == 429:
        raise SemSyncError("WALMART_SEM_RATE_LIMITED")
    if not isinstance(code, int) or not 200 <= code < 300:
        raise SemSyncError(f"WALMART_SEM_HTTP_{code}")
    return result


@dataclass(slots=True)
class WriteCounts:
    rows: int = 0
    inserted: int = 0
    updated: int = 0
    missing: int = 0


# --------------------------------------------------------------------------- 扣费记录


@dataclass(slots=True)
class BillingFetch:
    rows: list[BillingRow]
    total_count: int

    @property
    def complete(self) -> bool:
        """拉齐 = 有行且行数等于接口给的总数（0 条不算拉齐：不当作"全部历史都没了"）。"""
        return bool(self.rows) and len(self.rows) == self.total_count


def fetch_billing(
    walmart: WalmartCall, store_code: str, *, retry: Retry | None = None
) -> BillingFetch:
    """翻完所有页。

    请求体 {"page": {"offset": 页码, "limit": 200}}（offset 实测是页码）。返回的页码和请求的
    不一致说明翻页参数不再生效，整店拒绝。扣费时间重复也拒绝（实测全量无重复）。
    是否拉齐由调用方看 complete：没拉齐不能算成功（#381 终审问题一）。"""
    rows: list[BillingRow] = []
    total_count = 0
    for page_no in range(MAX_BILLING_PAGES):
        result = call(
            walmart, store_code, "POST", BILLING_PATH, body=billing_body(page_no), retry=retry
        )
        page = parse_billing_page(result.data)
        if page.page_no != page_no:
            raise SemSyncError("WALMART_SEM_BILLING_PAGING_MISMATCH")
        total_count = page.total_count
        rows.extend(page.rows)
        if not page.rows or page_no + 1 >= page.total_pages:
            break
    else:
        raise SemSyncError("WALMART_SEM_BILLING_TOO_MANY_PAGES")
    if len({r.invoice_at for r in rows}) != len(rows):
        raise SemSyncError("WALMART_SEM_BILLING_DUPLICATE_ROW")
    return BillingFetch(rows=rows, total_count=total_count)


def has_billing(session: Session, *, store_id: str, source_ref: str = SOURCE_REF) -> bool:
    return (
        session.scalar(
            select(WalmartSemBillingRecord.id)
            .where(
                WalmartSemBillingRecord.source_account_ref == source_ref,
                WalmartSemBillingRecord.store_id == store_id,
            )
            .limit(1)
        )
        is not None
    )


def write_billing(
    session: Session,
    *,
    store_id: str,
    store_code: str,
    rows: list[BillingRow],
    complete: bool,
    now: datetime,
    source_ref: str = SOURCE_REF,
) -> WriteCounts:
    counts = WriteCounts(rows=len(rows))
    existing = {
        r.invoice_at: r
        for r in session.scalars(
            select(WalmartSemBillingRecord).where(
                WalmartSemBillingRecord.source_account_ref == source_ref,
                WalmartSemBillingRecord.store_id == store_id,
            )
        )
    }
    seen = set()
    for row in rows:
        seen.add(row.invoice_at)
        record = existing.get(row.invoice_at)
        if record is None:
            session.add(
                WalmartSemBillingRecord(
                    source_account_ref=source_ref,
                    store_id=store_id,
                    store_code=store_code,
                    invoice_at=row.invoice_at,
                    invoice_date=row.invoice_at.date(),
                    billing_date_from=row.billing_date_from,
                    billing_date_to=row.billing_date_to,
                    amount=row.amount,
                    kind=row.kind,
                    currency_code=row.currency_code,
                    status=row.status,
                    payment_mode=row.payment_mode,
                    row_hash=row.row_hash,
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
            counts.inserted += 1
            continue
        if record.row_hash != row.row_hash or record.missing_since is not None:
            record.billing_date_from = row.billing_date_from
            record.billing_date_to = row.billing_date_to
            record.amount = row.amount
            record.kind = row.kind
            record.currency_code = row.currency_code
            record.status = row.status
            record.payment_mode = row.payment_mode
            record.row_hash = row.row_hash
            record.missing_since = None
            counts.updated += 1
        record.store_code = store_code
        record.last_seen_at = now
    if complete:
        for invoice_at, record in existing.items():
            if invoice_at not in seen and record.missing_since is None:
                record.missing_since = now
                counts.missing += 1
    session.flush()
    return counts


# --------------------------------------------------------------------------- 效果报表


def latest_request(
    session: Session, *, store_id: str, source_ref: str = SOURCE_REF
) -> WalmartSemReportRequest | None:
    return session.scalars(
        select(WalmartSemReportRequest)
        .where(
            WalmartSemReportRequest.source_account_ref == source_ref,
            WalmartSemReportRequest.store_id == store_id,
        )
        .order_by(WalmartSemReportRequest.requested_at.desc())
        .limit(1)
        .with_for_update()
    ).first()


def submit_report(
    session: Session,
    walmart: WalmartCall,
    *,
    store_id: str,
    store_code: str,
    start: date,
    end: date,
    now: datetime,
    source_ref: str = SOURCE_REF,
) -> WalmartSemReportRequest:
    dispatch = walmart
    if isinstance(walmart, ProtectedSemCall):
        dispatch = partial(walmart, submission_key=_report_key(store_code, start, end, now))
    result = call(
        dispatch,
        store_code,
        "POST",
        REPORT_REQUEST_PATH,
        query=REPORT_QUERY,
        body=report_body(start, end),
    )
    request_id = request_id_of(result.data)
    if request_id is None or REQUEST_ID_PATTERN.fullmatch(request_id) is None:
        raise SemSyncError("WALMART_SEM_REPORT_REQUEST_ID_INVALID")
    request = WalmartSemReportRequest(
        source_account_ref=source_ref,
        store_id=store_id,
        store_code=store_code,
        request_id=request_id,
        status="submitted",
        walmart_status=request_status_of(result.data),
        requested_at=now,
        data_start_date=start,
        data_end_date=end,
    )
    session.add(request)
    session.flush()
    return request


def check_report(
    walmart: WalmartCall,
    request: WalmartSemReportRequest,
    *,
    now: datetime,
    retry: Retry | None = None,
) -> str | None:
    """查一次状态，写回请求行（不提交）。返回沃尔玛状态：RECEIVED / INPROGRESS / READY / ERROR。"""
    path = REPORT_STATUS_PATH.format(request_id=request.request_id)
    result = call(walmart, request.store_code, "GET", path, retry=retry)
    status = request_status_of(result.data)
    if isinstance(walmart, ProtectedSemCall):
        walmart.verify_report_receipt(request, result.data)
    request.walmart_status = status
    request.checked_at = now
    return status


def download_report(
    session: Session,
    walmart: WalmartCall,
    request: WalmartSemReportRequest,
    *,
    now: datetime,
    retry: Retry | None = None,
) -> WriteCounts:
    """下载、解析、写入，并把请求行记为 downloaded。解析失败抛错、不写任何数据。"""
    result = call(
        walmart,
        request.store_code,
        "GET",
        REPORT_DOWNLOAD_PATH,
        query={"requestId": request.request_id},
        response_kind="zip",
        retry=retry,
    )
    raw = getattr(result, "zip_bytes", None)
    if not raw:
        raise SemSyncError("WALMART_SEM_REPORT_DOWNLOAD_EMPTY")
    report = parse_report_csv(read_report_csv(raw))
    if request.data_start_date is None or request.data_end_date is None:
        raise SemSyncError("WALMART_SEM_REPORT_RANGE_MISSING")
    outside = [
        r
        for r in report.rows
        if not request.data_start_date <= r.report_date <= request.data_end_date
    ]
    if outside:
        raise SemSyncError("WALMART_SEM_REPORT_OUT_OF_RANGE")
    # 空报表（"No Content found"）不当作"这段时间没有花费"去清已有数据，什么都不改
    counts = WriteCounts()
    if report.rows:
        counts = write_report(
            session,
            store_id=request.store_id,
            store_code=request.store_code,
            report=report,
            start=request.data_start_date,
            end=request.data_end_date,
            request_id=request.request_id,
            now=now,
            source_ref=request.source_account_ref,
        )
    request.status = "downloaded"
    request.finished_at = now
    request.row_count = len(report.rows)
    request.csv_sha256 = report.csv_sha256
    request.error = None
    session.flush()
    return counts


def write_report(
    session: Session,
    *,
    store_id: str,
    store_code: str,
    report: PerformanceReport,
    start: date,
    end: date,
    request_id: str | None,
    now: datetime,
    source_ref: str = SOURCE_REF,
) -> WriteCounts:
    from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

    lock_sem_mart(session, source_ref, end)
    counts = WriteCounts(rows=len(report.rows))
    existing = {
        (r.report_date, r.campaign_id, r.item_id): r
        for r in session.scalars(
            select(WalmartSemPerformanceDaily).where(
                WalmartSemPerformanceDaily.source_account_ref == source_ref,
                WalmartSemPerformanceDaily.store_id == store_id,
                WalmartSemPerformanceDaily.report_date.between(start, end),
            )
        )
    }
    seen = set()
    for row in report.rows:
        seen.add(row.key)
        record = existing.get(row.key)
        if record is None:
            session.add(
                WalmartSemPerformanceDaily(
                    source_account_ref=source_ref,
                    store_id=store_id,
                    store_code=store_code,
                    report_date=row.report_date,
                    campaign_id=row.campaign_id,
                    campaign_name=row.campaign_name,
                    sku=row.sku,
                    item_id=row.item_id,
                    impressions=row.impressions,
                    clicks=row.clicks,
                    ad_spend=row.ad_spend,
                    sales=row.sales,
                    report_request_id=request_id,
                    row_hash=row.row_hash,
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
            counts.inserted += 1
            continue
        if record.row_hash != row.row_hash or record.missing_since is not None:
            record.campaign_name = row.campaign_name
            record.sku = row.sku
            record.impressions = row.impressions
            record.clicks = row.clicks
            record.ad_spend = row.ad_spend
            record.sales = row.sales
            record.row_hash = row.row_hash
            record.missing_since = None
            counts.updated += 1
        record.store_code = store_code
        record.report_request_id = request_id
        record.last_seen_at = now
    for key, record in existing.items():
        if key not in seen and record.missing_since is None:
            record.missing_since = now
            counts.missing += 1
    session.flush()
    return counts


_SEM_OPERATIONS = frozenset(
    {"sem_billing_history", "report_request_create", "report_request_status_get", "report_download"}
)


def _report_key(store_code: str, start: date, end: date, now: datetime) -> str:
    return "sem:report:" + sha256_hex(
        [store_code, start.isoformat(), end.isoformat(), now.astimezone(UTC).isoformat()]
    )


class ProtectedSemCall:
    """Typed adapter for the four existing SEM calls, never a generic URL proxy."""

    def __init__(
        self,
        gateway: WalmartGateway | None,
        session_factory: Callable[[], Session],
        *,
        migrated: frozenset[str] = frozenset({"*"}),
    ) -> None:
        self._migrated = migrated
        self._gateway = gateway
        self._dispatch_beat: Callable[[], None] | None = None
        self._session_factory = session_factory
        self._ledger = DbWriteLedger(session_factory)

    def routes_gateway(self, code: str) -> bool:
        return uses_gateway(self._migrated, code)

    def _production_gateway(self) -> WalmartGateway:
        if self._gateway is None:
            from app.modules.walmart_scf.persistence import build_production_gateway

            self._gateway = build_production_gateway(self._session_factory)
        return self._gateway

    def bind_heartbeat(self, beat: Callable[[], None]) -> None:
        """The governed task owns the lease; the adapter cannot renew it itself."""
        self._dispatch_beat = beat

    def _ensure_task_lease(self) -> None:
        if self._dispatch_beat is None:
            raise SemSyncError("WALMART_SEM_TASK_LEASE_REQUIRED")
        self._dispatch_beat()

    def __call__(
        self,
        store_code: str,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        body: Any = None,
        response_kind: str = "json",
        submission_key: str | None = None,
    ) -> Any:
        params = dict(query or {})
        key: str | None = None
        if method == "POST" and path == BILLING_PATH and response_kind == "json":
            operation = "sem_billing_history"
            # A true read-only query may retry; each dispatch needs its own grant.
            key = f"sem:billing:{store_code}:{uuid4().hex}"
        elif method == "POST" and path == REPORT_REQUEST_PATH and response_kind == "json":
            if params != REPORT_QUERY or submission_key is None:
                raise SemSyncError("WALMART_SEM_REPORT_SUBMISSION_REQUIRED")
            operation = "report_request_create"
            key = submission_key
        elif method == "GET" and path == REPORT_DOWNLOAD_PATH and response_kind == "zip":
            operation = "report_download"
        elif (
            method == "GET"
            and path.startswith(REPORT_REQUEST_PATH + "/")
            and path_allowed(path)
            and not params
            and response_kind == "json"
        ):
            operation = "report_request_status_get"
            params = {"requestId": path.rsplit("/", 1)[1]}
        else:
            raise SemSyncError("WALMART_SEM_PATH_NOT_ALLOWED")
        # Audit reference only, not owner authority. The cloud independently
        # authorizes the exact signed event before any POST.
        extra = {"approval_ref": key, "idempotency_key": key} if key else {}
        self._ensure_task_lease()
        try:
            if not self.routes_gateway(store_code):
                from app.integrations.walmart.generic_client import call_walmart

                return call_walmart(
                    store_code, method, path, query=query, body=body, response_kind=response_kind
                )
            gateway = self._production_gateway()
            actor = Actor.system(
                "walmart-sem-sync", operations=_SEM_OPERATIONS, store_codes=gateway.stores
            )
            # Each report attempt has a time-derived business key. Never let a
            # new timestamp bypass a previous uncertain submission for this store.
            if operation == "report_request_create" and self._ledger.has_open_for_actor(
                store_code=store_code,
                operation_key=operation,
                actor_uid=actor.uid,
            ):
                raise SemSyncError("WALMART_WRITE_PENDING_REVIEW")
            result = gateway.call(
                store_code, operation, actor=actor, params=params, body=body, **extra
            )
        except GatewayError as error:
            raise SemSyncError(error.code) from None
        finally:
            # If the lease was lost during a remote call, never publish its
            # result or proceed to a retry. The report ledger stays pending.
            self._ensure_task_lease()
        if operation == "report_request_create" and 200 <= result.status_code < 300:
            raw_id = result.data.get("requestId") if isinstance(result.data, dict) else None
            if not isinstance(raw_id, str) or not REQUEST_ID_PATTERN.fullmatch(raw_id):
                raise SemSyncError("WALMART_SEM_REPORT_REQUEST_ID_INVALID")
        return result

    def verify_report_receipt(self, request: WalmartSemReportRequest, data: Any) -> None:
        """Close only this persisted, authoritatively identified SEM report claim."""
        if not self.routes_gateway(request.store_code):
            return
        start, end = request.data_start_date, request.data_end_date
        if start is None or end is None:
            return
        key = _report_key(request.store_code, start, end, request.requested_at)
        attempt = self._ledger.pending_attempt(key)
        if attempt is None:
            return  # Already verified or created before cutover.
        prepared = reviewed_registry().prepare(
            "report_request_create", params=REPORT_QUERY, body=report_body(start, end)
        )
        expected = sha256_hex(
            {
                "method": prepared.method,
                "path": prepared.path,
                "params": dict(prepared.params or {}),
                "body": prepared.body,
            }
        )
        if (
            attempt.outcome != "unknown"
            or attempt.store_code != request.store_code
            or attempt.operation_key != "report_request_create"
            or attempt.request_sha256 != expected
            or not isinstance(data, dict)
            or data.get("requestId") != request.request_id
            or request_status_of(data) not in {"RECEIVED", "INPROGRESS", "READY", "ERROR", "FAILED"}
        ):
            raise SemSyncError("WALMART_SEM_REPORT_RECEIPT_UNVERIFIED")
        # A separate session must see the committed report identity before
        # releasing the claim; a flush in an uncommitted transaction is not enough.
        with self._session_factory() as session:
            stored = session.scalar(
                select(WalmartSemReportRequest.id).where(
                    WalmartSemReportRequest.store_id == request.store_id,
                    WalmartSemReportRequest.store_code == request.store_code,
                    WalmartSemReportRequest.source_account_ref == request.source_account_ref,
                    WalmartSemReportRequest.request_id == request.request_id,
                    WalmartSemReportRequest.requested_at == request.requested_at,
                    WalmartSemReportRequest.data_start_date == start,
                    WalmartSemReportRequest.data_end_date == end,
                )
            )
        if stored is None:
            raise SemSyncError("WALMART_SEM_REPORT_RECEIPT_UNVERIFIED")
        self._ensure_task_lease()
        try:
            self._ledger.resolve_checked(attempt, outcome="ok", evidence_ref=request.request_id)
        except GatewayError as error:
            raise SemSyncError(error.code) from None


def production_call() -> WalmartCall:
    migrated = gateway_stores("SEM")
    if not migrated:
        from app.integrations.walmart.generic_client import call_walmart

        return call_walmart

    from app.db.session import get_session_factory

    return ProtectedSemCall(None, get_session_factory(), migrated=migrated)


def production_store_codes(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    from app.integrations.walmart.gateway import reviewed_store_id_map

    return reviewed_store_id_map(environ)
