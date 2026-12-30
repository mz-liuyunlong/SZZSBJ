"""Staged task-center adapter; consumers and activation remain separate gates."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage import release_policy
from app.modules.base_data_linkage.dispatch import BatchOutcome, Processor, drain_batch

PROVIDER = "internal"
INTERFACE_KEY = "baseDataOperatingLinkage"
HANDLER_KEY = "internal.base_data.operating_linkage.v1"
ENDPOINT = "/internal/base-data/operating-linkage"
SCHEDULE = "*/5 * * * *"


def is_linkage_interface(interface: object) -> bool:
    expected = dict(
        provider=PROVIDER,
        interface_key=INTERFACE_KEY,
        method="POST",
        endpoint_path=ENDPOINT,
        request_kind="offset_page",
        handler_key=HANDLER_KEY,
    )
    return all(getattr(interface, key, None) == value for key, value in expected.items())


def ready_processor() -> Processor | None:
    # Period rates use the normal operating runner. Never require enabling
    # the unrelated experimental statement-amount reader.
    if not (release_policy.allow_operating() or release_policy.allow_wfs_period_write()):
        return None
    from app.modules.base_data_linkage.consumer import build_staged_processor

    return build_staged_processor()


def stage_registration(session: Session, *, accounts: frozenset[str]) -> int:
    """Explicit caller-owned transaction. New registrations are DISABLED.

    Repeat registration never edits operator configuration or schedules work.
    Only known accounts from the existing source identity universe are accepted.
    """
    from app.modules.data_pages.models import WalmartListingDimension
    from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncConfig
    from app.modules.sku_detail.models import LingxingSkuIdentity

    actual = set(session.scalars(select(WalmartListingDimension.source_account_ref).distinct()))
    actual.update(session.scalars(select(LingxingSkuIdentity.source_account_ref).distinct()))
    if (
        not accounts
        or not accounts <= actual
        or any(not a.strip() or a != a.strip() for a in accounts)
    ):
        raise ValueError("BASE_LINKAGE_ACCOUNT_SCOPE_INVALID")
    it, ct = IntegrationInterface.__table__, IntegrationSyncConfig.__table__
    session.execute(
        insert(it)
        .values(
            id=uuid4(),
            provider=PROVIDER,
            interface_key=INTERFACE_KEY,
            display_name="\u57fa\u7840\u6570\u636e\u81ea\u52a8\u8054\u52a8",
            method="POST",
            endpoint_path=ENDPOINT,
            request_kind="offset_page",
            handler_key=HANDLER_KEY,
            contract_version="v1",
            outbound_enabled=False,
        )
        .on_conflict_do_nothing(index_elements=[it.c.provider, it.c.interface_key])
    )
    interface = session.scalar(
        select(IntegrationInterface)
        .where(
            IntegrationInterface.provider == PROVIDER,
            IntegrationInterface.interface_key == INTERFACE_KEY,
        )
        .with_for_update()
    )
    if not is_linkage_interface(interface) or interface is None:
        raise RuntimeError("BASE_LINKAGE_TASK_CONTRACT_INVALID")
    inserted = 0
    for account in sorted(accounts):
        result = session.execute(
            insert(ct)
            .values(
                id=uuid4(),
                interface_id=interface.id,
                source_account_ref=account,
                is_enabled=False,
                schedule_enabled=False,
                schedule_timezone="UTC",
                schedule_cron=SCHEDULE,
                next_run_at=None,
                max_attempts=1,
            )
            .on_conflict_do_nothing(index_elements=[ct.c.interface_id, ct.c.source_account_ref])
            .returning(ct.c.id)
        ).scalar_one_or_none()
        inserted += int(result is not None)
    return inserted


def _fence(session: Session, run_id: UUID) -> None:
    from app.modules.integration_sync.models import IntegrationSyncLock, IntegrationSyncRun

    # Never autoflush business writes while acquiring the publication fence.
    # Lock ordering matches the integration worker's stale-run recovery.
    with session.no_autoflush:
        lock = session.scalar(
            select(IntegrationSyncLock)
            .where(
                IntegrationSyncLock.run_id == run_id,
                IntegrationSyncLock.provider == PROVIDER,
                IntegrationSyncLock.interface_key == INTERFACE_KEY,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        run = session.scalar(
            select(IntegrationSyncRun)
            .where(IntegrationSyncRun.id == run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        now = q._now(session)
    if lock is None or lock.expires_at <= now or run is None or run.status != "running":
        raise q.LinkageLeaseLostError("BASE_LINKAGE_TASK_LEASE_LOST")
    lock.heartbeat_at = now
    lock.expires_at = now + timedelta(minutes=10)


def batch_terminal(result: BatchOutcome) -> tuple[str, str | None, str | None]:
    """Report productive SKU batches separately from a fully drained queue."""
    if result.errors or result.failed:
        return (
            "failed",
            "BASE_LINKAGE_QUEUE_ERRORS",
            "基础数据联动存在失败或待重试任务",
        )
    if result.sku_progress and result.succeeded and not result.running:
        return "succeeded", None, None
    if result.queued or result.running:
        return (
            "failed",
            "BASE_LINKAGE_QUEUE_PENDING",
            "本批已处理，仍有待执行任务；下次调度继续",
        )
    return "succeeded", None, None


LOCK_WAIT_LIMIT = timedelta(minutes=10)


def _previous_batch(session: Session, account: str) -> dict:
    """Use only the preceding terminal run under the existing interface lease."""
    from app.modules.integration_sync.models import IntegrationSyncRun as Run
    from app.modules.integration_sync.models import IntegrationSyncRunEvent as Event

    previous = (
        select(Run.id)
        .where(
            Run.provider == PROVIDER,
            Run.interface_key == INTERFACE_KEY,
            Run.source_account_ref == account,
            Run.finished_at.is_not(None),
        )
        .order_by(Run.finished_at.desc(), Run.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    return (
        session.scalar(
            select(Event.safe_details)
            .where(Event.run_id == previous, Event.event_type == "state_transition")
            .order_by(Event.sequence_no.desc())
            .limit(1)
        )
        or {}
    )


def _batch_report(result: BatchOutcome, now: datetime, previous: dict):
    details = asdict(result)
    status, code, message = batch_terminal(result)
    if (
        result.lock_wait
        and not result.attempted
        and not result.succeeded
        and result.queued
        and not result.running
        and code == "BASE_LINKAGE_QUEUE_PENDING"
    ):
        if result.queued < previous.get("queued", 0):
            previous = {}
        since = (
            datetime.fromisoformat(previous["wait_since"]) if previous.get("wait_since") else now
        )
        alerted = previous.get("wait_alerted", False)
        overdue = now - since >= LOCK_WAIT_LIMIT
        details.update(wait_since=since.isoformat(), wait_alerted=alerted or overdue)
        if overdue and not alerted:
            code = "BASE_LINKAGE_LOCK_STALLED"
            return "failed", code, "基础资料联动等锁已达 10 分钟，队列无进展", code, details
        # Only the scheduling pass completed. Work stays queued with its retry budget intact.
        event = "BASE_LINKAGE_LOCK_STILL_WAITING" if alerted else "BASE_LINKAGE_LOCK_WAIT"
        return "succeeded", None, None, event, details

    event = code or (
        "BASE_LINKAGE_BATCH_PROGRESS" if result.queued else "BASE_LINKAGE_QUEUE_DRAINED"
    )
    if not code and previous.get("wait_alerted"):
        event = "BASE_LINKAGE_LOCK_RESUMED" if result.queued else "BASE_LINKAGE_LOCK_DRAINED"
    return status, code, message, event, details


def execute_linkage(service, run) -> None:
    """The existing integration worker owns the run; queue owns business retries."""
    process = ready_processor()
    if process is None:
        service._fail(run, "BASE_LINKAGE_CONSUMER_NOT_READY")
        return
    from app.modules.integration_sync.models import IntegrationSyncRunWorkItem

    session, run_id, account = service.session, run.id, run.source_account_ref

    def fence():
        _fence(session, run_id)

    def progress(claim, ok, status):
        ordinal = run.work_items_total + 1
        now = datetime.now(UTC)
        session.add(
            IntegrationSyncRunWorkItem(
                id=uuid4(),
                run_id=run_id,
                ordinal=ordinal,
                request_kind="offset_page",
                scope_key=f"{claim.queue}:{claim.row_id}:{ordinal}",
                status="succeeded" if ok else "failed",
                attempt_count=claim.attempt,
                offset_value=ordinal - 1,
                length_value=1,
                request_safe_params={
                    "queue": claim.queue,
                    "generation": claim.generation,
                    "queue_status": status,
                },
                started_at=now,
                finished_at=now,
                error_code=None if ok else "BASE_LINKAGE_EXECUTION_FAILED",
            )
        )
        run.work_items_total = ordinal
        run.work_items_succeeded += int(ok)
        run.work_items_failed += int(not ok)

    from app.modules.base_data_linkage.plan import enqueue_rule_boundaries

    fence()
    if release_policy.allow_operating():
        enqueue_rule_boundaries(session, account)
    session.commit()

    result = drain_batch(session, account=account, process=process, fence=fence, progress=progress)
    fence()
    previous = _previous_batch(session, account)
    run.finished_at = q._now(session)
    run.status, run.error_code, run.error_message, event, details = _batch_report(
        result, run.finished_at, previous
    )
    service._event(run_id, "running", run.status, event, safe_details=details)
    session.commit()
