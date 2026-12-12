"""Approval-only clearance lifecycle publisher, atomic with application approval.

When local write storage is separate, an override is recorded ONLY in local
55433 tables. Real Listing MART (15432) remains unchanged and never flushed.
Production reuses the same transaction for override + Listing MART + approval.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session


def verified_running_lifecycle(
    storage: Session, *, listing: object, cutoff: date, lock: bool = False
):
    """Only repair a stale MART when the original approval override still owns it."""
    if listing.lifecycle_status == "已归档":
        return None
    query = """
        SELECT c.id AS application_id, a.reviewed_by AS actor
        FROM biz_clearance_applications c
        JOIN app_approval_requests a ON a.id=c.approval_id
        JOIN biz_listing_lifecycle_manual_states m
          ON m.source_account_ref=c.source_account_ref
         AND m.store_id=c.store_id AND m.item_id=c.item_id
        WHERE c.source_account_ref=:account AND c.store_id=:store AND c.item_id=:item
          AND c.status='running' AND c.approved_qty>0
          AND c.approved_at IS NOT NULL AND c.approved_date_la<=:cutoff
          AND a.status='approved' AND a.approval_type='clearance_request'
          AND a.source_account_ref=c.source_account_ref
          AND CAST(a.business_ref AS text)=CAST(c.id AS text)
          AND a.reviewed_at IS NOT NULL AND a.reviewed_by=m.updated_by
          AND m.stage='清货期'
          AND m.reason='WFS清货审批通过 ' || CAST(c.id AS text)
    """
    rows = list(
        storage.execute(
            text(query + (" FOR UPDATE OF c,a,m" if lock else "")),
            {
                "account": listing.source_account_ref,
                "store": listing.store_id,
                "item": listing.item_id,
                "cutoff": cutoff,
            },
        ).mappings()
    )
    return rows[0] if len(rows) == 1 else None


def restore_verified_running_lifecycle(
    storage: Session, *, listing: object, cutoff: date
) -> bool:
    """Repair only the current projection, not approval history or manual state."""
    from app.modules.listing_rule_config.evaluation_publication import (
        assert_evaluation_write_target,
    )

    assert_evaluation_write_target(storage)
    row = verified_running_lifecycle(storage, listing=listing, cutoff=cutoff, lock=True)
    if row is None or listing.lifecycle_status == "清货期":
        return False
    storage.execute(
        text("""
            INSERT INTO biz_listing_lifecycle_manual_history
              (id,source_account_ref,store_id,item_id,listing_id,msku,
               previous_stage,new_stage,reason,actor_ref,changed_at)
            VALUES (:id,:account,:store,:item,:listing,:msku,
                    :previous,'清货期',:reason,'system',:timestamp)
        """),
        {
            "id": uuid4(),
            "account": listing.source_account_ref,
            "store": listing.store_id,
            "item": listing.item_id,
            "listing": listing.id,
            "msku": listing.msku,
            "previous": listing.lifecycle_status,
            "reason": f"WFS已审批清货生命周期恢复 {row['application_id']}",
            "timestamp": datetime.now(UTC),
        },
    )
    listing.lifecycle_status = "清货期"
    listing.product_grade = None
    storage.flush()
    return True


def publish_approved_lifecycle(
    storage: Session,
    *,
    listing: object,
    actor: str,
    application_id: object,
    read_only_source: bool,
) -> None:
    now = datetime.now(UTC)
    previous = getattr(listing, "lifecycle_status", None)
    reason = f"WFS清货审批通过 {application_id}"
    key = {
        "account": listing.source_account_ref,
        "store": listing.store_id,
        "item": listing.item_id,
        "listing": listing.id,
        "msku": listing.msku,
        "previous": previous,
        "stage": "清货期",
        "reason": reason[:200],
        "actor": actor,
        "timestamp": now,
        "id": uuid4(),
    }
    # These two writes AND the approval decision must commit atomically.
    storage.execute(
        text("""
        INSERT INTO biz_listing_lifecycle_manual_states
          (source_account_ref,store_id,item_id,stage,reason,updated_by,updated_at)
        VALUES (:account,:store,:item,:stage,:reason,:actor,:timestamp)
        ON CONFLICT (source_account_ref,store_id,item_id) DO UPDATE
        SET stage=excluded.stage,reason=excluded.reason,
            updated_by=excluded.updated_by,updated_at=excluded.updated_at
    """),
        key,
    )
    storage.execute(
        text("""
        INSERT INTO biz_listing_lifecycle_manual_history
          (id,source_account_ref,store_id,item_id,listing_id,msku,
           previous_stage,new_stage,reason,actor_ref,changed_at)
        VALUES (:id,:account,:store,:item,:listing,:msku,
                :previous,:stage,:reason,:actor,:timestamp)
    """),
        key,
    )
    if not read_only_source:
        # Only same-DB production transaction changes real Listing immediately.
        listing.lifecycle_status = "清货期"
        listing.product_grade = None
