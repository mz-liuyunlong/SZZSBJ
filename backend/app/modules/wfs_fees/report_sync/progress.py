"""Read current report outcomes without changing scheduler status or counters."""

from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.modules.integration_sync.models import IntegrationSyncRunEvent
from app.modules.integration_sync.schemas import SyncRunRead, WfsReportProgress
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.wfs_fees.models import WalmartWfsFeeFile
from app.modules.wfs_fees.report_models import ACTIVE_STATUSES, REPORT_TYPES, WalmartWfsReportJob
from app.modules.wfs_fees.report_sync.backfill import store_grants
from app.modules.wfs_fees.service import SOURCE_REF


def attach_progress(
    session: Session, rows: list[SyncRunRead], actor: str | None
) -> list[SyncRunRead]:
    runs = {
        row.id: row
        for row in rows
        if row.provider == WALMART_WFS_FEE_PROVIDER
        and row.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
    }
    if not runs or not actor:
        return rows
    scopes = {
        source: store_grants(session, actor, source, "page:data-center:task-center:view")
        for source in {r.source_account_ref for r in runs.values()}
    }
    if not any(scopes.values()):
        return rows
    links: dict[UUID, list[UUID]] = {}
    events = session.execute(
        select(IntegrationSyncRunEvent.run_id, IntegrationSyncRunEvent.safe_details).where(
            IntegrationSyncRunEvent.run_id.in_(runs),
            IntegrationSyncRunEvent.event_type == "report_jobs_resolved",
            IntegrationSyncRunEvent.message_code == "WFS_REPORT_JOBS_RESOLVED",
        )
    )
    for run_id, details in events:
        ids = details.get("job_ids") if isinstance(details, dict) else None
        if isinstance(ids, list):
            for raw in ids:
                try:
                    job_id = UUID(str(raw))
                except ValueError:
                    continue
                links.setdefault(run_id, []).append(job_id)
    if not links:
        return rows
    # WFS stores financial jobs under the fixed financial source, separate from
    # the task-center source account. An event binds the exact job to the scoped run.
    jobs = {
        j.id: j
        for j in session.scalars(
            select(WalmartWfsReportJob).where(
                WalmartWfsReportJob.id.in_({i for ids in links.values() for i in ids}),
                WalmartWfsReportJob.source_account_ref == SOURCE_REF,
            )
        )
    }
    visible = {}
    for run_id, ids in links.items():
        allowed = scopes[runs[run_id].source_account_ref]
        visible[run_id] = [
            job
            for key in dict.fromkeys(ids)
            if (job := jobs.get(key)) and ("*" in allowed or job.store_id in allowed)
        ]
    # schedule() stamps all rows in a single planning pass with the same UTC instant.
    # Only expand automatic runs with a visible scheduled fee report as an anchor.
    batches = {
        rid: {_batch(j) for j in group if j.origin == "schedule" and j.report_type in REPORT_TYPES}
        for rid, group in visible.items()
        if runs[rid].trigger_type == "schedule"
    }
    keys = {key for group in batches.values() for key in group}
    peers = {}
    model = WalmartWfsReportJob
    if keys:
        for job in session.scalars(
            select(model)
            .where(
                model.source_account_ref == SOURCE_REF,
                model.origin == "schedule",
                tuple_(
                    model.created_at, model.report_type, model.period_start, model.period_end
                ).in_(keys),
            )
            .order_by(model.store_code)
        ):
            peers.setdefault(_batch(job), []).append(job)
    expanded = {}
    for rid, batch in batches.items():
        allowed = scopes[runs[rid].source_account_ref]
        expanded[rid] = [
            job
            for key in sorted(batch)
            for job in peers.get(key, [])
            if "*" in allowed or job.store_id in allowed
        ]
    unique = {j.id: j for group in [*visible.values(), *expanded.values()] for j in group}
    progress = _progress(session, list(unique.values()))
    for rid, group in visible.items():
        runs[rid].wfs_reports = [progress[j.id] for j in group] or None
        runs[rid].wfs_batch_reports = [progress[j.id] for j in expanded.get(rid, [])] or None
    return rows


def _batch(job: WalmartWfsReportJob):
    return job.created_at, job.report_type, job.period_start, job.period_end


def _progress(session: Session, jobs: list[WalmartWfsReportJob]) -> dict[UUID, WfsReportProgress]:
    file_ids = set()
    for job in jobs:
        for raw in job.file_ids or []:
            try:
                file_ids.add(UUID(str(raw)))
            except ValueError:
                continue
    f = WalmartWfsFeeFile
    files = (
        {
            (row.store_id, str(row.id)): row
            for row in session.execute(
                select(f.store_id, f.id, f.rows_new, f.rows_duplicate).where(
                    f.source_account_ref == SOURCE_REF, f.id.in_(file_ids)
                )
            )
        }
        if file_ids
        else {}
    )
    result = {}
    for job in jobs:
        linked = [
            files.get((job.store_id, key)) for key in dict.fromkeys(map(str, job.file_ids or []))
        ]
        complete = bool(linked) and None not in linked and job.status == "imported"
        result[job.id] = WfsReportProgress(
            store_code=job.store_code,
            report_type=job.report_type,
            period_start=job.period_start,
            period_end=job.period_end,
            status=job.status,
            download_ready=job.walmart_status == "READY",
            error_code=job.error_code,
            next_action_at=job.next_action_at if job.status in ACTIVE_STATUSES else None,
            submitted_at=job.submitted_at,
            finished_at=job.finished_at,
            rows_new=sum(r.rows_new for r in linked if r) if complete else None,
            rows_duplicate=sum(r.rows_duplicate for r in linked if r) if complete else None,
        )
    return result
