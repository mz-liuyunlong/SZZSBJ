"""C/D follow-up creation and recovery from official grade snapshots."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.data_pages.models import ListingArchiveState, ListingManagementCurrentMart
from app.modules.listing_rule_config.models import (
    ListingEvaluationRun,
    ListingEvaluationSnapshot,
    ListingGradeFollowUpTask,
)


def is_published_cd(snapshot) -> bool:
    """A stage-only audit or a retained old grade is not a fresh C/D publication."""
    if not snapshot.published or snapshot.grade_candidate not in {"C", "D"}:
        return False
    if snapshot.publication_status == "published":
        return True  # historical official V2 publication, not a candidate
    return snapshot.publication_status == "v3_applied" and (
        "V3_APPLIED_GRADE_ACTION:publish" in (snapshot.evidence_json or [])
    )


def ensure_published_followup(session, snapshot, owner_ref, due_date_cn) -> bool:
    """Caller holds the Listing row lock; keep every existing task status intact."""
    if not is_published_cd(snapshot):
        return False
    existing = session.scalar(
        select(ListingGradeFollowUpTask.id)
        .where(
            ListingGradeFollowUpTask.listing_id == snapshot.listing_id,
            ListingGradeFollowUpTask.source_account_ref == snapshot.source_account_ref,
            ListingGradeFollowUpTask.store_id == snapshot.store_id,
            ListingGradeFollowUpTask.item_id == snapshot.item_id,
            ListingGradeFollowUpTask.cutoff_date_la == snapshot.cutoff_date_la,
        )
        .limit(1)
    )
    if existing is not None:
        return False
    session.add(
        ListingGradeFollowUpTask(
            snapshot_id=snapshot.id,
            listing_id=snapshot.listing_id,
            source_account_ref=snapshot.source_account_ref,
            store_id=snapshot.store_id,
            item_id=snapshot.item_id,
            msku=snapshot.msku,
            grade=snapshot.grade_candidate,
            cutoff_date_la=snapshot.cutoff_date_la,
            due_date_cn=due_date_cn,
            owner_ref=owner_ref,
            status="pending",
        )
    )
    return True


class ListingEvaluationBatchService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def run_daily_diagnostic(
        self,
        *,
        schedule_date_cn: date,
        cutoff_date_la: date,
        batch_size: int = 50,
        expected_rule_version: int | None = None,
    ) -> UUID:
        """Retired direct writer; never occupy or delete the governed daily run."""
        raise RuntimeError("LISTING_LEGACY_DIAGNOSTIC_RETIRED")

    def create_followups_for_published_run(self, *, run_id: UUID, commit: bool = True) -> int:
        """Recover absent tasks from a real publication, using its original China date.

        The normal evaluator creates the task atomically with the grade. This
        recovery path only fills omissions for the selected run, never resets
        a task or recreates a superseded/archived grade from history. Historical
        backup restoration is a separate operation, not an implicit backfill.
        """
        run = self.session.get(ListingEvaluationRun, run_id)
        if run is None or run.status not in {"succeeded", "partial"}:
            return 0
        snap = ListingEvaluationSnapshot
        listing = ListingManagementCurrentMart
        task = ListingGradeFollowUpTask
        exists = (
            select(task.id)
            .where(
                task.listing_id == snap.listing_id,
                task.source_account_ref == snap.source_account_ref,
                task.store_id == snap.store_id,
                task.item_id == snap.item_id,
                task.cutoff_date_la == snap.cutoff_date_la,
            )
            .exists()
        )
        archive = (
            select(ListingArchiveState.id)
            .where(
                ListingArchiveState.listing_id == listing.id,
                ListingArchiveState.is_archived.is_(True),
            )
            .exists()
        )
        rows = self.session.execute(
            select(snap, listing.owner_ref)
            .join(
                listing,
                (listing.id == snap.listing_id)
                & (listing.source_account_ref == snap.source_account_ref)
                & (listing.store_id == snap.store_id)
                & (listing.item_id == snap.item_id)
                & listing.msku.is_not_distinct_from(snap.msku),
            )
            .where(
                snap.run_id == run_id,
                snap.cutoff_date_la == run.cutoff_date_la,
                snap.rule_version == run.rule_version,
                snap.published.is_(True),
                snap.grade_candidate.in_(("C", "D")),
                snap.publication_status.in_(("published", "v3_applied")),
                listing.product_grade == snap.grade_candidate,
                listing.lifecycle_status.not_in(("测品期", "断货期", "清货期", "已归档")),
                ~archive,
                ~exists,
            )
            .order_by(listing.id)
            .with_for_update(of=listing)
        ).all()
        created = 0
        for snapshot, owner_ref in rows:
            created += int(
                ensure_published_followup(self.session, snapshot, owner_ref, run.schedule_date_cn)
            )
        if created:
            self.session.flush()
            if commit:
                self.session.commit()
        return created
