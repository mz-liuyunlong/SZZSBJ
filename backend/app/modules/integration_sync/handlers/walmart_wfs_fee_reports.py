"""任务中心处理器：沃尔玛 WFS 费用报表自动拉取（WF-1，2026-12-12）。

一次运行（定时每 5 分钟 / 手动 / 重试）只做两件事，不调沃尔玛、几秒结束：
1. 排期：给每家店写今天该有的任务行（结算报表 45 天窗口、上个月仓储费、评价加速器每周——
   后者单独开关默认关）。幂等：同店同类同范围排过就不再排。定时上海时间 01:00 以后才排；
   手动（页面「立即拉取」，WF-2）不等，任务行记发起人。
2. 投步骤：挑出到点的任务步（一轮最多 batch_size 步，默认 1；下载一轮最多 1 步；同店一轮一步），
   写 token 和租约、提交，再一步一个投 Celery 任务 wfs_fees.report_step（带时间限制）。
投 Celery 失败：就地还原这一步的 token 和租约，下一轮照常投、不记远端失败；运行记失败。
暂停（任务中心「启用」关）时执行层直接拒，不排不投。只记稳定错误码和条数，不记金额、凭据。

按 store_route.runnable_stores 确认可运行店铺。无可运行店铺时记录原因并失败。
同一家店的任务连续超过 1 小时线路没就绪：这次运行记失败（标红），
原因列出店铺代码和错误码（导师回复 28）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Final
from zoneinfo import ZoneInfo

from sqlalchemy import true
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_DEFAULT_STEPS,
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.wfs_fees.report_sync import backfill

logger = logging.getLogger("app.integration_sync.walmart_wfs_fee")

SPEC = WALMART_WFS_FEE_SYNC_SPEC
EXECUTABLE_TRIGGERS: Final = frozenset({"manual", "schedule", "retry", "backfill"})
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
            run.records_seen = run.records_written = 0
            return self._fail_run(run, "WFS_REPORT_NO_STORES")
        try:
            # Serialize automatic and targeted planning before inspecting report history.
            backfill.lock_planning(self.session, run.interface_id)
            now = self._clock()
            planned = []
            scoped = run.trigger_type in ("backfill", "retry")
            job_ids = None
            manual = run.trigger_type == "manual"
            if manual and not backfill.full_pull_allowed(
                self.session, run.requested_by or "", run.source_account_ref
            ):
                raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
            if scoped:
                selected = backfill.snapshot(self.session, run)
                backfill.authorize_targets(self.session, run, selected, stores)
                job_ids, created = backfill.prepare_jobs(self.session, run, selected, now)
            # 手动（页面「立即拉取」/ 任务中心「立即同步」）不等 01:00；排期本身幂等，当天拉过的跳过
            elif manual or now.astimezone(SHANGHAI).hour >= PLAN_FROM_HOUR:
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
            claimed = claim_due(
                self.session, now, max_steps=steps, store_ids=frozenset(stores), job_ids=job_ids
            )
            not_ready, pending, waiting = self._job_health(now, stores, job_ids)
            if scoped:
                items = self.repository.list_work_items_for_run(run.id)
                for item in items:
                    item.status = "succeeded"
                    item.started_at = item.finished_at = now
                    item.response_count = 1
                run.work_items_succeeded = len(items)
            # Link each tick to the actual jobs, even when later runs resume the same job.
            resolved = job_ids if scoped else [claim.job_id for claim in claimed]
            if resolved:
                self.repository.add_event(
                    IntegrationSyncRunEvent(
                        run_id=run.id,
                        sequence_no=self.repository.next_event_sequence(run.id),
                        event_type="report_jobs_resolved",
                        message_code="WFS_REPORT_JOBS_RESOLVED",
                        safe_details={"job_ids": [str(job_id) for job_id in resolved]},
                        occurred_at=now,
                        actor_ref=run.requested_by,
                    )
                )
            # token 和租约先落库，再投 Celery（投了但没提交的话，任务进来对不上 token 会白跑）
            self.session.commit()
        except ApiError as error:
            self.session.rollback()
            return self._fail_run(run, str(error.code))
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
        run.records_seen = created if scoped else len(planned)
        run.records_written = len(claimed) - failed
        run.finished_at = self._clock()
        if failed:
            run.status = "failed"
            run.error_code = "WFS_REPORT_DISPATCH_FAILED"
            run.error_message = (
                f"planned={run.records_seen} dispatched={len(claimed) - failed} failed={failed}"
            )
        elif not_ready:
            run.status = "failed"
            run.error_code = "WFS_REPORT_ROUTE_NOT_READY"
            run.error_message = ("线路未就绪超过 1 小时：" + "；".join(not_ready))[:2000]
        else:
            run.status = "succeeded"
            run.error_message = f"planned={run.records_seen} dispatched={len(claimed)}"
        if run.status == "succeeded" and scoped:
            run.error_message += (
                f" 范围 {len(job_ids)} 项，已复用或续跑 {len(job_ids) - created} 项"
            )
        elif (
            run.status == "succeeded"
            and not manual
            and now.astimezone(SHANGHAI).hour < PLAN_FROM_HOUR
        ):
            run.error_message += " 上海 01:00 前仅推进已有任务，建议每 5 分钟运行一次"
        if run.status == "succeeded":
            if pending:
                run.error_message += f" 结算报表 {pending} 份待核实受理结果，核实前仅回查"
            if waiting:
                run.error_message += f" 结算报表 {waiting} 份等待截止日结束（北京时间次日 08:00）"
        self.session.commit()
        logger.info(
            "wfs_report_tick run_id=%s planned=%s dispatched=%s failed=%s",
            run.id,
            run.records_seen,
            len(claimed) - failed,
            failed,
        )
        return run.status

    def _job_health(
        self, now: datetime, stores: Mapping[str, str], job_ids=None
    ) -> tuple[list[str], int, int]:
        """按本轮可见范围汇总线路超时、待核实和等待 UTC 日结束的任务。"""
        from sqlalchemy import select

        from app.modules.wfs_fees.report_models import ACTIVE_STATUSES, WalmartWfsReportJob
        from app.modules.wfs_fees.report_sync.planner import SETTLEMENT, submission_ready_at
        from app.modules.wfs_fees.report_sync.steps import (
            NOT_READY_ALERT,
            SUBMIT_UNKNOWN,
            not_ready_since,
        )

        jobs = self.session.scalars(
            select(WalmartWfsReportJob).where(
                WalmartWfsReportJob.status.in_(ACTIVE_STATUSES),
                WalmartWfsReportJob.store_id.in_(list(stores)),
                true() if job_ids is None else WalmartWfsReportJob.id.in_(job_ids),
            )
        ).all()
        found: dict[str, str] = {}
        pending = waiting = 0
        for job in jobs:
            if job.report_type == SETTLEMENT and job.status == "queued":
                if (
                    job.walmart_status == SUBMIT_UNKNOWN
                    or job.error_code == "WFS_REPORT_SUBMIT_PENDING_REVIEW"
                ):
                    pending += 1
                elif (
                    not job.request_id
                    and submission_ready_at(job.report_type, job.period_end, now) > now
                ):
                    waiting += 1
            since = not_ready_since(job)
            if since is not None and now - since >= NOT_READY_ALERT:
                found.setdefault(job.store_code, job.error_code or "WFS_REPORT_ROUTE_NOT_READY")
        return [f"{code}:{error}" for code, error in sorted(found.items())], pending, waiting

    def follow_up(self) -> int:
        """One due step per scheduler tick, no new planning or unscoped job discovery."""
        from sqlalchemy import func, select

        from app.modules.integration_sync.models import (
            IntegrationSyncConfig as Config,
        )
        from app.modules.integration_sync.models import (
            IntegrationSyncRunWorkItem as Item,
        )
        from app.modules.wfs_fees.report_models import ACTIVE_STATUSES
        from app.modules.wfs_fees.report_models import WalmartWfsReportJob as Job
        from app.modules.wfs_fees.report_sync.steps import claim_due
        from app.modules.wfs_fees.service import SOURCE_REF

        now = self._clock()
        run = IntegrationSyncRun
        params = Item.request_safe_params
        # Match the immutable selection as well as the current owner. Old snapshots
        # without opt-in and finance-page/global jobs are never picked up here.
        due = self.session.scalar(
            select(Job.id)
            .join(run, run.id == Job.last_run_id)
            .join(Config, Config.id == run.config_id)
            .join(IntegrationInterface, IntegrationInterface.id == run.interface_id)
            .join(Item, Item.run_id == run.id)
            .where(
                Job.source_account_ref == SOURCE_REF,
                Job.status.in_(ACTIVE_STATUSES),
                Job.next_action_at <= now,
                Job.error_code.is_distinct_from("WFS_REPORT_SUBMIT_PENDING_REVIEW"),
                Job.report_type.in_(("SETTLEMENT", "WFS_STORAGE_FEE")),
                run.provider == WALMART_WFS_FEE_PROVIDER,
                run.interface_key == SPEC.interface_key,
                run.trigger_type.in_(("backfill", "retry")),
                Config.is_enabled.is_(True),
                Config.interface_id == run.interface_id,
                Config.source_account_ref == run.source_account_ref,
                IntegrationInterface.outbound_enabled.is_(True),
                IntegrationInterface.handler_key == SPEC.handler_key,
                Item.status == "succeeded",
                params["auto_follow_up"].as_boolean().is_(True),
                params["store_id"].astext == Job.store_id,
                params["store_code"].astext == Job.store_code,
                params["report_type"].astext == Job.report_type,
                params["start"].astext == func.to_char(Job.period_start, "YYYY-MM-DD"),
                params["end"].astext == func.to_char(Job.period_end, "YYYY-MM-DD"),
            )
            .order_by(Job.next_action_at, Job.created_at, Job.id)
            .limit(1)
            .with_for_update(of=Job, skip_locked=True)
        )
        if due is None:
            return 0
        # run_step rechecks actor permissions, config and route before any provider call.
        claimed = claim_due(self.session, now, job_ids=[due], max_steps=1)
        self.session.commit()
        if not claimed:
            return 0
        dispatch = self._dispatch or self._production_dispatch()
        try:
            dispatch(claimed[0])
        except Exception:
            self._release(claimed[0])
            logger.warning("wfs_follow_up_dispatch_deferred job_id=%s", due)
            return 0
        return 1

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
        from app.modules.wfs_fees.report_sync.store_route import runnable_stores

        stores, diagnostic = runnable_stores()
        if diagnostic:
            raise WalmartWfsFeeSyncError(diagnostic)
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
        if config is None or not config.is_enabled or config.interface_id != run.interface_id:
            raise WalmartWfsFeeSyncError("WFS_REPORT_NOT_AUTHORIZED")
        return config

    def _fail_run(self, run: IntegrationSyncRun, error: str) -> str:
        run.status = "failed"
        run.error_code = error[:128]
        run.error_message = {
            "WFS_REPORT_NO_STORES": "没有可运行的店，请核对财务线路、网关授权和店铺映射",
            "WFS_REPORT_ALLOWLIST_EMPTY": "财务 WFS 尚未选择公共网关店铺",
            "WFS_REPORT_GATEWAY_REQUIRED": "财务 WFS 店铺未启用公共网关或缺少授权，已暂停",
            "WFS_REPORT_MAPPING_MISSING": "财务线路或网关授权未匹配有效店铺映射",
            "WALMART_FINANCE_ROUTE_INVALID": "财务网关店铺配置与执行模式不匹配",
            "WFS_REPORT_RANGE_BLOCKED": "所选范围有冲突或需人工复核",
            "DATA_SCOPE_DENIED": "发起人当前无权运行所选店铺",
        }.get(error, error)
        run.finished_at = self._clock()
        if run.trigger_type in ("backfill", "retry") and run.id:
            for item in self.repository.list_work_items_for_run(run.id):
                if item.status == "queued":
                    item.status = "failed"
                    item.error_code = run.error_code
                    item.finished_at = run.finished_at
                    run.work_items_failed += 1
        self.session.commit()
        logger.warning("wfs_report_tick_failed run_id=%s error_code=%s", run.id, error)
        return "failed"
