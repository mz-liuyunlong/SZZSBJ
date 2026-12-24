"""沃尔玛账单同步（领星 statement/list）：原始响应先落原始层，再写明细表，最后重算每期汇总。

只读接口，按店、按「交易日期」时间段、每页 200 条翻页。默认关闭，手动 / 每周定时 / 回填触发。
- 手动、定时：重拉最近 35 天（上海日期）。回填：用任务里给定的时间段，最早到 2026-03-01。
- 一个时间段按自然月切开；某段条数超过翻页上限就对半再切。
- 每段拉完、条数对得上，才把「这段时间里以前有、这次没有」的明细标成 missing（不删），
  被标的明细所在的期也一起重算（整期都没了 → 作废、金额归 0）。
- 某段领星返回 0 条、但库里这段日期原来有有效明细：不当作「全没了」，整店失败
  （SYNC_WALMART_BILL_EMPTY_UNEXPECTED），什么都不标。
- 领星只在账单生成后才给出明细；一期账单可能横跨 35 天以上，所以发现新账单的明细一直延伸到
  窗口最早几天，就自动往前补拉一个月，直到这期账单的明细不再出现（最多补 12 次）。
  往前补的段里新出现、账单日落在本次窗口里的账单也一起接着追；账单日在窗口之前的旧账单不追。
- 一个店的明细写入、missing 标记、期汇总重算和这个店的原始响应 / 分页记录都在一个保存点里，
  店拉完才一起提交；某一页出错（请求失败、条数中途变化、一行不合法等）整店回滚，明细表和期汇总
  保持这次同步前的样子，只留一条失败的分页记录（带错误码，有响应的话连同那一页的原始响应）。
  一个店失败不影响其他店，但整次任务记为失败。
- 心跳用独立 session 续锁（执行层传入 _heartbeat_data_pages_lock），不提交这里的业务事务；店内若有人
  提交业务 session 会被拒绝（SYNC_WALMART_BILL_COMMIT_INSIDE_STORE），按单店失败整店回滚。续锁失败
  （锁丢失）整个任务中止，不再拉下一个店。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from pydantic import JsonValue
from sqlalchemy import and_, event, exists, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, SessionTransaction

from app.core.config import AppEnvironment, Settings, get_settings
from app.integrations.lingxing.client import LingxingRawEnvelope, LingxingReadonlyClient
from app.integrations.lingxing.security import canonical_json, redact_json, redact_text
from app.integrations.lingxing.token_manager import get_shared_lingxing_token_manager
from app.modules.integration_sync.models import (
    ApiRawBlob,
    ApiRawRequestRef,
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    IntegrationSyncRunWorkItem,
    RawRetentionPolicy,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.walmart_bill_catalog import (
    WALMART_BILL_EARLIEST_DATE,
    WALMART_BILL_MAX_EXTENSIONS,
    WALMART_BILL_ROLLING_DAYS,
    WALMART_BILL_SYNC_SPEC,
)
from app.modules.settlement_profit.order_review.calc_inputs import BILL_CALC_COLUMNS
from app.modules.walmart_bills.models import WalmartBillLine
from app.modules.walmart_bills.parsing import (
    BillRowError,
    bill_page,
    line_key,
    parse_bill_row,
    provider_code,
)
from app.modules.walmart_bills.periods import PeriodRefreshError, refresh_periods
from app.modules.warehouse_wfs.store_discovery import (
    WfsStoreDiscoveryError,
    discover_walmart_stores,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)
EARLIEST = date.fromisoformat(WALMART_BILL_EARLIEST_DATE)
MAX_PAGE_SIZE = 200
MAX_PAGES = 1000
# 新账单最早一笔明细落在窗口开头这么多天以内，就认为它可能还延伸到窗口之前。
EDGE_DAYS = 7
EXTENSION_DAYS = 31


def utc_now() -> datetime:
    return datetime.now(UTC)


class WalmartBillSyncError(RuntimeError):
    """Safe sync error without provider payloads or credentials."""


class WalmartBillPageClient(Protocol):
    def fetch_walmart_bill_page(
        self,
        *,
        store_id: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope: ...


@dataclass(frozen=True, slots=True)
class WalmartBillSyncResult:
    run_id: UUID
    status: str
    stores_total: int
    stores_failed: int
    periods_refreshed: int
    # 本次同步成功的店铺：执行层只对这些店触发订单审核重算（#373 复审 P3-5）
    succeeded_store_ids: tuple[str, ...] = ()
    # 成功的店里，对订单审核计算来说明细真的变了的 (店铺, reportKey)：新出现、消失、
    # 消失后又出现、计算读的列变了（重算修复 P0-01）。执行层只重算这些期，不再整店全量。
    changed_periods: tuple[tuple[str, str], ...] = ()
    # 和各店明细一起提交进重算队列的期数（评审 P1-1）；执行层据此踢任务
    enqueued: int = 0


class _LeaseLost(Exception):  # noqa: N818 - 内部信号，不对外
    """心跳续锁失败：整个任务中止，不当成单店失败。"""

    def __init__(self, original: BaseException) -> None:
        super().__init__(str(original))
        self.original = original


@dataclass(slots=True)
class _Failure:
    """店失败时要留下的那一页：保存点回滚后重新记一条失败记录。"""

    code: str
    start: date
    end: date
    page_no: int
    offset: int
    page_size: int
    envelope: LingxingRawEnvelope | None = None
    # 没拿到响应时（请求阶段抛异常）留下异常类型名，让任务中心看得出是超时还是连不上。
    detail: str | None = None


PROVIDER_MESSAGE_MAX = 500


def provider_error_fields(
    envelope: LingxingRawEnvelope | None, detail: str | None = None
) -> tuple[int | None, str | None, str | None]:
    """从失败那一页的响应里取 (HTTP 状态, 上游返回码, 脱敏截断后的 message)。

    上游返回码优先用领星响应体里的 code；没有响应体（HTTP 错 / 非 JSON）时用客户端的
    error_code（HTTP_ERROR / INVALID_JSON / AUTH_ERROR ...）。message 先脱敏再截断，
    不放任何请求参数。

    领星那一页本身是成功的（总数变了、行解析不过、空响应、行数超页）属于本地校验失败，
    不是上游失败：只留 HTTP 状态，返回码和 message 都为空，免得显示成「领星码 0 / success」。
    """
    if envelope is None:
        return None, None, _clip(detail)
    if envelope.is_success:
        return envelope.response_code, None, None
    code: str | None = None
    message: str | None = None
    body = envelope.response_json
    if isinstance(body, dict):
        raw_code = body.get("code")
        if isinstance(raw_code, int | str) and not isinstance(raw_code, bool):
            code = str(raw_code)
        for key in ("message", "msg", "error_msg", "errorMessage"):
            raw_message = body.get(key)
            if isinstance(raw_message, str) and raw_message.strip():
                message = raw_message
                break
    if code is None and envelope.error_code:
        code = envelope.error_code
    if message is None:
        message = envelope.error_message or detail
    return envelope.response_code, _clip(code, 64), _clip(message)


def _clip(value: str | None, limit: int = PROVIDER_MESSAGE_MAX) -> str | None:
    if value is None:
        return None
    text = redact_text(value).strip()
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(slots=True)
class _Segment:
    """一个店、一个时间段这次实际拉到的东西。"""

    first_posted: dict[str, date] = field(default_factory=dict)  # reportKey -> 最早交易日期
    keys: set[str] = field(default_factory=set)
    report_dates: dict[str, date] = field(default_factory=dict)  # reportKey -> 账单日
    changed: set[str] = field(default_factory=set)  # 对计算来说明细真的变了的 reportKey


def walmart_bill_response_succeeded(
    endpoint: str,
    response: httpx.Response,
    payload: JsonValue,
) -> bool:
    del response
    return endpoint == WALMART_BILL_SYNC_SPEC.endpoint_path and bill_page(payload) is not None


@contextmanager
def walmart_bill_client() -> Iterator[LingxingReadonlyClient]:
    settings = get_settings()
    _require_runtime(settings)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    client = LingxingReadonlyClient(
        settings,
        token_provider=get_shared_lingxing_token_manager(settings),
        success_evaluator=walmart_bill_response_succeeded,
    )
    try:
        yield client
    finally:
        client.close()


def _require_runtime(settings: Settings) -> None:
    if settings.app_env is AppEnvironment.TEST or not settings.lingxing_enable_real_calls:
        raise WalmartBillSyncError("SYNC_WALMART_BILL_RUNTIME_NOT_AUTHORIZED")


def rolling_window(now: datetime, days: int = WALMART_BILL_ROLLING_DAYS) -> tuple[date, date]:
    """最近 days 天（含今天，上海日期）。"""
    end = now.astimezone(SHANGHAI).date()
    return max(EARLIEST, end - timedelta(days=days - 1)), end


def _in_window(report_date: date | None, start: date, end: date) -> bool:
    return report_date is not None and start <= report_date <= end


def month_segments(start: date, end: date) -> list[tuple[date, date]]:
    """按自然月切开，旧到新。"""
    segments: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        next_month = (cursor.replace(day=1) + timedelta(days=32)).replace(day=1)
        segment_end = min(end, next_month - timedelta(days=1))
        segments.append((cursor, segment_end))
        cursor = segment_end + timedelta(days=1)
    return segments


def _local_date(value: datetime) -> date:
    if value.tzinfo is None:
        return value.date()
    return value.astimezone(SHANGHAI).date()


class LingxingWalmartBillSyncHandler:
    handler_key = WALMART_BILL_SYNC_SPEC.handler_key

    def __init__(
        self,
        session: Session,
        *,
        client: WalmartBillPageClient | None = None,
        heartbeat: Callable[[], None] | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)
        self._client = client
        self.heartbeat = heartbeat or (lambda: None)
        self._now = now
        self._failure: _Failure | None = None
        self._in_store = False
        self._changed: set[tuple[str, str]] = set()
        self._store_changed: set[str] = set()
        self._enqueued = 0

    # ------------------------------------------------------------------ 入口

    def execute(
        self,
        run: IntegrationSyncRun,
        interface: IntegrationInterface,
    ) -> WalmartBillSyncResult:
        config, policy = self._preflight(run, interface)
        start, end = self._window(run)
        try:
            stores = discover_walmart_stores(
                self.session, source_account_ref=run.source_account_ref
            )
        except WfsStoreDiscoveryError as exc:
            raise WalmartBillSyncError("SYNC_WALMART_BILL_NO_STORES") from exc
        page_size = config.page_size or WALMART_BILL_SYNC_SPEC.default_page_size
        max_pages = config.max_pages or WALMART_BILL_SYNC_SPEC.default_max_pages
        if not 1 <= page_size <= MAX_PAGE_SIZE or not 1 <= max_pages <= MAX_PAGES:
            raise WalmartBillSyncError("SYNC_WALMART_BILL_PAGINATION_INVALID")
        names = {store.store_id: store.store_name for store in stores}

        failed = 0
        periods = 0
        succeeded: list[str] = []
        guard = self._refuse_commit_inside_store
        event.listen(self.session, "before_commit", guard)
        try:
            with self._client_context() as client:
                for store in stores:
                    written = self._run_store(
                        run, client, policy, store.store_id, start, end, page_size, max_pages, names
                    )
                    if written is None:
                        failed += 1
                    else:
                        periods += written
                        succeeded.append(store.store_id)
        finally:
            event.remove(self.session, "before_commit", guard)
            self._in_store = False

        run.finished_at = utc_now()
        if failed == 0:
            run.status = "succeeded"
        else:
            run.status = "failed"
            run.error_code = (
                "SYNC_WALMART_BILL_ALL_STORES_FAILED"
                if failed == len(stores)
                else "SYNC_WALMART_BILL_STORE_PARTIAL"
            )
            run.error_message = f"沃尔玛账单同步有 {failed} 个店铺未完成"
        self.session.commit()
        return WalmartBillSyncResult(
            run_id=run.id,
            status=run.status,
            stores_total=len(stores),
            stores_failed=failed,
            periods_refreshed=periods,
            succeeded_store_ids=tuple(succeeded),
            changed_periods=tuple(sorted(self._changed)),
            enqueued=self._enqueued,
        )

    def _client_context(self) -> AbstractContextManager[WalmartBillPageClient]:
        if self._client is not None:
            return _provided_client(self._client)
        return walmart_bill_client()

    def _preflight(
        self,
        run: IntegrationSyncRun,
        interface: IntegrationInterface,
    ) -> tuple[IntegrationSyncConfig, RawRetentionPolicy]:
        spec = WALMART_BILL_SYNC_SPEC
        if (
            run.provider != "lingxing"
            or run.interface_key != spec.interface_key
            or run.trigger_type not in {"manual", "schedule", "retry", "backfill"}
            or run.config_id is None
            or interface.endpoint_path != spec.endpoint_path
            or interface.handler_key != spec.handler_key
            or not interface.outbound_enabled
        ):
            raise WalmartBillSyncError("SYNC_WALMART_BILL_EXECUTION_NOT_AUTHORIZED")
        config = self.repository.get_config(run.config_id, frozenset({run.source_account_ref}))
        policy = self.repository.get_retention_policy(spec.retention_policy_key)
        if config is None or policy is None or not config.is_enabled:
            raise WalmartBillSyncError("SYNC_WALMART_BILL_GOVERNANCE_DISABLED")
        return config, policy

    def _window(self, run: IntegrationSyncRun) -> tuple[date, date]:
        if run.window_start is not None and run.window_end is not None:
            # 回填：window_end 是开区间的时间点，取它前一刻所在的上海日期。
            start = max(EARLIEST, _local_date(run.window_start))
            end = _local_date(run.window_end - timedelta(microseconds=1))
        else:
            start, end = rolling_window(self._now())
        if start > end:
            raise WalmartBillSyncError("SYNC_WALMART_BILL_WINDOW_INVALID")
        return start, end

    # ------------------------------------------------------------------ 一个店

    def _run_store(
        self,
        run: IntegrationSyncRun,
        client: WalmartBillPageClient,
        policy: RawRetentionPolicy,
        store_id: str,
        start: date,
        end: date,
        page_size: int,
        max_pages: int,
        names: dict[str, str | None],
    ) -> int | None:
        """一个店一个保存点：成功返回重算的期数，失败整店回滚、返回 None。

        心跳由执行层用独立 session 续锁（不提交这里的业务事务）；万一有人在店内提交业务 session，
        _refuse_commit_inside_store 会拒绝，这个店按失败整店回滚，不会把一半的数据提交出去。
        续锁失败（_LeaseLost）不是单店失败：回滚后把原异常往外抛，整个任务中止，不再拉下一个店。
        """
        self.session.commit()
        self._failure = None
        savepoint = self.session.begin_nested()
        self._in_store = True
        self._store_changed = set()
        try:
            keys = self._sync_store(
                run,
                client,
                policy,
                store_id=store_id,
                start=start,
                end=end,
                page_size=page_size,
                max_pages=max_pages,
            )
            from app.modules.wfs_fees.period_review import active_rules, match_late_bills
            from app.modules.wfs_fees.service import SOURCE_REF, lock_store

            reconcile = run.source_account_ref == SOURCE_REF and bool(active_rules(self.session))
            if reconcile:
                lock_store(self.session, store_id)
            written = refresh_periods(
                self.session,
                source_account_ref=run.source_account_ref,
                keys={(store_id, key) for key in keys},
                store_names=names,
                run_id=run.id,
            )
            if reconcile:
                match_late_bills(self.session, store_id, set(keys))
            # 评审 P1-1：明细真的变了的期在这家店的保存点里写进重算队列，和明细一起提交；整店
            # 回滚时一起撤掉，下次同步还会判出变化
            from app.modules.settlement_profit.tasks import enqueue_changed_bill_periods

            enqueued = enqueue_changed_bill_periods(
                self.session,
                store_id=store_id,
                period_keys=self._store_changed,
                reason="walmart_bill_sync",
            )
            self._in_store = False
            savepoint.commit()
            self.session.commit()
            self._enqueued += enqueued
            # 整店成功才算数；失败整店回滚，这个店的变化和入队一起撤掉
            self._changed |= {(store_id, key) for key in self._store_changed}
            return written
        except _LeaseLost as lost:
            self._in_store = False
            self._rollback_store(savepoint)
            raise lost.original from None
        except Exception as exc:
            # 整店回滚：明细、missing 标记、期汇总、这个店的分页记录都回到同步前。
            self._in_store = False
            self._rollback_store(savepoint)
            self._record_store_failure(run, policy, store_id, exc)
            return None

    def _rollback_store(self, savepoint: SessionTransaction) -> None:
        if savepoint.is_active:
            savepoint.rollback()
        else:
            self.session.rollback()

    def _refuse_commit_inside_store(self, _session: Session) -> None:
        if self._in_store:
            raise WalmartBillSyncError("SYNC_WALMART_BILL_COMMIT_INSIDE_STORE")

    def _beat(self) -> None:
        """续锁。店内不许提交业务事务（会被拒绝 → 单店失败）；续锁本身失败 → 整个任务中止。"""
        try:
            self.heartbeat()
        except WalmartBillSyncError:
            raise
        except Exception as exc:
            raise _LeaseLost(exc) from exc

    def _sync_store(
        self,
        run: IntegrationSyncRun,
        client: WalmartBillPageClient,
        policy: RawRetentionPolicy,
        *,
        store_id: str,
        start: date,
        end: date,
        page_size: int,
        max_pages: int,
    ) -> set[str]:
        touched: set[str] = set()
        first_posted: dict[str, date] = {}
        for segment_start, segment_end in month_segments(start, end):
            segment = self._collect(
                run,
                client,
                policy,
                store_id=store_id,
                start=segment_start,
                end=segment_end,
                page_size=page_size,
                max_pages=max_pages,
            )
            touched |= segment.keys
            self._store_changed |= segment.changed
            for key, posted in segment.first_posted.items():
                first_posted[key] = min(posted, first_posted.get(key, posted))

        # 往前补：只追「最早一笔落在窗口开头 EDGE_DAYS 天以内」的账单。
        chasing = {
            key for key, posted in first_posted.items() if posted < start + timedelta(EDGE_DAYS)
        }
        cursor = start
        for _ in range(WALMART_BILL_MAX_EXTENSIONS):
            if not chasing or cursor <= EARLIEST:
                break
            segment_end = cursor - timedelta(days=1)
            segment_start = max(EARLIEST, segment_end - timedelta(days=EXTENSION_DAYS - 1))
            segment = self._collect(
                run,
                client,
                policy,
                store_id=store_id,
                start=segment_start,
                end=segment_end,
                page_size=page_size,
                max_pages=max_pages,
            )
            touched |= segment.keys
            self._store_changed |= segment.changed
            # 往前补到的段里新冒出来的账单，账单日落在本次窗口 [start, end] 里的也要接着追
            # （2026-11-11：回填从 10-01 起，10-06 那期是在往前补的段里才出现的，只追原来那批
            # 会停在 8 月 31 日，漏掉 8 月中旬的退款 / 扣费）。账单日在窗口之前或之后的不追，
            # 免得去拉本次范围以外的账单；已经在追的照旧追，不受这条限制。
            chasing = {
                key
                for key, posted in segment.first_posted.items()
                if (key in chasing or _in_window(segment.report_dates.get(key), start, end))
                and posted < segment_start + timedelta(EDGE_DAYS)
            }
            cursor = segment_start
        return touched

    def _collect(
        self,
        run: IntegrationSyncRun,
        client: WalmartBillPageClient,
        policy: RawRetentionPolicy,
        *,
        store_id: str,
        start: date,
        end: date,
        page_size: int,
        max_pages: int,
    ) -> _Segment:
        """拉一个时间段；条数超过翻页上限就对半切。拉完才做「消失标记」。"""
        segment = _Segment()
        seen: dict[str, int] = {}
        started_at = utc_now()
        offset = 0
        expected: int | None = None
        for page_no in range(1, max_pages + 1):
            work = self._start_work_item(run, store_id, start, end, page_no, offset, page_size)
            self._beat()
            try:
                envelope = client.fetch_walmart_bill_page(
                    store_id=store_id,
                    offset=offset,
                    length=page_size,
                    page_no=page_no,
                    start_date=start,
                    end_date=end,
                    source_account_ref=run.source_account_ref,
                    run_id=str(run.id),
                    work_item_id=str(work.id),
                )
                raw_ref = self._persist_raw(run, work, policy, envelope, store_id, start, end)
            except Exception as exc:
                self._failure = _Failure(
                    "SYNC_WALMART_BILL_REQUEST_FAILED",
                    start,
                    end,
                    page_no,
                    offset,
                    page_size,
                    detail=type(exc).__name__,
                )
                raise WalmartBillSyncError("SYNC_WALMART_BILL_REQUEST_FAILED") from exc
            failure = _Failure("", start, end, page_no, offset, page_size, envelope)
            page = bill_page(envelope.response_json) if envelope.is_success else None
            if page is None or len(page.rows) > page_size:
                self._fail(failure, "SYNC_WALMART_BILL_RESPONSE_FAILED")
            if expected is None:
                expected = page.total_count
                if expected > max_pages * page_size:
                    self._finish_work(run, work, len(page.rows))
                    if start == end:
                        raise WalmartBillSyncError("SYNC_WALMART_BILL_DAY_PAGE_LIMIT")
                    middle = start + timedelta(days=(end - start).days // 2)
                    first = self._collect(
                        run,
                        client,
                        policy,
                        store_id=store_id,
                        start=start,
                        end=middle,
                        page_size=page_size,
                        max_pages=max_pages,
                    )
                    second = self._collect(
                        run,
                        client,
                        policy,
                        store_id=store_id,
                        start=middle + timedelta(days=1),
                        end=end,
                        page_size=page_size,
                        max_pages=max_pages,
                    )
                    return _merge(first, second)
            elif page.total_count != expected:
                self._fail(failure, "SYNC_WALMART_BILL_TOTAL_CHANGED")
            try:
                parsed = [
                    parse_bill_row(
                        row,
                        expected_store_id=store_id,
                        window_start=start,
                        window_end=end,
                    )
                    for row in page.rows
                ]
            except BillRowError as exc:
                self._fail(failure, exc.code, exc)
            for line in parsed:
                # 同一时间段里组合键撞上的（领星确实会返回完全相同的两笔），按出现顺序编号。
                base = line.pop("identity_base")
                seen[base] = seen.get(base, 0) + 1
                line["line_key"] = line_key(base, seen[base])
                key = line["report_key"]
                segment.keys.add(key)
                posted = line["posted_date"]
                segment.first_posted[key] = min(posted, segment.first_posted.get(key, posted))
                segment.report_dates[key] = line["report_date"]
            segment.changed |= self._changed_report_keys(run, store_id, parsed)
            written = self._upsert(run, raw_ref, parsed)
            run.records_seen += len(page.rows)
            run.records_written += written
            self._finish_work(run, work, len(page.rows))
            offset += len(page.rows)
            if not page.rows or offset >= expected:
                break
        if expected is None or offset < expected:
            raise WalmartBillSyncError("SYNC_WALMART_BILL_INCOMPLETE")
        if expected == 0 and self._has_valid_lines(run, store_id, start, end):
            # 领星这段一条都没给、库里却有：多半是领星那边临时出问题，不能当成「全被删了」。
            self._fail(failure, "SYNC_WALMART_BILL_EMPTY_UNEXPECTED")
        missing = self._mark_missing(run, store_id, start, end, started_at)
        segment.keys |= missing
        segment.changed |= missing
        return segment

    def _fail(self, failure: _Failure, code: str, cause: BaseException | None = None) -> None:
        failure.code = code
        self._failure = failure
        raise WalmartBillSyncError(code) from cause

    def _has_valid_lines(
        self, run: IntegrationSyncRun, store_id: str, start: date, end: date
    ) -> bool:
        return bool(
            self.session.scalar(
                select(
                    exists().where(
                        WalmartBillLine.source_account_ref == run.source_account_ref,
                        WalmartBillLine.store_id == store_id,
                        WalmartBillLine.posted_date >= start,
                        WalmartBillLine.posted_date <= end,
                        WalmartBillLine.delete_flag == 0,
                        WalmartBillLine.missing_since.is_(None),
                    )
                )
            )
        )

    def _record_store_failure(
        self,
        run: IntegrationSyncRun,
        policy: RawRetentionPolicy,
        store_id: str,
        exc: Exception,
    ) -> None:
        """保存点回滚后补一条失败的分页记录；有那一页的响应就连原始响应一起留下。"""
        failure = self._failure
        if failure is not None and failure.code:
            code = failure.code
        elif isinstance(exc, WalmartBillSyncError | PeriodRefreshError):
            code = str(exc)
        else:
            code = "SYNC_WALMART_BILL_STORE_FAILED"
        try:
            if failure is None:
                # 不是某一页出的错（如数据库出错）：记在今天、第 1 页名下；
                # 表约束要求页大小 > 0，不能填 0。
                today = self._now().astimezone(SHANGHAI).date()
                failure = _Failure(code, today, today, 1, 0, 1, detail=type(exc).__name__)
            work = self._start_work_item(
                run,
                store_id,
                failure.start,
                failure.end,
                failure.page_no,
                failure.offset,
                failure.page_size,
            )
            if failure.envelope is not None:
                self._persist_raw(
                    run,
                    work,
                    policy,
                    failure.envelope,
                    store_id,
                    failure.start,
                    failure.end,
                )
            self._fail_work(run, work, code, failure)
            self.session.commit()
        except Exception:
            # 失败记录本身写不进去时不能再抛（会挡住其他店），但要留日志，不能悄悄吞掉。
            self.session.rollback()
            logger.exception("walmart bill store failure could not be recorded: %s", code)

    # ------------------------------------------------------------------ 写库

    def _upsert(
        self,
        run: IntegrationSyncRun,
        raw_ref: ApiRawRequestRef,
        lines: list[dict[str, object]],
    ) -> int:
        if not lines:
            return 0
        now = utc_now()
        values = [
            {
                **line,
                "id": uuid4(),
                "source_account_ref": run.source_account_ref,
                "raw_request_ref_id": raw_ref.id,
                "first_seen_run_id": run.id,
                "last_seen_run_id": run.id,
                "first_seen_at": now,
                "last_seen_at": now,
                "missing_since": None,
            }
            for line in lines
        ]
        statement = pg_insert(WalmartBillLine).values(values)
        keep = {"id", "source_account_ref", "store_id", "line_key"}
        keep |= {"first_seen_run_id", "first_seen_at"}
        self.session.execute(
            statement.on_conflict_do_update(
                index_elements=["source_account_ref", "store_id", "line_key"],
                set_={
                    column: statement.excluded[column] for column in values[0] if column not in keep
                },
            )
        )
        return len(values)

    def _changed_report_keys(
        self, run: IntegrationSyncRun, store_id: str, lines: list[dict[str, object]]
    ) -> set[str]:
        """这一页里对订单审核计算来说真的变了的明细所在的期（重算修复 P0-01，只读，写库照旧）。

        新出现的、消失后又出现的、计算读的列（BILL_CALC_COLUMNS）有一项不同的都算；明细换了期的，
        新旧两期都算。row_hash、extra_fields 等计算不读的字段变了不算。
        """
        if not lines:
            return set()
        bill = WalmartBillLine
        columns = [getattr(bill, name) for name in BILL_CALC_COLUMNS]
        rows = self.session.execute(
            select(bill.line_key, bill.missing_since, *columns).where(
                bill.source_account_ref == run.source_account_ref,
                bill.store_id == store_id,
                bill.line_key.in_([line["line_key"] for line in lines]),
            )
        ).all()
        existing = {row.line_key: row for row in rows}
        changed: set[str] = set()
        for line in lines:
            old = existing.get(line["line_key"])
            if old is not None and old.missing_since is None:
                if all(getattr(old, name) == line.get(name) for name in BILL_CALC_COLUMNS):
                    continue
                changed.add(old.report_key)
            changed.add(str(line["report_key"]))
        return changed

    def _mark_missing(
        self,
        run: IntegrationSyncRun,
        store_id: str,
        start: date,
        end: date,
        started_at: datetime,
    ) -> set[str]:
        """这段时间以前有、这次没再出现的明细标成 missing；不删除，汇总时不算。

        这次拉到的行在写入时 last_seen_at 已更新到 started_at 之后，所以用时间判断，
        不用把几万个行号塞进 NOT IN。返回被标的明细所在的期（reportKey），让调用方重算。
        """
        result = self.session.execute(
            update(WalmartBillLine)
            .where(
                and_(
                    WalmartBillLine.source_account_ref == run.source_account_ref,
                    WalmartBillLine.store_id == store_id,
                    WalmartBillLine.posted_date >= start,
                    WalmartBillLine.posted_date <= end,
                    WalmartBillLine.missing_since.is_(None),
                    WalmartBillLine.last_seen_at < started_at,
                )
            )
            .values(missing_since=utc_now(), last_seen_run_id=run.id)
            .returning(WalmartBillLine.report_key)
            .execution_options(synchronize_session=False)
        )
        return {key for (key,) in result}

    def _start_work_item(
        self,
        run: IntegrationSyncRun,
        store_id: str,
        start: date,
        end: date,
        page_no: int,
        offset: int,
        page_size: int,
    ) -> IntegrationSyncRunWorkItem:
        params = _safe_params(store_id, start, end, offset, page_size)
        work = IntegrationSyncRunWorkItem(
            id=uuid4(),
            run_id=run.id,
            ordinal=run.work_items_total + 1,
            request_kind="offset_page",
            scope_key=f"{store_id}:{start.isoformat()}:{end.isoformat()}:{page_no}",
            status="running",
            attempt_count=0,
            offset_value=offset,
            length_value=page_size,
            request_safe_params=params,
            started_at=utc_now(),
        )
        self.repository.add_work_items([work])
        run.work_items_total += 1
        self.session.flush()
        return work

    def _persist_raw(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem,
        policy: RawRetentionPolicy,
        envelope: LingxingRawEnvelope,
        store_id: str,
        start: date,
        end: date,
    ) -> ApiRawRequestRef:
        payload = redact_json(envelope.response_json)
        encoded = canonical_json(payload).encode("utf-8")
        response_hash = hashlib.sha256(encoded).hexdigest()
        blob = self.repository.find_blob_by_hash(response_hash)
        if blob is None:
            blob = self.repository.add_raw_blob(
                ApiRawBlob(
                    id=uuid4(),
                    response_hash=response_hash,
                    payload_json=payload,
                    payload_bytes=len(encoded),
                    content_type="application/json",
                    storage_mode="database",
                    retention_policy_id=policy.id,
                    received_at=envelope.pulled_at,
                )
            )
        page = bill_page(payload)
        ref = self.repository.add_raw_request_ref(
            ApiRawRequestRef(
                id=uuid4(),
                run_id=run.id,
                work_item_id=work.id,
                raw_blob_id=blob.id,
                request_kind="offset_page",
                attempt_no=envelope.attempt_no,
                request_safe_params=_safe_params(
                    store_id, start, end, work.offset_value or 0, work.length_value or 0
                ),
                http_status=envelope.response_code,
                provider_code=provider_code(payload),
                is_success=envelope.is_success,
                response_count=len(page.rows) if page is not None else None,
                requested_at=work.started_at or envelope.pulled_at,
                received_at=envelope.pulled_at,
            )
        )
        work.attempt_count = envelope.attempt_no
        self.session.flush()
        return ref

    def _finish_work(
        self, run: IntegrationSyncRun, work: IntegrationSyncRunWorkItem, rows: int
    ) -> None:
        work.status = "succeeded"
        work.finished_at = utc_now()
        work.response_count = rows
        run.work_items_succeeded += 1
        self.session.flush()

    def _fail_work(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem,
        code: str,
        failure: _Failure | None = None,
    ) -> None:
        work.status = "failed"
        work.error_code = code
        work.error_message = "沃尔玛账单请求处理失败"
        if failure is not None:
            work.http_status, work.provider_code, work.provider_message = provider_error_fields(
                failure.envelope, failure.detail
            )
        work.finished_at = utc_now()
        run.work_items_failed += 1
        self.session.flush()


def _safe_params(
    store_id: str, start: date, end: date, offset: int, length: int
) -> dict[str, JsonValue]:
    return {
        "sids": [store_id],
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "offset": offset,
        "length": length,
    }


def _merge(first: _Segment, second: _Segment) -> _Segment:
    merged = _Segment(
        first_posted=dict(first.first_posted),
        keys=first.keys | second.keys,
        report_dates={**first.report_dates, **second.report_dates},
        changed=first.changed | second.changed,
    )
    for key, posted in second.first_posted.items():
        merged.first_posted[key] = min(posted, merged.first_posted.get(key, posted))
    return merged


@contextmanager
def _provided_client(client: WalmartBillPageClient) -> Iterator[WalmartBillPageClient]:
    yield client
