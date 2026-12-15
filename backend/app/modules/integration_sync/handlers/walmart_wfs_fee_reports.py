"""任务中心处理器：沃尔玛 WFS 费用报表自动拉取（WF-1，2026-12-12）。

一次运行（定时每 5 分钟 / 手动 / 重试）只做两件事，不调沃尔玛、几秒结束：
1. 排期：给每家店写今天该有的任务行（结算报表 45 天窗口、上个月仓储费、评价加速器每周——
   后者单独开关默认关）。幂等：同店同类同范围排过就不再排。定时上海时间 01:00 以后才排；
   手动（页面「立即拉取」，WF-2）不等，任务行记发起人。
2. 投步骤：挑出到点的任务步（一轮最多 batch_size 步，默认 1；下载一轮最多 1 步；同店一轮一步），
   写 token 和租约、提交，再一步一个投 Celery 任务 wfs_fees.report_step（带时间限制）。
投 Celery 失败：就地还原这一步的 token 和租约，下一轮照常投、不记远端失败；运行记失败。
暂停（任务中心「启用」关）时执行层直接拒，不排不投。只记稳定错误码和条数，不记金额、凭据。

只给「能跑的店」排期、投步骤（刘云龙终审 #427）：财务白名单 ``FINANCE_WFS_REPORT_STORES``
∩ 子服务器别名表 ∩ 店铺映射（``wfs_fees.report_sync.store_route.eligible_stores``）。
白名单没设 = 一家都不跑，运行记成功并写明。
同一家店的任务连续超过 1 小时线路没就绪：这次运行记失败（标红），
原因列出店铺代码和错误码（导师回复 28）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Final
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncRun
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_DEFAULT_STEPS,
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)

logger = logging.getLogger("app.integration_sync.walmart_wfs_fee")

SPEC = WALMART_WFS_FEE_SYNC_SPEC
EXECUTABLE_TRIGGERS: Final = frozenset({"manual", "schedule", "retry"})
SHANGHAI: Final = ZoneInfo("Asia/Shanghai")
PLAN_FROM_HOUR: Final = 1
MAX_STEPS_CAP: Final = 8


class WalmartWfsFeeSyncError(RuntimeError):
    """args[0] 是稳定错误码。"""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class WalmartWfsFeeReportsHandler:
    handler_key = SPEC.handler_key

    def __init__(
        self,
        session: Session,
        *,
        store_codes: Mapping[str, str] | None = None,
        dispatch: Callable[[object], None] | None = None,
        review_accelerator_enabled: bool | None = None,
        clock: Callable[[], datetime] = _utc_now,
        heartbeat: Callable[[], None] | None = None,
    ) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)
        self._store_codes = store_codes
        self._dispatch = dispatch
        self._review = review_accelerator_enabled
        self._clock = clock
        self._heartbeat = heartbeat

    def execute(self, run: IntegrationSyncRun, interface: IntegrationInterface) -> str:
        from app.modules.wfs_fees.report_sync.schedule import ACTOR, schedule
        from app.modules.wfs_fees.report_sync.steps import claim_due

        try:
            config = self._preflight(run, interface)
            stores = dict(
                self._store_codes if self._store_codes is not None else self._production_stores()
            )
        except WalmartWfsFeeSyncError as error:
            return self._fail_run(run, str(error))
        except Exception:
            self.session.rollback()
            return self._fail_run(run, "WFS_REPORT_STORES_NOT_CONFIGURED")
        if not stores:
            # 白名单没设或没有一家配了子服务器：不排、不投、不碰沃尔玛
            run.status = "succeeded"
            run.records_seen = 0
            run.records_written = 0
            run.error_message = "没有可运行的店（白名单 / 子服务器）"
            run.finished_at = self._clock()
            self.session.commit()
            return run.status
        try:
            now = self._clock()
            planned = []
            manual = run.trigger_type == "manual"
            # 手动（页面「立即拉取」/ 任务中心「立即同步」）不等 01:00；排期本身幂等，当天拉过的跳过
            if manual or now.astimezone(SHANGHAI).hour >= PLAN_FROM_HOUR:
                planned = schedule(
                    self.session,
                    now,
                    stores,
                    review_accelerator_enabled=self._review_enabled(),
                    settlement_lookback_days=self._lookback_days(),
                    origin="manual" if manual else "schedule",
                    requested_by=(run.requested_by if manual and run.requested_by else ACTOR)[:255],
                )
            self._beat()
            steps = max(1, min(MAX_STEPS_CAP, config.batch_size or WALMART_WFS_FEE_DEFAULT_STEPS))
            claimed = claim_due(self.session, now, max_steps=steps, store_ids=frozenset(stores))
            not_ready = self._long_not_ready(now, stores)
            # token 和租约先落库，再投 Celery（投了但没提交的话，任务进来对不上 token 会白跑）
            self.session.commit()
        except Exception:
            self.session.rollback()
            logger.exception("wfs_report_tick_failed run_id=%s", run.id)
            return self._fail_run(run, "WFS_REPORT_TICK_FAILED")
        dispatch = self._dispatch or self._production_dispatch()
        failed = 0
        for item in claimed:
            try:
                dispatch(item)
            except Exception:
                failed += 1
                self._release(item)
        run.records_seen = len(planned)
        run.records_written = len(claimed) - failed
        run.finished_at = self._clock()
        if failed:
            run.status = "failed"
            run.error_code = "WFS_REPORT_DISPATCH_FAILED"
            run.error_message = (
                f"planned={len(planned)} dispatched={len(claimed) - failed} failed={failed}"
            )
        elif not_ready:
            run.status = "failed"
            run.error_code = "WFS_REPORT_ROUTE_NOT_READY"
            run.error_message = ("线路未就绪超过 1 小时：" + "；".join(not_ready))[:2000]
        else:
            run.status = "succeeded"
            run.error_message = f"planned={len(planned)} dispatched={len(claimed)}"
        self.session.commit()
        logger.info(
            "wfs_report_tick run_id=%s planned=%s dispatched=%s failed=%s",
            run.id,
            len(planned),
            len(claimed) - failed,
            failed,
        )
        return run.status

    def _long_not_ready(self, now: datetime, stores: Mapping[str, str]) -> list[str]:
        """同一家店有任务连续超过 1 小时线路没就绪：返回「店铺代码:错误码」（导师回复 28）。"""
        from sqlalchemy import select

        from app.modules.wfs_fees.report_models import ACTIVE_STATUSES, WalmartWfsReportJob
        from app.modules.wfs_fees.report_sync.steps import NOT_READY_ALERT, not_ready_since

        jobs = self.session.scalars(
            select(WalmartWfsReportJob).where(
                WalmartWfsReportJob.status.in_(ACTIVE_STATUSES),
                WalmartWfsReportJob.store_id.in_(list(stores)),
            )
        ).all()
        found: dict[str, str] = {}
        for job in jobs:
            since = not_ready_since(job)
            if since is not None and now - since >= NOT_READY_ALERT:
                found.setdefault(job.store_code, job.error_code or "WFS_REPORT_ROUTE_NOT_READY")
        return [f"{code}:{error}" for code, error in sorted(found.items())]

    def _release(self, item: object) -> None:
        """投 Celery 失败（broker 不可用）：就地还原 token 和租约。

        下一轮照常投，不记远端失败（审核 P3-1）。
        """
        from app.modules.wfs_fees.report_models import WalmartWfsReportJob

        try:
            job = self.session.get(WalmartWfsReportJob, getattr(item, "job_id", None))
            if job is not None and job.dispatch_token == getattr(item, "token", None):
                job.dispatch_token = None
                job.dispatched_at = None
                job.next_action_at = self._clock()
            self.session.commit()
        except Exception:
            self.session.rollback()

    def _beat(self) -> None:
        if self._heartbeat is not None:
            self._heartbeat()

    def _lookback_days(self) -> int:
        from app.modules.wfs_fees.report_sync.switches import settlement_lookback_days

        return settlement_lookback_days()

    def _review_enabled(self) -> bool:
        if self._review is not None:
            return self._review
        from app.modules.wfs_fees.report_sync.switches import review_accelerator_enabled

        return review_accelerator_enabled()

    @staticmethod
    def _production_stores() -> dict[str, str]:
        import os

        from app.modules.walmart_scf.child_gateway import child_hosts, child_route_selected
        from app.modules.wfs_fees.report_sync.store_route import eligible_stores

        try:
            protected = child_route_selected(os.environ)
            stores = eligible_stores()
            if protected and stores:
                child_hosts(os.environ, frozenset(stores.values()))
        except Exception:
            raise WalmartWfsFeeSyncError("WFS_STORE_SERVER_V3_REQUIRED") from None
        return stores

    @staticmethod
    def _production_dispatch() -> Callable[[object], None]:
        from app.modules.wfs_fees.tasks import dispatch_step

        return dispatch_step  # type: ignore[return-value]

    def _preflight(self, run: IntegrationSyncRun, interface: IntegrationInterface):
        if (
            run.status != "running"
            or run.trigger_type not in EXECUTABLE_TRIGGERS
            or run.provider != WALMART_WFS_FEE_PROVIDER
            or run.interface_key != SPEC.interface_key
            or interface.handler_key != SPEC.handler_key
            or not interface.outbound_enabled
            or run.config_id is None
        ):
            raise WalmartWfsFeeSyncError("WFS_REPORT_NOT_AUTHORIZED")
        config = self.repository.get_config(run.config_id, frozenset({run.source_account_ref}))
        if config is None or not config.is_enabled:
            raise WalmartWfsFeeSyncError("WFS_REPORT_NOT_AUTHORIZED")
        return config

    def _fail_run(self, run: IntegrationSyncRun, error: str) -> str:
        run.status = "failed"
        run.error_code = error[:128]
        run.error_message = "Walmart WFS fee report sync failed"
        run.finished_at = self._clock()
        self.session.commit()
        logger.warning("wfs_report_tick_failed run_id=%s error_code=%s", run.id, error)
        return "failed"
