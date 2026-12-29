import logging
from uuid import UUID

import app.modules.ads_billing.publish  # noqa: F401
import app.modules.media_assets.tasks  # noqa: F401
from app.celery_app import (
    celery_app,
    integration_sync_execution_queue,
    integration_sync_execution_queue_enabled,
    split_sync_enabled,
)
from app.db.session import get_session_factory
from app.modules.integration_sync.execution import SyncRunExecutionService
from app.modules.integration_sync.execution_registry import (
    DEFAULT_SYNC_HARD_LIMIT,
    DISPATCH_RESERVATION_SECONDS,
    SOFT_LIMIT_GRACE_SECONDS,
    execution_time_limits,
)
from app.modules.integration_sync.models import utc_now
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.scheduler import IntegrationSchedulerService

logger = logging.getLogger("app.integration_sync.tasks")


class TaskDispatchError(RuntimeError):
    """Safe queue-dispatch failure without broker details."""


@celery_app.task(  # type: ignore[misc]
    name="integration_sync.execute_sync_run",
    ignore_result=True,
    soft_time_limit=DEFAULT_SYNC_HARD_LIMIT - SOFT_LIMIT_GRACE_SECONDS,
    time_limit=DEFAULT_SYNC_HARD_LIMIT,
)
def execute_sync_run(run_id: str) -> None:
    parsed_run_id = UUID(run_id)
    with get_session_factory()() as session:
        SyncRunExecutionService(session).execute(parsed_run_id)
    # The original run is closed before starting optional extension work.
    try:
        from app.modules.new_products.sku_ad_foundation_runtime import after_sku_run

        with get_session_factory()() as projection_session:
            after_sku_run(projection_session, parsed_run_id)
    except Exception as exc:
        logger.warning("foundation_sku_task_failed error_type=%s", type(exc).__name__)


@celery_app.task(  # type: ignore[misc]
    name="integration_sync.scheduler_tick", ignore_result=True, soft_time_limit=45, time_limit=55
)
def scheduler_tick() -> None:
    with get_session_factory()() as session:
        scheduler = IntegrationSchedulerService(session)
        scheduler.recover_expired_runs()
        # Local pilot failures must not block unrelated scheduled tasks.
        try:
            from app.modules.ads_billing.publish import recover_handoffs

            recover_handoffs(session)
        except Exception as exc:
            session.rollback()
            logger.warning("ads_handoff_recovery_failed error_type=%s", type(exc).__name__)
        if integration_sync_execution_queue_enabled():
            canceled = IntegrationSyncRepository(session).cancel_covered_scheduled_runs(utc_now())
            session.commit()
            if canceled:
                logger.info("integration_sync_superseded_schedules count=%s", canceled)
        new_run_ids = scheduler.create_due_runs()
        dedicated = integration_sync_execution_queue_enabled()
        if dedicated:
            runs = IntegrationSyncRepository(session).reserve_scheduled_batch(utc_now())
            reserved = {
                r.id: (*execution_time_limits(r.provider, r.interface_key), r.provider)
                for r in runs
            }
            session.commit()
            run_ids = list(reserved)
        else:
            recovery_run_ids = scheduler.recoverable_queued_run_ids()
            run_ids = list(dict.fromkeys((*recovery_run_ids, *new_run_ids)))[:1]

    for run_id in run_ids:
        try:
            if dedicated:
                _publish_reserved(run_id, *reserved[run_id])
            else:
                dispatch_sync_run(run_id)
        except TaskDispatchError:
            # The durable run remains queued. A later scheduler tick will pick
            # it up after the recovery grace window.
            logger.warning("integration_sync_dispatch_deferred run_id=%s", run_id)

    # Continue confirmed reports only after normal scheduler dispatch, in a separate transaction.
    try:
        from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
            WalmartWfsFeeReportsHandler,
        )

        with get_session_factory()() as session:
            WalmartWfsFeeReportsHandler(session).follow_up()
    except Exception as exc:
        logger.warning("wfs_follow_up_deferred error_type=%s", type(exc).__name__)


def dispatch_sync_run(run_id: UUID) -> None:
    try:
        # Commit reservation before publishing; if publication is ambiguous or
        # fails, the queued run becomes eligible again after a bounded delay.
        with get_session_factory()() as session:
            repository = IntegrationSyncRepository(session)
            run = repository.reserve_dispatch(run_id, utc_now())
            if run is None:
                return
            provider = run.provider
            soft, hard = execution_time_limits(provider, run.interface_key)
            session.commit()
    except Exception:
        raise TaskDispatchError("task dispatch is unavailable") from None
    _publish_reserved(run_id, soft, hard, provider)


def _publish_reserved(run_id: UUID, soft: int, hard: int, provider: str) -> None:
    try:
        queue = (
            integration_sync_execution_queue(provider)
            if split_sync_enabled()
            else integration_sync_execution_queue()
        )
        execute_sync_run.apply_async(
            args=(str(run_id),),
            queue=queue,
            routing_key=queue,
            expires=DISPATCH_RESERVATION_SECONDS,
            soft_time_limit=soft,
            time_limit=hard,
        )
    except Exception:
        raise TaskDispatchError("task dispatch is unavailable") from None
