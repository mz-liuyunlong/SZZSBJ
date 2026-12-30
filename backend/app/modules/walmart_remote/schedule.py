"""Twice-weekly authorized-store remote scheduler, read-only jobs only."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.integrations.walmart.cohort import reviewed_source
from app.integrations.walmart.remote_dispatch import (
    DispatchRejected,
    collection_stores,
)
from app.integrations.walmart.remote_pipeline import require_v3
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.walmart_remote.models import WalmartRemoteJob
from app.modules.walmart_remote.store_mapping import remote_store_mapping

PACIFIC = ZoneInfo("America/Los_Angeles")


def eligible_schedule(now: datetime) -> str | None:
    """Wednesday/Saturday at 09:00 Pacific, once per local calendar date."""
    if now.tzinfo is None:
        raise ValueError("SCHEDULE_TIMEZONE_REQUIRED")
    local = now.astimezone(PACIFIC)
    # Reconciliation ticks can arrive late; the date key prevents reruns.
    if local.weekday() not in (2, 5) or local.hour < 9:
        return None
    return local.strftime("%Y%m%d")


def queue_due_stores(session: Session, *, now: datetime) -> list[str]:
    """Return pending job IDs, never secrets. Caller enqueues after commit.

    Only queue independently verified active identities.
    """
    date_key = eligible_schedule(now)
    if date_key is None:
        return []
    try:
        require_v3()
        mapping = remote_store_mapping()
    except (ApiError, DispatchRejected):
        return []
    approved = collection_stores()
    active_mapping = {k: v for k, v in mapping.items() if v in approved}
    if not active_mapping:
        return []
    source = reviewed_source()
    existing = session.scalars(
        select(LingxingStoreDimension).where(
            *([LingxingStoreDimension.source_account_ref == source] if source else []),
            LingxingStoreDimension.store_id.in_(list(active_mapping)),
            LingxingStoreDimension.platform_code == "walmart",
            LingxingStoreDimension.is_sync.is_(True),
        )
    ).all()
    from collections import Counter

    counts = Counter(row.store_id for row in existing)
    jobs: list[WalmartRemoteJob] = []
    queued_ids: list[str] = []
    for row in existing:
        if counts[row.store_id] != 1 or not (row.store_name or "").startswith(
            active_mapping[row.store_id] + "-"
        ):
            continue
        key = "scheduled-" + date_key + "-" + active_mapping[row.store_id]
        prior = session.scalar(
            select(WalmartRemoteJob).where(
                WalmartRemoteJob.source_account_ref == row.source_account_ref,
                WalmartRemoteJob.store_id == row.store_id,
                WalmartRemoteJob.request_key == key,
            )
        )
        if prior is not None:
            if prior.status == "queued":
                queued_ids.append(str(prior.id))
            continue
        jobs.append(
            WalmartRemoteJob(
                source_account_ref=row.source_account_ref,
                store_id=row.store_id,
                store_code=active_mapping[row.store_id],
                requested_by="system:walmart-remote-schedule",
                request_key=key,
                operations=[
                    "wfs_inventory",
                    "inbound_shipments",
                    "inbound_shipment_items",
                    "inventory_log",
                ],
                status="queued",
            )
        )
    session.add_all(jobs)
    session.flush()
    return queued_ids + [str(job.id) for job in jobs]
