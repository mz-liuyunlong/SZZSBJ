"""Reconcile system-owned promotion-failure requests after a confirmed success.

Pending requests are withdrawn; active approved requests are terminated without
rewriting approval history. Completed and archived requests remain protected.
No external actions, no commit; caller owns the isolated transaction.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from app.modules.listing_rule_config.clearance_workflow import ACTOR, PREFIX, infringement_tag
from app.modules.listing_rule_config.evaluation_publication import assert_evaluation_write_target

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def is_forced_application(row: dict) -> bool:
    # Marker prefixes are reserved for the system actor, not operator notes.
    return row.get("applicant_ref") == ACTOR and str(row.get("note") or "").startswith(PREFIX)


def reversal_eligible(row: dict, approval: dict, *, key: tuple[str, str, str]) -> bool:
    if not is_forced_application(row) or not re.fullmatch(
        r"LISTING_V3_FORCED:promotion_fail:[0-9a-f]{64}", str(row.get("note"))
    ):
        return False
    if tuple(row.get(k) for k in ("source_account_ref", "store_id", "item_id")) != key:
        return False
    if (
        row.get("status") != "pending"
        or row.get("approved_at") is not None
        or row.get("approved_date_la") is not None
    ):
        return False
    if row.get("approval_id") is None or approval.get("id") != row["approval_id"]:
        return False
    if (
        approval.get("status") != "submitted"
        or approval.get("reviewed_at") is not None
        or approval.get("reviewed_by") is not None
    ):
        return False
    if (
        approval.get("approval_type") != "clearance_request"
        or str(approval.get("business_ref")) != str(row.get("id"))
        or approval.get("source_account_ref") != key[0]
    ):
        return False
    try:
        approved = row.get("approved_qty")
        sold = Decimal(str(row.get("sold_qty")))
        return (approved is None or Decimal(str(approved)) == 0) and sold.is_finite() and sold == 0
    except (InvalidOperation, TypeError, ValueError):
        return False


def _amount(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def approved_reversal_eligible(
    row: dict, approval: dict, *, key, decision, sold, manual: dict | None
) -> bool:
    from app.modules.listing_rule_config.new_product_workflow import _aware

    if (
        not is_forced_application(row)
        or not re.fullmatch(r"LISTING_V3_FORCED:promotion_fail:[0-9a-f]{64}", str(row.get("note")))
        or tuple(row.get(k) for k in ("source_account_ref", "store_id", "item_id")) != key
    ):
        return False
    if row.get("status") != "running" or row.get("finished_at") is not None:
        return False
    if decision.key != key or decision.event != "promotion_pass" or not decision.event_id:
        return False
    when, approved_at = _aware(decision.effective_at), _aware(row.get("approved_at"))
    reviewed_at = _aware(approval.get("reviewed_at"))
    if (
        when is None
        or approved_at is None
        or reviewed_at is None
        or when <= max(approved_at, reviewed_at)
    ):
        return False
    if (
        row.get("approved_date_la") is None
        or row.get("approval_id") is None
        or approval.get("id") != row["approval_id"]
    ):
        return False
    if (
        approval.get("status") != "approved"
        or approval.get("reviewed_by") != ACTOR
        or approval.get("approval_type") != "clearance_request"
        or str(approval.get("business_ref")) != str(row.get("id"))
        or approval.get("source_account_ref") != key[0]
    ):
        return False
    if manual is not None and (
        manual.get("stage") != "清货期"
        or manual.get("updated_by") != ACTOR
        or manual.get("reason") != f"WFS清货审批通过 {row['id']}"
    ):
        return False
    target, saved, actual = (
        _amount(v) for v in (row.get("approved_qty"), row.get("sold_qty"), sold)
    )
    return (
        target is not None
        and target > 0
        and saved is not None
        and actual is not None
        and max(saved, actual) < target
    )


def reconcile_promotion_reversal(
    session: Session, *, listing: Any, review: Any, account_refs: frozenset[str]
) -> str | None:
    """Return pending/running for the reconciled old request; caller owns rollback."""
    if (
        review.exit.reason != "RESULT_REVERSAL_REQUIRES_RECONCILIATION"
        or review.decision.event != "promotion_pass"
    ):
        return None
    assert_evaluation_write_target(session)
    if not session.in_transaction():
        raise RuntimeError("EXPLICIT_TRANSACTION_REQUIRED")
    key = (listing.source_account_ref, listing.store_id, listing.item_id)
    if key[0] not in account_refs or review.decision.key != key:
        raise ValueError("REVERSAL_SCOPE_MISMATCH")
    if listing.lifecycle_status == "已归档" or infringement_tag(listing.product_tags_json):
        return None
    from datetime import UTC, datetime
    from uuid import uuid4

    from sqlalchemy import select, text

    from app.modules.clearance import service as clearance
    from app.modules.data_pages.models import ListingArchiveState
    from app.modules.listing_rule_config.pass_workflow import pass_marker

    if session.scalar(
        select(ListingArchiveState.is_archived).where(ListingArchiveState.listing_id == listing.id)
    ):
        return None
    params = dict(zip(("a", "s", "i"), key, strict=False))
    rows = list(
        session.execute(
            text("""SELECT * FROM biz_clearance_applications
        WHERE source_account_ref=:a AND store_id=:s AND item_id=:i
          AND status IN ('pending','running') FOR UPDATE"""),
            params,
        ).mappings()
    )
    if len(rows) != 1:
        return None
    row = dict(rows[0])
    if not is_forced_application(row):
        return None
    approval = (
        session.execute(
            text("""SELECT * FROM app_approval_requests
        WHERE id=:id FOR UPDATE"""),
            {"id": row["approval_id"]},
        )
        .mappings()
        .first()
    )
    if approval is None:
        return None
    if row["status"] == "pending":
        if (
            review.manual_locked
            or listing.lifecycle_status == "清货期"
            or not reversal_eligible(row, dict(approval), key=key)
        ):
            return None
        note = "Listing V3: corrected promotion result; unapproved failure request withdrawn"
        first = session.execute(
            text("""UPDATE biz_clearance_applications SET status='cancelled',
            version=version+1,updated_at=now()
            WHERE id=:id AND status='pending' AND version=:version"""),
            {"id": row["id"], "version": row["version"]},
        )
        second = session.execute(
            text("""UPDATE app_approval_requests SET status='withdrawn',
            version=version+1,updated_at=now()
            WHERE id=:id AND status='submitted' AND version=:version"""),
            {"id": approval["id"], "version": approval["version"]},
        )
        if first.rowcount != 1 or second.rowcount != 1:
            raise RuntimeError("REVERSAL_CONCURRENT_CHANGE")
        details = {
            "old_marker": row["note"],
            "new_event_id": review.decision.event_id,
            "reason": note,
        }
        clearance._event(session, row["id"], "cancelled", ACTOR, details)
        clearance._approval_event(session, approval["id"], "withdrawn", ACTOR, note, details)
        session.flush()
        return "pending"
    if listing.lifecycle_status != "清货期":
        return None
    manuals = list(
        session.execute(
            text("""SELECT stage,updated_by,reason FROM biz_listing_lifecycle_manual_states
        WHERE source_account_ref=:a AND store_id=:s AND item_id=:i FOR UPDATE"""),
            params,
        ).mappings()
    )
    if len(manuals) > 1 or (review.manual_locked and not manuals):
        return None
    manual = dict(manuals[0]) if manuals else None
    sold = clearance._sales_since_approval(session, row)
    if not approved_reversal_eligible(
        row, dict(approval), key=key, decision=review.decision, sold=sold, manual=manual
    ):
        return None
    marker = pass_marker(review.decision)
    if session.scalar(
        text("""SELECT EXISTS (SELECT 1 FROM biz_listing_lifecycle_manual_history
        WHERE source_account_ref=:a AND store_id=:s AND item_id=:i AND actor_ref='system'
        AND split_part(reason, ';', 1)=:marker)"""),
        {**params, "marker": marker},
    ):
        return None
    progress = max(_amount(row["sold_qty"]), _amount(sold))
    note = "Listing V3: corrected promotion result; active system clearance terminated"
    updated = session.execute(
        text("""UPDATE biz_clearance_applications
        SET status='cancelled',sold_qty=:sold,finished_at=now(),
            finished_by=:actor,finish_reason=:reason,
            version=version+1,updated_at=now()
            WHERE id=:id AND status='running' AND version=:version"""),
        {
            "id": row["id"],
            "version": row["version"],
            "sold": progress,
            "actor": ACTOR,
            "reason": note,
        },
    )
    if updated.rowcount != 1:
        raise RuntimeError("REVERSAL_CONCURRENT_CHANGE")
    if manual is not None:
        removed = session.execute(
            text("""DELETE FROM biz_listing_lifecycle_manual_states
            WHERE source_account_ref=:a AND store_id=:s AND item_id=:i AND stage='清货期'
              AND updated_by=:actor AND reason=:reason"""),
            {**params, "actor": ACTOR, "reason": manual["reason"]},
        )
        if removed.rowcount != 1:
            raise RuntimeError("REVERSAL_MANUAL_LOCK_CHANGED")
    details = {
        "old_marker": row["note"],
        "new_event_id": review.decision.event_id,
        "reason": note,
        "approval_id": str(approval["id"]),
        "approved_qty": str(row["approved_qty"]),
        "sold_qty": str(progress),
    }
    clearance._event(session, row["id"], "cancelled", ACTOR, details)
    # Approval stays approved: historical reviewer, decision, quantity and timestamp are untouched.
    session.execute(
        text("""INSERT INTO biz_listing_lifecycle_manual_history
        (id,source_account_ref,store_id,item_id,listing_id,msku,
         previous_stage,new_stage,reason,actor_ref,changed_at)
        VALUES (:id,:a,:s,:i,:listing,:msku,'清货期','启动期',:reason,:actor,:at)"""),
        {
            **params,
            "id": uuid4(),
            "listing": listing.id,
            "msku": listing.msku,
            "reason": f"{marker};previous_grade={listing.product_grade or 'none'}",
            "actor": ACTOR,
            "at": datetime.now(UTC),
        },
    )
    listing.lifecycle_status = "启动期"
    listing.product_grade = None
    session.flush()
    return "running"
