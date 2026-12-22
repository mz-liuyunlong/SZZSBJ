"""任务中心处理器：沃尔玛 SEM 同步（PR-SEM-1，Rocky 2026-12-01）。

一次运行（定时 / 手动 / 重试 / 补数据）逐店两步，每步一条任务明细
（scope = 店铺编码:billing / 店铺编码:report）：
1. 扣费记录：全量翻页、写入（sem_ads.sync.fetch_billing / write_billing），每店单独提交。
   条数和接口总数对不上：拉到的照存、不标缺失，这一步记失败 WALMART_SEM_BILLING_INCOMPLETE；
   接口返回 0 条而库里已有记录：不写，记失败 WALMART_SEM_BILLING_EMPTY_UNEXPECTED。
2. 效果报表：
   - 这家店有上一次运行提交、还没下载的请求（未超过 REPORT_EXPIRE）：先查一次，好了就下载
     （明细 店铺编码:report_carry），然后照常提交这次的新请求；还没好就接着等它，这次不提交。
     超过 REPORT_EXPIRE 的记 expired。
   - 否则提交新请求。日期范围：补数据 = 运行窗口（到昨天为止）；其他 = 最近 ROLLING_DAYS 天到昨天。
     上一次提交在 RATE_WINDOW 内（沃尔玛同类报表每店每小时 1 次）就这次不提交，明细写明原因；
     补数据先照常下载上一次的请求；上一次的还没好、或 1 小时内刚提交过，记失败
     （WALMART_SEM_BACKFILL_BUSY），之后在任务中心「重试」即可。
   - 提交完统一等：每 poll_seconds 查一次全部在等的请求，READY 就下载写入（每店单独提交），
     ERROR 记失败；最多等 report_wait，还没好的留给下次运行下载（明细写明）。等待时间和轮询间隔
     是配置项（settings.walmart_sem_report_wait_minutes / walmart_sem_poll_seconds，
     #381 审核 P2-3）。
运行走任务中心标准租约（execution.py 拿锁、置 running；#381 审核 P2-1）：每店每步开始前、等报表的
每一轮都续租；续租失败（锁已被回收）立即停下，不再写库，由执行层把运行记失败。
扣费记录翻页、查报表状态、下载报表碰上网关没答复或沃尔玛 5xx，先在这一步里重试（sem_ads.sync.call，
最多再发 2 次，每次等之前续租）；重试完仍失败才记这一步失败。提交报表请求不重试。
任何一家店任何一步失败，运行记为失败（错误码 WALMART_SEM_STORES_FAILED，消息列出店铺和错误码），
其他店已写入的数据保留。只记稳定错误码和条数，不记金额、凭据。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Final
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.integration_sync.data_pages_sem_source import (
    OFFICIAL_START,
    official_refresh_days,
    refresh_official_sem_day,
)
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncRun,
    IntegrationSyncRunWorkItem,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.walmart_sem_catalog import (
    WALMART_SEM_PROVIDER,
    WALMART_SEM_SYNC_SPEC,
)
from app.modules.sem_ads import sync as sem
from app.modules.sem_ads.models import WalmartSemReportRequest

logger = logging.getLogger("app.integration_sync.walmart_sem")

SPEC = WALMART_SEM_SYNC_SPEC
EXECUTABLE_TRIGGERS: Final = frozenset({"manual", "schedule", "retry", "backfill"})
ROLLING_DAYS: Final = 35
# 沃尔玛报表文件保留 30 天；这里按 3 天算过期（每天 3 次、默认不在任务里等时，请求要隔一次运行
# 才下载，6 小时就过期会永远下载不到——自审发现，2026-12-01）
REPORT_EXPIRE: Final = timedelta(hours=72)
RATE_WINDOW: Final = timedelta(minutes=65)
NOTE_PENDING: Final = "报表还没生成，下次同步下载"
NOTE_RATE: Final = "1 小时内已提交过报表，本次不提交"
ERR_BACKFILL_BUSY: Final = "WALMART_SEM_BACKFILL_BUSY"
ERR_BILLING_INCOMPLETE: Final = "WALMART_SEM_BILLING_INCOMPLETE"
ERR_BILLING_EMPTY: Final = "WALMART_SEM_BILLING_EMPTY_UNEXPECTED"
DONE: Final = "done"
WAITING: Final = "waiting"
CHECK_FAILED: Final = "check_failed"


class WalmartSemSyncError(RuntimeError):
    """args[0] 是稳定错误码。"""


class _LeaseLost(Exception):
    """续租失败：原异常在 __cause__，原样交给执行层。"""


def _no_heartbeat() -> None:
    return None


@dataclass(slots=True)
class WalmartSemSyncResult:
    run_id: object
    status: str
    failed: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Pending:
    request: WalmartSemReportRequest
    work: IntegrationSyncRunWorkItem


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


class WalmartSemSyncHandler:
    handler_key = SPEC.handler_key

    def __init__(
        self,
        session: Session,
        *,
        walmart: sem.WalmartCall | None = None,
        store_codes: Mapping[str, str] | None = None,
        heartbeat: Callable[[], None] = _no_heartbeat,
        commit_guard: Callable[[], None] = _no_heartbeat,
        clock: Callable[[], datetime] = sem.utc_now,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float | None = None,
        report_wait: timedelta | None = None,
    ) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)
        self._walmart = walmart
        self._store_codes = store_codes
        self._clock = clock
        self._sleep = sleep
        self._heartbeat = heartbeat
        self._commit_guard = commit_guard
        if poll_seconds is None or report_wait is None:
            settings = get_settings()
            if poll_seconds is None:
                poll_seconds = settings.walmart_sem_poll_seconds
            if report_wait is None:
                report_wait = timedelta(minutes=settings.walmart_sem_report_wait_minutes)
        self._poll_seconds = poll_seconds
        self._report_wait = report_wait
        self._ordinal = 0
        self._failed: list[str] = []
        self._downloaded_windows: list[tuple[date, date]] = []
        self._retry = sem.Retry(sleep=self._sleep, beat=self._beat)

    # ------------------------------------------------------------------ 入口

    def execute(
        self, run: IntegrationSyncRun, interface: IntegrationInterface
    ) -> WalmartSemSyncResult:
        try:
            return self._execute(run, interface)
        except _LeaseLost as lost:
            # Never publish any further state from a worker that lost its lease.
            self.session.rollback()
            cause = lost.__cause__
            raise cause if cause is not None else lost from None

    def _execute(
        self, run: IntegrationSyncRun, interface: IntegrationInterface
    ) -> WalmartSemSyncResult:
        try:
            self._preflight(run, interface)
            walmart = self._walmart or sem.production_call()
            if isinstance(walmart, sem.ProtectedSemCall):
                if self._heartbeat is _no_heartbeat:
                    raise WalmartSemSyncError("WALMART_SEM_TASK_LEASE_REQUIRED")
                walmart.bind_heartbeat(self._beat)
            stores = dict(self._store_codes or sem.production_store_codes())
            if not stores:
                raise WalmartSemSyncError("WALMART_SEM_STORES_NOT_CONFIGURED")
        except _LeaseLost:
            raise
        except WalmartSemSyncError as error:
            return self._fail_run(run, str(error))
        except Exception as error:
            return self._fail_run(run, sem.error_code(error))
        try:
            ordered = sorted(stores.items(), key=lambda item: item[1])
            start, end = self._report_range(run)
            for store_id, code in ordered:
                self._beat()
                self._billing(run, walmart, store_id, code)
            pending: dict[str, _Pending] = {}
            for store_id, code in ordered:
                self._beat()
                waiting = self._report_start(
                    run, walmart, store_id, code, start, end, backfill=run.window_start is not None
                )
                if waiting is not None:
                    pending[code] = waiting
            self._wait_reports(run, walmart, pending)
            self._refresh_sem_marts(run, start, end)
            return self._finish(run)
        except _LeaseLost:
            raise
        except Exception:
            # 意外错误（如数据库断开）：不让运行一直停在 running；已提交的店铺数据保留
            self.session.rollback()
            logger.exception("walmart_sem_sync_unexpected run_id=%s", run.id)
            return self._fail_run(run, "WALMART_SEM_UNEXPECTED_ERROR")

    def _beat(self) -> None:
        try:
            self._heartbeat()
        except Exception as error:
            raise _LeaseLost from error

    def _commit(self) -> None:
        """Fence the business and work-item updates in their own transaction."""
        try:
            self._commit_guard()
        except Exception as error:
            raise _LeaseLost from error
        self.session.commit()

    def _preflight(self, run: IntegrationSyncRun, interface: IntegrationInterface) -> None:
        if (
            run.status != "running"
            or run.trigger_type not in EXECUTABLE_TRIGGERS
            or run.provider != WALMART_SEM_PROVIDER
            or run.interface_key != SPEC.interface_key
            or interface.handler_key != SPEC.handler_key
            or not interface.outbound_enabled
            or run.config_id is None
        ):
            raise WalmartSemSyncError("WALMART_SEM_NOT_AUTHORIZED")
        config = self.repository.get_config(run.config_id, frozenset({run.source_account_ref}))
        if config is None or not config.is_enabled:
            raise WalmartSemSyncError("WALMART_SEM_CONFIG_DISABLED")

    def _report_range(self, run: IntegrationSyncRun) -> tuple[date, date]:
        """到昨天为止（报表晚约 2 天，今天的一定没有）。带窗口的运行（补数据，以及补数据失败后的
        重试，重试会沿用原窗口）用窗口，其他用最近 35 天。"""
        yesterday = self._clock().date() - timedelta(days=1)
        if run.window_start is not None:
            end = yesterday
            if run.window_end is not None:
                end = min(yesterday, run.window_end.date())
            return min(run.window_start.date(), end), end
        return yesterday - timedelta(days=ROLLING_DAYS - 1), yesterday

    # ------------------------------------------------------------------ 扣费记录

    def _billing(
        self, run: IntegrationSyncRun, walmart: sem.WalmartCall, store_id: str, code: str
    ) -> None:
        work = self._start_work(run, code, "billing", {"store": code, "step": "billing"})
        try:
            fetched = sem.fetch_billing(walmart, code, retry=self._retry)
            if not fetched.rows and fetched.total_count == 0:
                # 接口说这家店一条都没有：库里也没有就是真没有；库里有就是接口异常，不写、记失败
                if sem.has_billing(self.session, store_id=store_id):
                    raise sem.SemSyncError(ERR_BILLING_EMPTY)
                self._commit()
                self._done_work(run, work, 0, 0, None)
                return
            savepoint = self.session.begin_nested()
            try:
                counts = sem.write_billing(
                    self.session,
                    store_id=store_id,
                    store_code=code,
                    rows=fetched.rows,
                    complete=fetched.complete,
                    now=self._clock(),
                )
                savepoint.commit()
            except Exception:
                savepoint.rollback()
                raise
        except _LeaseLost:
            self.session.rollback()
            raise
        except Exception as error:
            self.session.rollback()
            self._fail_work(run, work, code, "billing", sem.error_code(error))
            return
        if not fetched.complete:
            # 没拉齐（#381 终审问题一）：拉到的行照常保存（都是接口原样的记录），不标缺失；
            # 这一步记失败，运行跟着失败，任务中心可见、可重试
            work.response_count = counts.rows
            run.records_seen += counts.rows
            run.records_written += counts.inserted + counts.updated
            self._fail_work(run, work, code, "billing", ERR_BILLING_INCOMPLETE)
            return
        self._done_work(run, work, counts.rows, counts.inserted + counts.updated, None)

    # ------------------------------------------------------------------ 效果报表

    def _report_start(
        self,
        run: IntegrationSyncRun,
        walmart: sem.WalmartCall,
        store_id: str,
        code: str,
        start: date,
        end: date,
        *,
        backfill: bool,
    ) -> _Pending | None:
        params: dict[str, object] = {
            "store": code,
            "step": "report",
            "from": start.isoformat(),
            "to": end.isoformat(),
        }
        now = self._clock()
        latest = sem.latest_request(self.session, store_id=store_id)
        if latest is not None and latest.status == "submitted":
            if now - latest.requested_at < REPORT_EXPIRE:
                # 上一次运行提交的请求：先查一次，好了就下载，然后照常提交这次的请求（补数据也一样：
                # 下载那一份不影响补数据自己的范围）。还没好：定时 / 手动接着等它、这次不提交；
                # 补数据记 BUSY。查状态本身失败：结论未知，这次不提交新的，免得留下没人再查的旧请求
                # （#381 复审 P3-1 / P3-2）。
                carry = self._start_work(
                    run,
                    code,
                    "report_carry",
                    {
                        "store": code,
                        "step": "report_carry",
                        "from": _iso(latest.data_start_date),
                        "to": _iso(latest.data_end_date),
                        "continued": True,
                    },
                )
                item = _Pending(latest, carry)
                outcome = self._check_one(run, walmart, code, item)
                if outcome == CHECK_FAILED:
                    return None
                if outcome == WAITING:
                    if not backfill:
                        return item
                    self._done_work(run, carry, 0, 0, NOTE_PENDING)
                    work = self._start_work(run, code, "report", params)
                    self._fail_work(run, work, code, "report", ERR_BACKFILL_BUSY)
                    return None
                latest = sem.latest_request(self.session, store_id=store_id)
            else:
                latest.status = "expired"
                latest.finished_at = now
                latest.error = "WALMART_SEM_REPORT_NOT_READY"
            self._commit()
        work = self._start_work(run, code, "report", params)
        try:
            if latest is not None and now - latest.requested_at < RATE_WINDOW:
                self._commit()
                if backfill:
                    self._fail_work(run, work, code, "report", ERR_BACKFILL_BUSY)
                else:
                    self._done_work(run, work, 0, 0, NOTE_RATE)
                return None
            request = sem.submit_report(
                self.session,
                walmart,
                store_id=store_id,
                store_code=code,
                start=start,
                end=end,
                now=now,
            )
            self._commit()
            return _Pending(request, work)
        except _LeaseLost:
            self.session.rollback()
            raise
        except Exception as error:
            self.session.rollback()
            if sem.error_code(error) == "WALMART_WRITE_PENDING_REVIEW":
                if backfill:
                    self._fail_work(run, work, code, "report", ERR_BACKFILL_BUSY)
                else:
                    self._done_work(run, work, 0, 0, "WALMART_WRITE_PENDING_REVIEW")
                return None
            self._fail_work(run, work, code, "report", sem.error_code(error))
            return None

    def _wait_reports(
        self, run: IntegrationSyncRun, walmart: sem.WalmartCall, pending: dict[str, _Pending]
    ) -> None:
        deadline = self._clock() + self._report_wait
        while pending:
            for code in sorted(pending):
                item = pending[code]
                if self._check_one(run, walmart, code, item) != WAITING:
                    del pending[code]
            if not pending or self._clock() + timedelta(seconds=self._poll_seconds) > deadline:
                break
            self._beat()
            self._sleep(self._poll_seconds)
            self._beat()
        for item in pending.values():
            self._done_work(run, item.work, 0, 0, NOTE_PENDING)

    def _check_one(
        self, run: IntegrationSyncRun, walmart: sem.WalmartCall, code: str, item: _Pending
    ) -> str:
        """查一次。返回 DONE（下载成功或报表失败，请求已有结论）、WAITING（还没生成好）、
        CHECK_FAILED（查状态本身失败：请求仍是 submitted，结论未知，留给下次运行再查）。"""
        request = item.request
        now = self._clock()
        try:
            status = sem.check_report(walmart, request, now=now, retry=self._retry)
        except _LeaseLost:
            self.session.rollback()
            raise
        except Exception as error:
            self.session.rollback()
            self._fail_work(run, item.work, code, "report", sem.error_code(error))
            return CHECK_FAILED
        if status in sem.FAILED_STATUSES:
            request.status = "failed"
            request.finished_at = now
            request.error = f"WALMART_SEM_REPORT_{status}"
            self._commit()
            self._fail_work(run, item.work, code, "report", request.error)
            return DONE
        if status != sem.READY:
            self._commit()
            return WAITING
        savepoint = self.session.begin_nested()
        try:
            counts = sem.download_report(self.session, walmart, request, now=now, retry=self._retry)
            savepoint.commit()
        except _LeaseLost:
            savepoint.rollback()
            self.session.rollback()
            raise
        except Exception as error:
            savepoint.rollback()
            code_text = sem.error_code(error)
            # 下载或解析失败：这次请求作废，下次运行重新提交；已有数据不动
            request.status = "failed"
            request.finished_at = now
            request.error = code_text
            self._commit()
            self._fail_work(run, item.work, code, "report", code_text)
            return DONE
        self._commit()
        if request.data_start_date is not None and request.data_end_date is not None:
            self._downloaded_windows.append((request.data_start_date, request.data_end_date))
        self._done_work(run, item.work, counts.rows, counts.inserted + counts.updated, None)
        return DONE

    def _refresh_sem_marts(self, run: IntegrationSyncRun, start: date, end: date) -> None:
        windows = [(start, end), *self._downloaded_windows]
        if max(right for _, right in windows) < OFFICIAL_START:
            return
        # The task scope is walmart-sem, but official ODS and financial
        # MARTs use the provider's primary data account.
        data_account = sem.SOURCE_REF
        days = sorted(
            {
                day
                for left, right in windows
                for day in official_refresh_days(self.session, data_account, left, right)
            }
        )
        for day in days:
            self._beat()
            work = self._start_work(
                run, day.isoformat(), "mart", {"day": day.isoformat(), "step": "mart"}
            )
            try:
                rows = refresh_official_sem_day(self.session, data_account, day, self._beat)
                self._beat()
                self._commit()
            except _LeaseLost:
                self.session.rollback()
                raise
            except Exception as error:
                self.session.rollback()
                self._fail_work(run, work, day.isoformat(), "mart", sem.error_code(error))
            else:
                self._done_work(run, work, 0, rows, None)

    # ------------------------------------------------------------------ 运行记录

    def _start_work(
        self, run: IntegrationSyncRun, code: str, step: str, params: dict[str, object]
    ) -> IntegrationSyncRunWorkItem:
        self._ordinal += 1
        work = IntegrationSyncRunWorkItem(
            id=uuid4(),
            run_id=run.id,
            ordinal=self._ordinal,
            request_kind=SPEC.request_kind,
            scope_key=f"{code}:{step}",
            status="running",
            attempt_count=1,
            offset_value=0,
            length_value=SPEC.default_page_size,
            request_safe_params=params,
            started_at=self._clock(),
        )
        self.repository.add_work_items([work])
        run.work_items_total += 1
        self._commit()
        return work

    def _done_work(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem,
        seen: int,
        written: int,
        note: str | None,
    ) -> None:
        work.status = "succeeded"
        work.response_count = seen
        work.provider_message = note
        work.finished_at = self._clock()
        run.work_items_succeeded += 1
        run.records_seen += seen
        run.records_written += written
        self._commit()

    def _fail_work(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem,
        code: str,
        step: str,
        error: str,
    ) -> None:
        work.status = "failed"
        work.error_code = error[:128]
        work.error_message = "Walmart SEM sync step failed"
        if error == "WALMART_SEM_RATE_LIMITED":
            work.http_status = 429
        work.finished_at = self._clock()
        run.work_items_failed += 1
        self._failed.append(f"{code}:{step}:{error}")
        self._commit()
        logger.warning(
            "walmart_sem_step_failed run_id=%s store=%s step=%s error_code=%s",
            run.id,
            code,
            step,
            error,
        )

    def _finish(self, run: IntegrationSyncRun) -> WalmartSemSyncResult:
        run.finished_at = self._clock()
        if self._failed:
            run.status = "failed"
            run.error_code = "WALMART_SEM_STORES_FAILED"
            run.error_message = ("failed: " + ";".join(self._failed))[:2000]
        else:
            run.status = "succeeded"
            run.error_message = f"seen={run.records_seen} written={run.records_written}"
        self._commit()
        logger.info(
            "walmart_sem_sync_finished run_id=%s status=%s failed=%s",
            run.id,
            run.status,
            ",".join(self._failed) or "-",
        )
        return WalmartSemSyncResult(run_id=run.id, status=run.status, failed=list(self._failed))

    def _fail_run(self, run: IntegrationSyncRun, error: str) -> WalmartSemSyncResult:
        run.status = "failed"
        run.error_code = error[:128]
        run.error_message = "Walmart SEM sync failed"
        run.finished_at = self._clock()
        self._commit()
        logger.warning("walmart_sem_sync_failed run_id=%s error_code=%s", run.id, error)
        return WalmartSemSyncResult(run_id=run.id, status="failed", failed=[error])
