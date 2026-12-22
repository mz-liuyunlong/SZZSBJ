"""Read current report outcomes without changing scheduler status or counters."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.integration_sync.models import IntegrationSyncRunEvent
from app.modules.integration_sync.schemas import SyncRunRead, WfsReportProgress
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.wfs_fees.report_models import ACTIVE_STATUSES, WalmartWfsReportJob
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
    for run_id, ids in links.items():
        row = runs[run_id]
        allowed = scopes[row.source_account_ref]
        row.wfs_reports = [
            WfsReportProgress(
                store_code=job.store_code,
                report_type=job.report_type,
                period_start=job.period_start,
                period_end=job.period_end,
                status=job.status,
                download_ready=job.walmart_status == "READY",
                error_code=job.error_code,
                next_action_at=job.next_action_at if job.status in ACTIVE_STATUSES else None,
            )
            for key in dict.fromkeys(ids)
            if (job := jobs.get(key)) and ("*" in allowed or job.store_id in allowed)
        ] or None
    return rows
