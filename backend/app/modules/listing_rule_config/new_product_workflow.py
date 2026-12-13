"""V3 internal workflow evidence adapter, not a live workflow writer.

Read the existing confirmed assessment and tracking decisions. Repeated
confirmation is not a new launch. The interim startup rule uses the existing
first WFS sellable date; receipt helpers are retained for future use only.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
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
    active_stage: str | None = None
    active_status: str | None = None
    sku: str | None = None
    sku_operating_since: date | None = None
    sku_event_ids: tuple[str, ...] = ()
    historical_success_projection: bool = False
    legacy_imported_success: bool = False


ACTIVE_TESTING = frozenset(
    {
        "待到货",
        "测评中",
        "待市场评分",
        "待等级确认",
        "待测评确认",
        "测评通过",
        "待申请采购",
        "采购审批中",
        "采购已驳回",
        "采购已批准",
    }
)


def approved_testing_purchase(purchase: Any) -> bool:
    """An assessment pass is not a purchase approval; require both facts."""
    return bool(
        purchase is not None and purchase.status == "approved" and (purchase.approved_qty or 0) > 0
    )


def gate_testing_pass(decision: DecisionEvidence, *, purchase_approved: bool) -> DecisionEvidence:
    """Do not expose an unapproved assessment as a SKU transition event."""
    if decision.event == "testing_pass" and not purchase_approved:
        return replace(
            decision,
            event=None,
            event_id=None,
            effective_at=None,
            reason="NO_CONFIRMED_DECISION",
        )
    return decision


# Same non-terminal values normalized to 未判定 by tracking_read._projection.
NONTERMINAL_TRACKING = frozenset({None, "", "等待开售", "未判定", "继续观察", "需要优化", "不做"})


def classify_active_workflow(
    decision: DecisionEvidence,
    *,
    status: str | None,
    registered_testing: bool,
    tracking_enrolled: bool,
    tracking_archived: bool,
) -> str | None:
    """Actual persisted workflow states, not a provider tag or a sales heuristic."""
    if decision.reason not in {"", "NO_CONFIRMED_DECISION"}:
        return None
    if decision.event not in {None, "testing_pass"}:
        return None
    if tracking_enrolled and not tracking_archived:
        return "打品期"
    if (
        decision.event is None
        and not tracking_enrolled
        and registered_testing
        and status in ACTIVE_TESTING
    ):
        return "测品期"
    return None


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


def _legacy_initial_result(manual, relevant, result):
    """Accept a consistent historical terminal decision without parsing business notes.

    Historical imports used rule version zero and an initial event without a
    before image. Later same-result saves must prove the complete revision
    chain; they do not turn the historical result into a new transition.
    """
    if not relevant or result not in FINAL:
        return None
    rev, stamp, row, payload = relevant[0]
    if (
        rev != 1
        or type(payload.get("rule_version")) is not int
        or payload["rule_version"] != 0
        or "before" in payload
        or payload.get("decision") != result
        or not isinstance(payload.get("reason"), str)
        or not payload["reason"].strip()
    ):
        return None
    previous = relevant[0]
    for current in relevant[1:]:
        prev_rev, prev_stamp, _, prev_payload = previous
        cur_rev, cur_stamp, _, cur_payload = current
        before = cur_payload.get("before")
        if (
            cur_rev != prev_rev + 1
            or cur_stamp < prev_stamp
            or cur_payload.get("decision") != result
            or not isinstance(before, dict)
            or before.get("version") != prev_rev
            or before.get("decision") != result
            or before.get("reason") != prev_payload.get("reason")
            or before.get("rule_version") != prev_payload.get("rule_version")
        ):
            return None
        previous = current
    latest_rev, latest_stamp, _, latest_payload = previous
    decided_at = _aware(getattr(manual, "decided_at", None))
    if (
        latest_rev != getattr(manual, "version", None)
        or latest_payload.get("reason") != getattr(manual, "reason", None)
        or latest_payload.get("rule_version") != getattr(manual, "rule_version", None)
        or decided_at is None
        or latest_stamp < decided_at
    ):
        return None
    return row, stamp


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
                legacy_imported = False
                if transition is None:
                    transition = _legacy_initial_result(manual, relevant, result)
                    legacy_imported = transition is not None and result == "打品成功"
                if transition is None:
                    return DecisionEvidence(
                        key,
                        None,
                        reason="TRACKING_TRANSITION_UNVERIFIED",
                        historical_success_projection=FINAL[result] == "promotion_pass",
                    )
                row, stamp = transition
                return DecisionEvidence(
                    key,
                    FINAL[result],
                    "tracking-event:" + str(row.id),
                    stamp,
                    legacy_imported_success=legacy_imported,
                )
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
    if current_result is not None or manual_result not in NONTERMINAL_TRACKING:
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
        # Historical imports establish a past business result, not a new launch.
        # Let the target's own inventory history determine its daily stage. Never
        # create a receipt date, reset a clock, or override a protected stage.
        if (
            event == "promotion_pass"
            and decision.legacy_imported_success
            and (current_stage is None or current_stage in OPERATING)
        ):
            return WorkflowIntent(
                current_stage, "none", event, reason="HISTORICAL_SUCCESS_ALREADY_ESTABLISHED"
            )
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

        from app.modules.listing_rule_config.batch_read_evidence import (
            read_authority_item,
            read_authority_registry,
        )
        from app.modules.new_products.models import (
            ActionEvent,
            NewProductPerformanceCurrent,
            NewProductRegistry,
            NewProductTrackingCurrent,
            NewProductTrackingReviewApplication,
            PurchaseApplication,
            TrackingDecision,
        )

        if key[0] not in account_refs:
            raise ValueError("WORKFLOW_SCOPE_DENIED")
        s = self.session
        a, store, item = key
        with s.no_autoflush:
            reg = read_authority_item(
                s,
                key,
                NewProductRegistry,
                lambda: s.scalar(
                    select(NewProductRegistry).where(
                        NewProductRegistry.source_account_ref == a,
                        NewProductRegistry.store_id == store,
                        NewProductRegistry.item_id == item,
                    )
                ),
            )
            perf = read_authority_registry(
                s,
                key,
                NewProductPerformanceCurrent,
                NewProductRegistry,
                reg,
                lambda: s.get(NewProductPerformanceCurrent, reg.id) if reg is not None else None,
            )
            tracking = read_authority_registry(
                s,
                key,
                NewProductTrackingCurrent,
                NewProductRegistry,
                reg,
                lambda: s.get(NewProductTrackingCurrent, reg.id) if reg is not None else None,
            )
            coverage = getattr(perf, "data_coverage_json", None)
            assessment = (
                coverage.get("operator_assessment_v1") if isinstance(coverage, dict) else None
            )
            manual = read_authority_item(
                s,
                key,
                TrackingDecision,
                lambda: s.scalar(
                    select(TrackingDecision).where(
                        TrackingDecision.source_account_ref == a,
                        TrackingDecision.store_id == store,
                        TrackingDecision.item_id == item,
                    )
                ),
            )
            events = read_authority_item(
                s,
                key,
                ActionEvent,
                lambda: list(
                    s.scalars(
                        select(ActionEvent).where(
                            ActionEvent.source_account_ref == a,
                            ActionEvent.store_id == store,
                            ActionEvent.item_id == item,
                            ActionEvent.event_type == "tracking_decision",
                        )
                    ).all()
                ),
                filters=(ActionEvent.event_type == "tracking_decision",),
                many=True,
            )
            review_id = getattr(tracking, "final_review_application_id", None)
            review = (
                s.get(NewProductTrackingReviewApplication, review_id)
                if review_id is not None
                else None
            )
            if review is not None and (reg is None or review.registry_id != reg.id):
                raise ValueError("TRACKING_REVIEW_SCOPE_MISMATCH")
            decision = resolve_decision(
                key=key,
                assessment=assessment,
                current_result=getattr(tracking, "final_result", None),
                current_result_at=getattr(tracking, "final_result_at", None),
                manual=manual,
                events=events,
                approved_review=review,
            )
            # An old or conflicting terminal event is never reinterpreted as active.
            if (
                reg is None
                or decision.event not in {None, "testing_pass"}
                or decision.reason not in {"", "NO_CONFIRMED_DECISION"}
            ):
                return decision

            from app.modules.new_products.evaluation_policy import evaluation_status
            from app.modules.new_products.historical_tracking import snapshots
            from app.modules.new_products.performance_list_scope import flow_status
            from app.modules.new_products.tracking_archive import states as tracking_archive_states

            purchase = read_authority_item(
                s,
                key,
                PurchaseApplication,
                lambda: s.scalar(
                    select(PurchaseApplication)
                    .where(
                        PurchaseApplication.source_account_ref == a,
                        PurchaseApplication.store_id == store,
                        PurchaseApplication.item_id == item,
                    )
                    .order_by(PurchaseApplication.created_at.desc(), PurchaseApplication.id.desc())
                    .limit(1)
                ),
                order_by=(PurchaseApplication.created_at.desc(), PurchaseApplication.id.desc()),
                latest=True,
            )
            purchase_approved = approved_testing_purchase(purchase)
            waiting_purchase = decision.event == "testing_pass" and not purchase_approved
            decision = gate_testing_pass(decision, purchase_approved=purchase_approved)
            manual_tracking = getattr(manual, "decision", None) in {"继续观察", "需要优化", "不做"}
            historical = False
            if tracking is not None and not purchase_approved and not manual_tracking:
                historical = key in snapshots(s, frozenset({a}), keys=[key])
            tracking_enrolled = purchase_approved or manual_tracking or historical
            if waiting_purchase:
                # A fresh unapproved assessment cannot enter promotion through
                # a manual nonterminal row. Preserve independently verified
                # legacy tracking only when no current purchase application exists.
                tracking_enrolled = purchase is None and historical
            tracking_archived = (
                bool(tracking_archive_states(s, [key]).get(key, {}).get("archived", False))
                if tracking_enrolled
                else False
            )
            status = None
            if perf is not None:
                first_wfs = perf.first_wfs_available_date_la
                if first_wfs is None:
                    from sqlalchemy import text

                    first_wfs = s.scalar(
                        text("""
                        SELECT first_wfs_available_date_la
                        FROM listing_wfs_first_stock_la_locked
                        WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
                    """),
                        {"account": a, "store": store, "item": item},
                    )
                status = flow_status(
                    evaluation_status(
                        listing_date=perf.listing_date_la or reg.listing_date_la,
                        first_wfs=first_wfs,
                        coverage=coverage,
                        grade=perf.grade,
                        total=perf.score,
                    ),
                    purchase_status=getattr(purchase, "status", None),
                    first_wfs=first_wfs,
                )
            if waiting_purchase and not tracking_enrolled:
                # The confirmed assessment is evidence of the testing workflow,
                # even if the provider tag or display projection has changed.
                status = status if status in ACTIVE_TESTING else "待申请采购"
            active = classify_active_workflow(
                decision,
                status=status,
                registered_testing=waiting_purchase
                or bool(perf is not None and reg.is_currently_tagged),
                tracking_enrolled=tracking_enrolled,
                tracking_archived=tracking_archived,
            )
            return replace(
                decision,
                active_stage=active,
                active_status=(status if active == "测品期" else "打品跟踪" if active else None),
            )

    def read_for_listing(self, listing, *, account_refs: frozenset[str]) -> DecisionEvidence:
        from app.modules.listing_rule_config.sku_lifecycle import resolve_for_listing

        with self.session.no_autoflush:
            return resolve_for_listing(self, listing, account_refs=account_refs)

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
