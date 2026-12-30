"""Opt-in, no-secret Celery dispatch for durable Walmart remote jobs."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select, text

from app.celery_app import INTEGRATION_QUEUE, celery_app
from app.db.session import get_session_factory
from app.integrations.walmart.cohort import reviewed_source
from app.integrations.walmart.remote_dispatch import (
    DispatchRejected,
)
from app.integrations.walmart.remote_pipeline import collect_store_read_only, require_v3
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.walmart_remote.models import WalmartRemoteJob
from app.modules.walmart_remote.schedule import queue_due_stores


def _available(session, job):
    # Global PostgreSQL transaction lock serializes slot acquisition across workers.
    session.execute(text("SELECT pg_advisory_xact_lock(98261029)"))
    active = session.scalar(
        select(func.count(WalmartRemoteJob.id)).where(
            WalmartRemoteJob.status.in_(("running", "recovering"))
        )
    )
    if active is None or active >= 3:
        return False
    same_store = session.scalar(
        select(func.count(WalmartRemoteJob.id)).where(
            WalmartRemoteJob.store_id == job.store_id,
            WalmartRemoteJob.status.in_(("running", "recovering")),
        )
    )
    if same_store:
        return False
    source = reviewed_source()
    if source and job.source_account_ref != source:
        return False
    stores = session.scalars(
        select(LingxingStoreDimension).where(
            *([LingxingStoreDimension.source_account_ref == source] if source else []),
            LingxingStoreDimension.store_id == job.store_id,
            LingxingStoreDimension.platform_code == "walmart",
            LingxingStoreDimension.is_sync.is_(True),
        )
    ).all()
    return (
        len(stores) == 1
        and stores[0].source_account_ref == job.source_account_ref
        and (stores[0].store_name or "").startswith(job.store_code + "-")
    )


@celery_app.task(name="walmart_remote.execute", ignore_result=True)  # type: ignore[misc]
def execute_remote_job(job_id: str) -> None:
    """Only job ID in Celery; no token, credentials or data in broker/results."""
    try:
        require_v3()
    except DispatchRejected:
        return  # Preserve queued jobs; recovery of existing runs is separate.
    job_uuid = UUID(job_id)
    with get_session_factory()() as session:
        job = session.scalar(
            select(WalmartRemoteJob).where(WalmartRemoteJob.id == job_uuid).with_for_update()
        )
        if job is None or job.status != "queued":
            return
        if not _available(session, job):
            return
        store_code = job.store_code
        source_account_ref = job.source_account_ref
        store_id = job.store_id
        operations = tuple(job.operations)
        run_id = "wmt-" + job.id.hex
        job.run_id = run_id
        job.status = "running"
        job.started_at = started = datetime.now(UTC)
        session.commit()
    try:
        archive_path = os.getenv("SZZSBJ_WALMART_REMOTE_ARCHIVE_ROOT", "")
        if not archive_path or not Path(archive_path).is_absolute():
            raise ValueError("REMOTE_ARCHIVE_NOT_CONFIGURED")
        result = collect_store_read_only(
            store_code=store_code,
            store_id=store_id,
            operations=operations,
            archive_root=Path(archive_path),
            run_id=run_id,
            source_account_ref=source_account_ref,
        )
        error_code = None
    except DispatchRejected as exc:
        result = None
        error_code = str(exc)
    except Exception:
        result = None
        error_code = "WALMART_REMOTE_EXECUTION_FAILED"
    with get_session_factory()() as session:
        job = session.scalar(
            select(WalmartRemoteJob).where(WalmartRemoteJob.id == job_uuid).with_for_update()
        )
        if (
            job is None
            or job.status != "running"
            or job.run_id != run_id
            or job.started_at != started
        ):
            return
        # Definite preflight rejections have no job to recover.
        rejected = (error_code or "").startswith("GTIN_") or error_code in {
            "REMOTE_STORE_NOT_APPROVED",
            "REMOTE_OPERATION_DENIED",
            "REMOTE_SHIPMENT_DEPENDENCY_INVALID",
            "REMOTE_V3_EXECUTOR_REQUIRED",
            "REMOTE_V3_UNAVAILABLE",
        }
        job.status = "succeeded" if result else "failed" if rejected else "needs_review"
        job.error_code = error_code
        job.files_verified = result["files_verified"] if result else None
        job.finished_at = datetime.now(UTC)
        session.commit()
        if result:
            from app.modules.pmc_wfs.address_archive import after_archive

            after_archive(session, job, archive_path)


def dispatch_remote_job(job_id: UUID) -> None:
    """Celery stores only the opaque UUID."""
    require_v3()
    execute_remote_job.apply_async(
        args=(str(job_id),), queue=INTEGRATION_QUEUE, routing_key=INTEGRATION_QUEUE
    )


@celery_app.task(name="walmart_remote.scheduler_tick", ignore_result=True)  # type: ignore[misc]
def scheduler_tick() -> None:
    """Periodic scheduling; never passes Walmart credentials into Celery."""
    try:
        require_v3()
    except DispatchRejected:
        return
    with get_session_factory()() as session:
        job_ids = queue_due_stores(session, now=datetime.now(UTC))
        session.commit()
        # Retry only queued (never running/uncertain) jobs to repair broker loss.
        source = reviewed_source()
        pending = session.scalars(
            select(WalmartRemoteJob.id)
            .where(
                WalmartRemoteJob.status == "queued",
                *([WalmartRemoteJob.source_account_ref == source] if source else []),
            )
            .order_by(WalmartRemoteJob.created_at)
            .limit(30)
        ).all()
        job_ids = list(dict.fromkeys([*job_ids, *(str(value) for value in pending)]))
    for job_id in job_ids:
        execute_remote_job.apply_async(
            args=(job_id,),
            queue=INTEGRATION_QUEUE,
            routing_key=INTEGRATION_QUEUE,
        )


@celery_app.task(name="walmart_remote.recover", ignore_result=True)  # type: ignore[misc]
def recover_remote_job(job_id: str) -> None:
    """Recover verified local artifacts or resume a bound V3 checkpoint."""
    try:
        require_v3()
    except DispatchRejected:
        return
    with get_session_factory()() as session:
        job = session.scalar(
            select(WalmartRemoteJob).where(WalmartRemoteJob.id == UUID(job_id)).with_for_update()
        )
        if job is None or job.status != "needs_review" or not job.run_id:
            return
        store_code = job.store_code
        store_id = job.store_id
        operations = tuple(job.operations)
        if job.run_id != "wmt-" + job.id.hex or not _available(session, job):
            return
        account = job.source_account_ref
        run_id = job.run_id
        job.started_at = started = datetime.now(UTC)
        job.status = "recovering"
        session.commit()
    try:
        archive_root = Path(os.environ["SZZSBJ_WALMART_REMOTE_ARCHIVE_ROOT"])
        result = collect_store_read_only(
            store_code=store_code,
            source_account_ref=account,
            recover=True,
            store_id=store_id,
            run_id=run_id,
            operations=operations,
            archive_root=archive_root,
        )
    except Exception:
        # Keep the original run and its checkpoints for manual inspection.
        with get_session_factory()() as session:
            job = session.scalar(
                select(WalmartRemoteJob)
                .where(WalmartRemoteJob.id == UUID(job_id))
                .with_for_update()
            )
            if (
                job is not None
                and job.status == "recovering"
                and job.run_id == run_id
                and job.started_at == started
            ):
                job.status = "needs_review"
                job.finished_at = datetime.now(UTC)
                session.commit()
        return
    with get_session_factory()() as session:
        job = session.scalar(
            select(WalmartRemoteJob).where(WalmartRemoteJob.id == UUID(job_id)).with_for_update()
        )
        if (
            job is None
            or job.status != "recovering"
            or job.run_id != run_id
            or job.started_at != started
        ):
            return
        job.status = "succeeded"
        job.error_code = None
        job.files_verified = int(result["files_verified"])
        job.finished_at = datetime.now(UTC)
        session.commit()
        from app.modules.pmc_wfs.address_archive import after_archive

        after_archive(session, job, archive_root)


@celery_app.task(name="walmart_remote.recovery_tick", ignore_result=True)  # type: ignore[misc]
def recovery_tick() -> None:
    """Inspect a bounded number of uncertain runs; never start a fresh run."""
    try:
        require_v3()
    except DispatchRejected:
        return
    cutoff = datetime.now(UTC) - timedelta(minutes=45)
    with get_session_factory()() as session:
        # After an executor crash, an old RUNNING/RECOVERING state must not
        # permanently occupy a concurrency slot. Recover only the same run.
        session.execute(text("SELECT pg_advisory_xact_lock(98261029)"))
        stale = session.scalars(
            select(WalmartRemoteJob)
            .where(
                WalmartRemoteJob.status.in_(("running", "recovering")),
                WalmartRemoteJob.started_at < cutoff,
                WalmartRemoteJob.run_id.is_not(None),
            )
            .with_for_update(skip_locked=True)
            .limit(20)
        ).all()
        for item in stale:
            item.status = "needs_review"
            item.error_code = "REMOTE_EXECUTOR_TIMEOUT_REVIEW"
            item.finished_at = datetime.now(UTC) - timedelta(minutes=21)
        session.commit()
    with get_session_factory()() as session:
        source = reviewed_source()
        ids = session.scalars(
            select(WalmartRemoteJob.id)
            .where(
                *([WalmartRemoteJob.source_account_ref == source] if source else []),
                WalmartRemoteJob.status == "needs_review",
                WalmartRemoteJob.finished_at < cutoff,
                WalmartRemoteJob.run_id.is_not(None),
            )
            .order_by(WalmartRemoteJob.finished_at)
            .limit(20)
        ).all()
    for job_id in ids:
        recover_remote_job.apply_async(
            args=(str(job_id),),
            queue=INTEGRATION_QUEUE,
            routing_key=INTEGRATION_QUEUE,
        )
