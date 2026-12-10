"""Apply confirmed new-product pass events in an isolated V3 transaction.

No production registration, no commit, no external calls. Re-read the current
workflow under the Listing row lock. A pass is a business event, not evidence
of a subsequent WFS receipt. Preserve workflow-owned audit history without
creating a permanent manual override that would freeze automatic lifecycle.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from app.modules.listing_rule_config.evaluation_publication import assert_evaluation_write_target
from app.modules.listing_rule_config.new_product_workflow import LA, DecisionEvidence

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

TARGETS = {"testing_pass": "打品期", "promotion_pass": "启动期"}
ALLOWED_PREVIOUS = {"testing_pass": {None, "测品期"}, "promotion_pass": {None, "测品期", "打品期"}}


@dataclass(frozen=True)
class PassOutcome:
    action: str
    reason: str
    stage: str | None = None
    marker: str | None = None


def pass_marker(decision: DecisionEvidence) -> str:
    if decision.event not in TARGETS or not decision.event_id or not all(decision.key):
        raise ValueError("INVALID_PASS_EVENT")
    raw = json.dumps(
        [*decision.key, decision.event, decision.event_id],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return "LISTING_V3_PASS:" + decision.event + ":" + sha256(raw.encode()).hexdigest()


def plan_pass(
    *,
    decision: DecisionEvidence,
    key: tuple[str, str, str],
    current_stage: str | None,
    proposed_stage: str | None,
    blocked: bool,
    already_applied: bool,
    cutoff: date,
) -> PassOutcome:
    """Only the approved source transition may initialize a new stage."""
    if decision.key != key:
        raise ValueError("PASS_SCOPE_MISMATCH")
    if decision.event not in TARGETS:
        return PassOutcome("none", "NO_CONFIRMED_PASS", current_stage)
    stamp = decision.effective_at
    if (
        not decision.event_id
        or not isinstance(stamp, datetime)
        or stamp.tzinfo is None
        or stamp.utcoffset() is None
    ):
        return PassOutcome("pending", "PASS_EVIDENCE_UNVERIFIED", current_stage)
    if stamp.astimezone(LA).date() > cutoff:
        return PassOutcome("pending", "EVENT_AFTER_CUTOFF", current_stage)
    marker = pass_marker(decision)
    target = TARGETS[decision.event]
    if blocked:
        return PassOutcome("pending", "WORKFLOW_PROTECTED", current_stage, marker)
    if already_applied:
        # Never roll a mature or manually corrected stage back by replaying a pass.
        return PassOutcome("none", "PASS_EVENT_ALREADY_APPLIED", current_stage, marker)
    if current_stage == target:
        return PassOutcome("none", "PASS_STAGE_ALREADY_PRESENT", current_stage, marker)
    if current_stage not in ALLOWED_PREVIOUS[decision.event]:
        return PassOutcome("pending", "PASS_PREVIOUS_STAGE_NOT_ELIGIBLE", current_stage, marker)
    if proposed_stage != target:
        return PassOutcome("pending", "PASS_STAGE_NOT_VERIFIED", current_stage, marker)
    return PassOutcome("apply", "CONFIRMED_PASS", target, marker)


def apply_pass(
    session: Session, *, listing_id: UUID, account_refs: frozenset[str], cutoff: date
) -> PassOutcome:
    """Use existing Listing + lifecycle audit tables; caller owns rollback.

    This function intentionally cannot be used against the production database
    or production SSH tunnel. It is a concrete writer for local transaction
    verification, not a hook into the live new-product endpoints.
    """
    assert_evaluation_write_target(session)
    if not session.in_transaction():
        raise RuntimeError("EXPLICIT_TRANSACTION_REQUIRED")
    from sqlalchemy import text

    from app.modules.listing_rule_config.evaluation_cycle import _load_listing, read_workflow

    listing = _load_listing(session, listing_id, account_refs, lock=True)
    key = (listing.source_account_ref, listing.store_id, listing.item_id)
    review = read_workflow(session, listing, account_refs)
    decision = review.decision
    blocked = (
        review.exit.action != "none"
        or review.manual_locked
        or review.pass_reason
        in {"MANUAL_STAGE_PROTECTED", "RESULT_REVERSAL_REQUIRES_RECONCILIATION"}
        or listing.lifecycle_status in {"清货期", "已归档"}
    )
    marker = (
        pass_marker(decision)
        if decision.event in TARGETS and decision.event_id and decision.key == key
        else None
    )
    duplicate = False
    params = dict(zip(("a", "s", "i"), key, strict=False))
    if marker:
        duplicate = bool(
            session.scalar(
                text("""SELECT EXISTS (
            SELECT 1 FROM biz_listing_lifecycle_manual_history
            WHERE source_account_ref=:a AND store_id=:s AND item_id=:i
              AND actor_ref='system' AND split_part(reason, ';', 1)=:marker
        )"""),
                {**params, "marker": marker},
            )
        )
    result = plan_pass(
        decision=decision,
        key=key,
        current_stage=listing.lifecycle_status,
        proposed_stage=review.pass_stage,
        blocked=blocked,
        already_applied=duplicate,
        cutoff=cutoff,
    )
    if result.action != "apply":
        return result
    # A stale/nonstandard grade from the testing phase or a prior E is not
    # carried into an operating phase. Preserve its value in the event audit.
    # Existing ABCD on promotion -> startup is still a valid grade until the
    # next actual financial rating; no fake grade is created here.
    previous_grade = listing.product_grade
    keep_grade = listing.lifecycle_status == "打品期" and previous_grade in {"A", "B", "C", "D"}
    reason = f"{result.marker};previous_grade={previous_grade or 'none'}"
    if len(reason) > 200:
        raise ValueError("PASS_AUDIT_REASON_TOO_LONG")
    session.execute(
        text("""INSERT INTO biz_listing_lifecycle_manual_history
        (id,source_account_ref,store_id,item_id,listing_id,msku,
         previous_stage,new_stage,reason,actor_ref,changed_at)
        VALUES (:id,:a,:s,:i,:listing,:msku,:previous,:stage,:reason,'system',:at)
    """),
        {
            **params,
            "id": uuid4(),
            "listing": listing.id,
            "msku": listing.msku,
            "previous": listing.lifecycle_status,
            "stage": result.stage,
            "reason": reason,
            "at": datetime.now(UTC),
        },
    )
    listing.lifecycle_status = result.stage
    if not keep_grade:
        listing.product_grade = None
    session.flush()
    return result
