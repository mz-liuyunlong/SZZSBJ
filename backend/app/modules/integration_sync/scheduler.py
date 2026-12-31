import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from celery.schedules import ParseException, crontab
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.modules.integration_sync.execution_registry import (
    DATA_PAGES_EXECUTABLE_INTERFACE_KEYS,
)
from app.modules.integration_sync.models import IntegrationSyncRun, IntegrationSyncRunEvent
from app.modules.integration_sync.refund_window import refund_window
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.wfs_cost_valuation_window import (
    WFS_COST_VALUATION_INTERFACE_KEY,
    wfs_cost_valuation_rolling_window,
)
from app.modules.integration_sync.wfs_settlement_window import wfs_settlement_rolling_window

logger = logging.getLogger(__name__)

CRON_SEARCH_DAYS = 40 * 366
QUEUED_RECOVERY_GRACE = timedelta(minutes=1)
LEGACY_PRODUCTLIST_LEASE_GRACE = timedelta(minutes=5)


class ScheduleExpressionError(ValueError):
    "Safe invalid-schedule error without echoing the cron expression."


def validate_cron_expression(expression: str) -> None:
    _parse_cron(expression)


def next_cron_instant(expression: str, after: datetime) -> datetime:
    "Return the first UTC cron instant strictly after ``after``."
    if after.utcoffset() is None:
        raise ScheduleExpressionError("SYNC_SCHEDULE_TIMEZONE_INVALID")

    schedule = _parse_cron(expression)
    reference = after.astimezone(UTC)
    minutes = sorted(int(value) for value in schedule.minute)
    hours = sorted(int(value) for value in schedule.hour)
    days_of_week = {int(value) for value in schedule.day_of_week}
    days_of_month = {int(value) for value in schedule.day_of_month}
    months = {int(value) for value in schedule.month_of_year}

    start_date = reference.date()
    for day_offset in range(CRON_SEARCH_DAYS):
        candidate_date = start_date + timedelta(days=day_offset)
        celery_weekday = (candidate_date.weekday() + 1) % 7
        if (
            candidate_date.month not in months
            or candidate_date.day not in days_of_month
            or celery_weekday not in days_of_week
        ):
            continue
        for hour in hours:
            for minute in minutes:
                candidate = datetime(
                    candidate_date.year,
                    candidate_date.month,
                    candidate_date.day,
                    hour,
                    minute,
                    tzinfo=UTC,
                )
                if candidate > reference:
                    return candidate

    raise ScheduleExpressionError("SYNC_SCHEDULE_HAS_NO_FUTURE_INSTANT")


def _parse_cron(expression: str) -> crontab:
    normalized = expression.strip()
    if not normalized or len(normalized) > 128:
        raise ScheduleExpressionError("SYNC_SCHEDULE_CRON_INVALID")
    try:
        return crontab.from_string(normalized)
    except (ParseException, TypeError, ValueError):
        raise ScheduleExpressionError("SYNC_SCHEDULE_CRON_INVALID") from None


class IntegrationSchedulerService:
    "Bounded UTC scheduler with durable next-run advancement."

    def __init__(self, session: Session, *, settings: Settings | None = None) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)
        self.settings = settings

    def recoverable_queued_run_ids(
        self,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> list[UUID]:
        if not 1 <= limit <= 100:
            raise ValueError("scheduler recovery batch limit is invalid")
        current = now or datetime.now(UTC)
        if current.utcoffset() is None:
            raise ValueError("scheduler recovery now must be timezone-aware")
        current = current.astimezone(UTC)
        return self.repository.list_recoverable_queued_run_ids(
            current - QUEUED_RECOVERY_GRACE,
            limit=limit,
        )

    def recover_expired_runs(
        self,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> list[UUID]:
        """Fail expired leases and orphan runs with durable worker-start evidence."""

        if not 1 <= limit <= 100:
            raise ValueError("scheduler expired-run batch limit is invalid")
        current = (now or datetime.now(UTC)).astimezone(UTC)
        recovered: list[UUID] = []
        for lock in self.repository.list_expired_locks_for_update(current, limit=limit):
            run = self.repository.get_run_for_update(lock.run_id, skip_locked=True)
            # A business transaction can hold the run row while fencing on the
            # lease. Do not wait in the opposite lock order or delete a busy lease.
            if run is None:
                continue
            if run.status == "running":
                self._fail_running_run(run, current, "SYNC_LOCK_LEASE_EXPIRED")
                recovered.append(run.id)
            self.repository.delete_lock(lock)

        remaining = limit - len(recovered)
        if remaining > 0:
            legacy_runs = self.repository.list_stale_unleased_productlist_runs_for_update(
                current - LEGACY_PRODUCTLIST_LEASE_GRACE,
                limit=remaining,
            )
            for run in legacy_runs:
                self._fail_running_run(run, current, "SYNC_LOCK_LEASE_MISSING")
                recovered.append(run.id)
        self.session.commit()
        try:
            from app.modules.integration_sync.wfs_recovery import enqueue_wfs_retries

            enqueue_wfs_retries(self.session, current, limit=limit)
        except Exception as exc:
            self.session.rollback()
            logger.warning("wfs_auto_retry_queue_failed error_type=%s", type(exc).__name__)
        return recovered

    def _fail_running_run(
        self,
        run: IntegrationSyncRun,
        finished_at: datetime,
        error_code: str,
    ) -> None:
        run.status = "failed"
        run.finished_at = finished_at
        run.error_code = error_code
        run.error_message = "同步任务租约已失效"
        running_work_items = self.repository.list_running_work_items_for_update(run.id)
        for work in running_work_items:
            work.status = "failed"
            work.finished_at = finished_at
            work.error_code = error_code
            work.error_message = "同步任务租约已失效"
        run.work_items_failed += len(running_work_items)
        self.repository.add_event(
            IntegrationSyncRunEvent(
                run_id=run.id,
                sequence_no=self.repository.next_event_sequence(run.id),
                event_type="state_transition",
                from_status="running",
                to_status="failed",
                message_code=error_code,
                safe_details=None,
                occurred_at=finished_at,
                actor_ref="scheduler",
            )
        )

    def create_due_runs(
        self,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> list[UUID]:
        if not 1 <= limit <= 100:
            raise ValueError("scheduler batch limit is invalid")

        current = now or datetime.now(UTC)
        if current.utcoffset() is None:
            raise ValueError("scheduler now must be timezone-aware")
        current = current.astimezone(UTC)

        configs = self.repository.list_due_configs(current, limit=limit)
        run_ids: list[UUID] = []
        try:
            for config in configs:
                scheduled_for = config.next_run_at
                if scheduled_for is None:
                    continue

                interface = self.repository.get_interface(config.interface_id)
                # Product Management is now schedulable from Sync Task settings.
                schedule_cron = config.schedule_cron
                if config.schedule_timezone != "UTC" or not schedule_cron:
                    config.next_run_at = None
                    continue

                try:
                    reference = max(scheduled_for.astimezone(UTC), current)
                    next_run_at = next_cron_instant(schedule_cron, reference)
                except ScheduleExpressionError:
                    config.next_run_at = None
                    continue

                is_data_pages = (
                    interface is not None
                    and interface.provider == "lingxing"
                    and interface.interface_key in DATA_PAGES_EXECUTABLE_INTERFACE_KEYS
                )
                if interface is None or (not interface.outbound_enabled and not is_data_pages):
                    config.next_run_at = next_run_at
                    continue

                key = f"schedule:{config.id}:{scheduled_for.astimezone(UTC).isoformat()}"
                existing = self.repository.find_run_by_idempotency(key)
                if existing is None:
                    window_start: datetime | None = None
                    window_end: datetime | None = None
                    if interface.interface_key == "wfsProfitOrder":
                        settings = self.settings or get_settings()
                        window_start, window_end = wfs_settlement_rolling_window(current, settings)
                    if (
                        interface.interface_key == "walmartReturnOrderList"
                        and interface.provider == "lingxing"
                    ):
                        window_start, window_end = refund_window(current, config.max_pages)
                    if (
                        interface.interface_key == WFS_COST_VALUATION_INTERFACE_KEY
                        and interface.provider == "lingxing"
                    ):
                        # 成本计价流水每次必须带窗口：定时按最近 60 天滚动
                        window_start, window_end = wfs_cost_valuation_rolling_window(current)
                    run = IntegrationSyncRun(
                        config_id=config.id,
                        interface_id=interface.id,
                        provider=interface.provider,
                        interface_key=interface.interface_key,
                        source_account_ref=config.source_account_ref,
                        trigger_type="schedule",
                        status="queued",
                        idempotency_key=key,
                        reason="scheduled_sync",
                        window_start=window_start,
                        window_end=window_end,
                        queued_at=current,
                        work_items_total=0,
                        work_items_succeeded=0,
                        work_items_failed=0,
                        records_seen=0,
                        records_written=0,
                    )
                    self.repository.add_run(run)
                    self.repository.add_event(
                        IntegrationSyncRunEvent(
                            run_id=run.id,
                            sequence_no=1,
                            event_type="state_transition",
                            from_status=None,
                            to_status="queued",
                            message_code="SYNC_RUN_QUEUED",
                            safe_details=None,
                            occurred_at=current,
                            actor_ref="scheduler",
                        )
                    )
                    run_ids.append(run.id)
                    if (
                        interface.provider == "lingxing"
                        and interface.interface_key == "wfsProfitOrder"
                    ):
                        from .offsite_backfill import queue_revisit

                        replay = queue_revisit(self.session, self.repository, run, current)
                        if replay is not None:
                            run_ids.append(replay)

                config.last_scheduled_at = current
                config.next_run_at = next_run_at

            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return run_ids
