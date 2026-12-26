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
    """Do not advertise completed linkage when any account work remains.

    The existing task-center status enum has no partial state. Use an explicit
    pending code on a non-success terminal run; the next scheduled run resumes
    the durable queue. This is not a permanent failure of queued work.
    """
    if result.errors or result.failed:
        return (
            "failed",
            "BASE_LINKAGE_QUEUE_ERRORS",
            "基础数据联动存在失败或待重试任务",
        )
    if result.queued or result.running:
        return (
            "failed",
            "BASE_LINKAGE_QUEUE_PENDING",
            "本批已处理，仍有待执行任务；下次调度继续",
        )
    return "succeeded", None, None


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
    run.status, run.error_code, run.error_message = batch_terminal(result)
    run.finished_at = q._now(session)
    service._event(
        run_id,
        "running",
        run.status,
        run.error_code or "BASE_LINKAGE_QUEUE_DRAINED",
        safe_details=asdict(result),
    )
    session.commit()
