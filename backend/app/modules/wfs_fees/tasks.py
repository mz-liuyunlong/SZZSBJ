"""WFS 费用报表自动拉取：一步一个 Celery 任务（wfs_fees.report_step）。

任务中心「沃尔玛 WFS 费用报表自动拉取」的处理器只排期、挑步骤、投这个任务，本身不调沃尔玛；
真正调沃尔玛的是这里，每步带 soft_time_limit / time_limit（提交 540 秒、查状态 300 秒、
下载 420 秒、评价加速器 600 秒，硬限再加 30 秒）。硬杀要 prefork 池（见运行手册）。
凭据、令牌不进 Celery 参数。
由 report_sync.store_route 只经授权店铺的公共网关 V3；
调沃尔玛之前先过 ``store_route.gate``（暂停即停）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

from app.celery_app import celery_app
from app.modules.wfs_fees.report_sync.steps import (
    LEASE_GRACE_SECONDS,
    Dispatch,
    StepContext,
    run_step,
)

log = logging.getLogger(__name__)

TASK_NAME = "wfs_fees.report_step"


class ReportStepDispatchError(RuntimeError):
    pass


def dispatch_step(item: Dispatch) -> None:
    """投一步。投之前调用方已经提交了 token 和租约。"""
    from app.celery_app import INTEGRATION_QUEUE

    try:
        report_step_task.apply_async(
            args=[str(item.job_id), str(item.token)],
            queue=INTEGRATION_QUEUE,
            routing_key=INTEGRATION_QUEUE,
            soft_time_limit=item.soft_limit,
            time_limit=item.hard_limit,
            # 租约到期前没被取走就作废；到期后处理器会换新 token 重投
            expires=item.hard_limit + LEASE_GRACE_SECONDS,
        )
    except Exception:
        raise ReportStepDispatchError("task dispatch is unavailable") from None


def production_context() -> StepContext:
    from celery.exceptions import SoftTimeLimitExceeded

    from app.core.config import get_settings
    from app.modules.wfs_fees.report_sync import store_route
    from app.modules.wfs_fees.report_sync.switches import review_statuses
    from app.modules.wfs_fees.service import WfsFeeService

    settings = get_settings()
    return StepContext(
        walmart=store_route.production_call(),
        gate=store_route.gate,
        service_factory=lambda session: WfsFeeService(session, settings),
        now=lambda: datetime.now(UTC),
        soft_timeout_errors=(SoftTimeLimitExceeded,),
        review_statuses=review_statuses(),
    )


@celery_app.task(name=TASK_NAME, ignore_result=True)  # type: ignore[misc]
def report_step_task(job_id: str, token: str) -> None:
    from app.db.session import get_session_factory

    with get_session_factory()() as session:
        outcome = run_step(session, UUID(job_id), UUID(token), production_context())
    # 只记任务号和结果码，不记响应内容
    log.info("wfs_report_step job_id=%s outcome=%s", job_id, outcome)
