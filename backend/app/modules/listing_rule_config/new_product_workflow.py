"""V3 internal workflow evidence adapter, not a live workflow writer.

Read the existing confirmed assessment and tracking decisions. Repeated
confirmation is not a new launch. The interim startup rule uses the existing
first WFS sellable date; receipt helpers are retained for future use only.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from app.modules.listing_rule_config.evaluation_rules import WorkflowIntent, workflow_intent

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

LA = ZoneInfo("America/Los_Angeles")
Key = tuple[str, str, str]
FINAL = {"打品成功": "promotion_pass", "打品失败": "promotion_fail"}
ASSESS = {"passed": "testing_pass", "failed": "testing_fail"}
OPERATING = {"启动期", "上升期", "稳定期", "下滑期", "滞销期", "断货期", "修复期"}


def _aware(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(UTC)
    return None


def _identity(row: Any) -> Key:
    return row.source_account_ref, row.store_id, row.item_id


@dataclass(frozen=True)
class DecisionEvidence:
    key: Key
    event: str | None
    event_id: str | None = None
    effective_at: datetime | None = None
    reason: str = ""


@dataclass(frozen=True)
class ReceiptEvidence:
    """Internal contract for an independently verified positive WFS receipt.

    No API accepts this contract from a user. A future source adapter must
    prove actual WFS receipt and Listing identity, not shipment creation,
    delivery estimate, inventory delta, or a purchase order status.
    """

    key: Key
    received_at: datetime
    received_qty: Decimal
    source_ref: str
    actual_wfs_receipt: bool


def resolve_decision(
    *,
    key: Key,
    assessment: Any,
    current_result: str | None,
    current_result_at: datetime | None,
    manual: Any,
    events: Iterable[Any],
    approved_review: Any = None,
) -> DecisionEvidence:
    """Use authoritative current state, then prove its last transition.

    Manual decision rows are checked against the current projection because
    the existing service intentionally preserves the original final_result_at
    even when a user edits a final result. Historical conflicts stay pending.
    """
    if manual is not None and _identity(manual) != key:
        raise ValueError("TRACKING_SCOPE_MISMATCH")
    rows = list(events)
    if any(_identity(row) != key for row in rows):
        raise ValueError("EVENT_SCOPE_MISMATCH")
    manual_result = getattr(manual, "decision", None)
    if current_result in FINAL and manual_result in FINAL and current_result != manual_result:
        return DecisionEvidence(key, None, reason="TRACKING_RESULT_CONFLICT")
    result = current_result if current_result in FINAL else manual_result
    if result in FINAL:
        if manual_result == result:
            when = _aware(getattr(manual, "decided_at", None))
            version = getattr(manual, "version", None)
            relevant = []
            for row in rows:
                if row.event_type != "tracking_decision":
                    continue
                payload = row.payload_json
                if not isinstance(payload, dict):
                    continue
                stamp = _aware(row.created_at)
                rev = payload.get("version")
                if stamp is not None and isinstance(rev, int) and not isinstance(rev, bool):
                    relevant.append((rev, stamp, row, payload))
            relevant.sort(key=lambda x: (x[0], x[1]))
            if relevant:
                # Do not choose a random event if revision history conflicts.
                if len({x[0] for x in relevant}) != len(relevant):
                    return DecisionEvidence(key, None, reason="DUPLICATE_TRACKING_REVISION")
                latest = relevant[-1]
                if (
                    latest[0] != version
                    or latest[3].get("decision") != result
                    or when is None
                    or latest[1] < when
                ):
                    return DecisionEvidence(key, None, reason="TRACKING_EVENT_NOT_CURRENT")
                # A same-result edit does not reset the post-promotion receipt clock.
                transition = None
                for _rev, stamp, row, payload in reversed(relevant):
                    if payload.get("decision") != result:
                        break
                    before = payload.get("before")
                    if not isinstance(before, dict) or "decision" not in before:
                        break
                    if before["decision"] != result:
                        transition = (row, stamp)
                        break
                if transition is None:
                    return DecisionEvidence(key, None, reason="TRACKING_TRANSITION_UNVERIFIED")
                row, stamp = transition
                return DecisionEvidence(key, FINAL[result], "tracking-event:" + str(row.id), stamp)
            # A legacy single decision is authoritative, but revisions without
            # their event history cannot prove the most recent state transition.
            if version == 1 and when is not None:
                return DecisionEvidence(key, FINAL[result], "tracking-row:" + str(manual.id), when)
            return DecisionEvidence(key, None, reason="TRACKING_REVISION_HISTORY_MISSING")
        if approved_review is not None:
            stamp = _aware(getattr(approved_review, "reviewed_at", None))
            if (
                getattr(approved_review, "status", None) == "approved"
                and getattr(approved_review, "proposed_result", None) == result
                and stamp is not None
            ):
                return DecisionEvidence(
                    key, FINAL[result], "tracking-review:" + str(approved_review.id), stamp
                )
        # A projected final outcome without an authoritative revision or approval
        # is not a sufficient event for automatic clearance/launch.
        return DecisionEvidence(key, None, reason="TRACKING_FINAL_AUTHORITY_UNVERIFIED")
    if current_result is not None or manual_result not in (None, "", "等待开售", "未判定"):
        return DecisionEvidence(key, None, reason="TRACKING_STATE_UNRECOGNIZED")
    if assessment is None:
        return DecisionEvidence(key, None, reason="NO_CONFIRMED_DECISION")
    if not isinstance(assessment, dict) or assessment.get("decision") not in ASSESS:
        return DecisionEvidence(key, None, reason="ASSESSMENT_UNVERIFIED")
    when = _aware(assessment.get("confirmed_at"))
    if when is None or not assessment.get("actor_id"):
        return DecisionEvidence(key, None, reason="ASSESSMENT_UNVERIFIED")
    event = ASSESS[assessment["decision"]]
    return DecisionEvidence(key, event, "assessment:" + when.isoformat() + ":" + event, when)


def receipt_start(
    decision: DecisionEvidence, receipts: Iterable[ReceiptEvidence], *, cutoff: date
) -> date | None:
    """First actual positive WFS receipt strictly after the confirmed pass."""
    if decision.event != "promotion_pass" or decision.effective_at is None:
        return None
    start = _aware(decision.effective_at)
    if start is None:
        return None
    dates = []
    for row in receipts:
        if row.key != decision.key:
            raise ValueError("RECEIPT_SCOPE_MISMATCH")
        stamp = _aware(row.received_at)
        qty = row.received_qty
        if (
            row.actual_wfs_receipt is True
            and row.source_ref.strip()
            and stamp is not None
            and isinstance(qty, Decimal)
            and qty.is_finite()
            and qty > 0
            and stamp > start
            and stamp.astimezone(LA).date() <= cutoff
        ):
            dates.append(stamp.astimezone(LA).date())
    return min(dates, default=None)


def plan_decision(
    decision: DecisionEvidence,
    *,
    current_stage: str | None,
    archived: bool,
    confirmed_stock: Decimal | None = None,
    active_clearance: bool = False,
    already_applied: bool = False,
    correction_conflict: bool = False,
) -> WorkflowIntent:
    """Plan from a current confirmed event; do not reset mature listings.

    confirmed_stock must come from actual inventory, never V3 estimates.
    A prior applied-event ledger and clearance/archival reconciliation are
    required for a live writer; callers must not guess their state.
    """
    event = decision.event
    if event is None or decision.event_id is None or decision.effective_at is None:
        return WorkflowIntent(
            None, "pending", "new_product", reason=decision.reason or "DECISION_UNVERIFIED"
        )
    if already_applied:
        return WorkflowIntent(current_stage, "none", event, reason="EVENT_ALREADY_APPLIED")
    if event in {"testing_pass", "promotion_pass"}:
        if (
            archived
            or current_stage == "已归档"
            or active_clearance
            or current_stage == "清货期"
            or correction_conflict
        ):
            return workflow_intent(event=event, correction_conflict=True)
        if current_stage in OPERATING:
            # A historical pass may have already been consumed by V2 or another
            # workflow. Never reinitialize a mature or ongoing launch by replay.
            return WorkflowIntent(current_stage, "none", event, reason="OPERATING_STAGE_PRESERVED")
        if event == "testing_pass" and current_stage == "打品期":
            return WorkflowIntent(current_stage, "none", event, reason="PROMOTION_ALREADY_ENTERED")
    elif archived or current_stage == "已归档":
        return WorkflowIntent("已归档", "none", event, reason="ARCHIVE_ALREADY_PRESENT")
    return workflow_intent(
        event=event,
        confirmed_stock=confirmed_stock,
        existing_active_clearance=active_clearance,
        correction_conflict=correction_conflict,
    )


class ListingNewProductEvidenceService:
    """Scoped ORM read adapter. No commits, locks, task dispatch or route."""

    def __init__(self, session: Session):
        self.session = session

    def read(self, *, key: Key, account_refs: frozenset[str]) -> DecisionEvidence:
        from sqlalchemy import select

        from app.modules.new_products.models import (
            ActionEvent,
            NewProductPerformanceCurrent,
            NewProductRegistry,
            NewProductTrackingCurrent,
            NewProductTrackingReviewApplication,
            TrackingDecision,
        )

        if key[0] not in account_refs:
            raise ValueError("WORKFLOW_SCOPE_DENIED")
        s = self.session
        a, store, item = key
        with s.no_autoflush:
            reg = s.scalar(
                select(NewProductRegistry).where(
                    NewProductRegistry.source_account_ref == a,
                    NewProductRegistry.store_id == store,
                    NewProductRegistry.item_id == item,
                )
            )
            perf = s.get(NewProductPerformanceCurrent, reg.id) if reg is not None else None
            tracking = s.get(NewProductTrackingCurrent, reg.id) if reg is not None else None
            coverage = getattr(perf, "data_coverage_json", None)
            assessment = (
                coverage.get("operator_assessment_v1") if isinstance(coverage, dict) else None
            )
            manual = s.scalar(
                select(TrackingDecision).where(
                    TrackingDecision.source_account_ref == a,
                    TrackingDecision.store_id == store,
                    TrackingDecision.item_id == item,
                )
            )
            events = list(
                s.scalars(
                    select(ActionEvent).where(
                        ActionEvent.source_account_ref == a,
                        ActionEvent.store_id == store,
                        ActionEvent.item_id == item,
                        ActionEvent.event_type == "tracking_decision",
                    )
                ).all()
            )
            review_id = getattr(tracking, "final_review_application_id", None)
            review = (
                s.get(NewProductTrackingReviewApplication, review_id)
                if review_id is not None
                else None
            )
            if review is not None and (reg is None or review.registry_id != reg.id):
                raise ValueError("TRACKING_REVIEW_SCOPE_MISMATCH")
            return resolve_decision(
                key=key,
                assessment=assessment,
                current_result=getattr(tracking, "final_result", None),
                current_result_at=getattr(tracking, "final_result_at", None),
                manual=manual,
                events=events,
                approved_review=review,
            )

    def evaluate_startup(
        self,
        *,
        key: Key,
        account_refs: frozenset[str],
        listing_id,
        cutoff: date,
        rule_version: int,
        receipts: Iterable[ReceiptEvidence] = (),
    ):
        """Read existing first WFS sellable date via the shared V3 shadow.

        The legacy receipts argument is not used by this interim rule.
        Listing identity remains verified; no external receipt source is needed.
        """
        from sqlalchemy import select

        from app.modules.data_pages.models import ListingManagementCurrentMart
        from app.modules.listing_rule_config.evaluation_engine import ListingEvaluationEngine

        with self.session.no_autoflush:
            listing = self.session.scalar(
                select(ListingManagementCurrentMart).where(
                    ListingManagementCurrentMart.id == listing_id,
                    ListingManagementCurrentMart.source_account_ref.in_(account_refs),
                )
            )
            if listing is None or _identity(listing) != key:
                raise ValueError("WORKFLOW_LISTING_SCOPE_MISMATCH")
            return ListingEvaluationEngine(self.session).evaluate(
                listing_id=listing_id,
                account_refs=account_refs,
                cutoff=cutoff,
                rule_version=rule_version,
            )
