import logging
from uuid import UUID

import app.modules.media_assets.tasks  # noqa: F401
from app.celery_app import (
    celery_app,
    integration_sync_execution_queue,
    integration_sync_execution_queue_enabled,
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
        if integration_sync_execution_queue_enabled():
            canceled = IntegrationSyncRepository(session).cancel_covered_scheduled_runs(utc_now())
            session.commit()
            if canceled:
                logger.info("integration_sync_superseded_schedules count=%s", canceled)
        new_run_ids = scheduler.create_due_runs()
        recovery_run_ids = scheduler.recoverable_queued_run_ids()

    # Dedicated mode uses the same oldest-runnable selection as reservation,
    # including newly created runs; otherwise a new run could be blocked by
    # a younger recovery candidate for the entire recovery grace period.
    if integration_sync_execution_queue_enabled():
        with get_session_factory()() as session:
            run_ids = IntegrationSyncRepository(session).list_recoverable_queued_run_ids(
                utc_now(), limit=100
            )
    else:
        run_ids = list(dict.fromkeys((*recovery_run_ids, *new_run_ids)))
    if len(run_ids) > 1:
        logger.info(
            "integration_sync_dispatch_limited run_count=%s dispatched_run_id=%s deferred_count=%s",
            len(run_ids),
            run_ids[0],
            len(run_ids) - 1,
        )

    for run_id in run_ids[:1]:
        try:
            dispatch_sync_run(run_id)
        except TaskDispatchError:
            # The durable run remains queued. A later scheduler tick will pick
            # it up after the recovery grace window.
            logger.warning("integration_sync_dispatch_deferred run_id=%s", run_id)


def dispatch_sync_run(run_id: UUID) -> None:
    try:
        # Commit reservation before publishing; if publication is ambiguous or
        # fails, the queued run becomes eligible again after a bounded delay.
        with get_session_factory()() as session:
            repository = IntegrationSyncRepository(session)
            run = repository.reserve_dispatch(run_id, utc_now())
            if run is None:
                return
            soft, hard = execution_time_limits(run.provider, run.interface_key)
            session.commit()
        queue = integration_sync_execution_queue()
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
