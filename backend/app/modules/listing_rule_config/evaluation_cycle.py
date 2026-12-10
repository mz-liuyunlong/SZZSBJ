"""Listing evaluation cycle and workflow review; caller owns the transaction."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.modules.listing_rule_config.clearance_workflow import (
    ExitPlan,
    ListingClearanceWorkflow,
    build_exit_plan,
    infringement_tag,
)
from app.modules.listing_rule_config.evaluation_engine import (
    EvaluationResult,
    ListingEvaluationEngine,
    WindowTotalsCache,
)
from app.modules.listing_rule_config.evaluation_publication import (
    ListingEvaluationPublicationService,
    assert_evaluation_write_target,
    build_plan,
    is_local_test_bind,
)
from app.modules.listing_rule_config.new_product_workflow import (
    LA,
    DecisionEvidence,
    ListingNewProductEvidenceService,
    plan_decision,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class WorkflowReview:
    decision: DecisionEvidence
    exit: ExitPlan
    pass_stage: str | None = None
    pass_reason: str | None = None
    manual_locked: bool = False

    @property
    def blocks_calculation(self) -> bool:
        return (
            self.exit.action != "none"
            or self.pass_stage is not None
            or self.pass_reason
            in {"RESULT_REVERSAL_REQUIRES_RECONCILIATION", "MANUAL_STAGE_PROTECTED"}
        )


def make_review(
    *,
    decision: DecisionEvidence,
    listing: Any,
    archived: bool,
    actual_stock: int | None,
    existing: dict | None,
    manual_locked: bool,
    methods: tuple[str, ...] = (),
) -> WorkflowReview:
    key = (listing.source_account_ref, listing.store_id, listing.item_id)
    exit_plan = build_exit_plan(
        key=key,
        decision=decision,
        provider_tags=listing.product_tags_json,
        tags_confirmed=listing.product_tags_match_status == "matched",
        actual_stock=actual_stock,
        archived=archived,
        existing=existing,
        methods=methods,
    )
    if exit_plan.action != "none" or infringement_tag(listing.product_tags_json):
        return WorkflowReview(decision, exit_plan, manual_locked=manual_locked)
    if decision.event is None and decision.reason not in {"", "NO_CONFIRMED_DECISION"}:
        return WorkflowReview(
            decision, ExitPlan("pending", decision.reason), manual_locked=manual_locked
        )
    if decision.event not in {"testing_pass", "promotion_pass"}:
        return WorkflowReview(decision, exit_plan, manual_locked=manual_locked)
    intent = plan_decision(
        decision,
        current_stage=listing.lifecycle_status,
        archived=archived,
        active_clearance=bool(existing and existing.get("status") in {"pending", "running"}),
    )
    if intent.action == "enter_stage" and manual_locked:
        return WorkflowReview(
            decision, exit_plan, pass_reason="MANUAL_STAGE_PROTECTED", manual_locked=True
        )
    return WorkflowReview(
        decision,
        exit_plan,
        pass_stage=intent.stage if intent.action == "enter_stage" else None,
        pass_reason=intent.reason or intent.action,
        manual_locked=manual_locked,
    )


def review_payload(
    result: EvaluationResult, workflow: WorkflowReview, *, scheduled_at: datetime
) -> dict:
    plan = build_plan(result)
    candidate = result.stage_candidate
    grade = result.grade_candidate
    blockers = list(dict.fromkeys([*result.notes, *result.financial_issues]))
    if not candidate.ready or candidate.owner_policy_pending:
        blockers.append(candidate.reason)
    if grade.action == "pending":
        blockers.append(grade.reason)
    if workflow.exit.action == "pending":
        blockers.append(workflow.exit.reason)
    if workflow.pass_reason in {
        "MANUAL_STAGE_PROTECTED",
        "RESULT_REVERSAL_REQUIRES_RECONCILIATION",
    }:
        blockers.append(workflow.pass_reason)
    if workflow.pass_stage == "启动期" and (
        result.first_positive_date is None or result.first_positive_date > result.cutoff
    ):
        blockers.append("FIRST_WFS_SELLABLE_DATE_MISSING")
    # Workflow evidence is current, while sales/grade is pinned to the daily
    # calculation cycle. Do not display a workflow stage as an already rated stage.
    blocked_by_workflow = workflow.blocks_calculation
    return {
        "listing_id": result.listing_id,
        "rule_version": result.rule_version,
        "cutoff_la": result.cutoff,
        "scheduled_at": scheduled_at,
        "current_stage": result.current_stage,
        "current_grade": result.current_grade,
        "candidate_stage": candidate.stage,
        "candidate_grade": grade.grade,
        "grade_on_stage": result.grade_on_stage,
        "proposed_stage": None if blocked_by_workflow else plan.stage,
        "proposed_grade": None if blocked_by_workflow else plan.grade,
        "grade_action": "workflow_pending" if blocked_by_workflow else plan.grade_action,
        "stage_reason": candidate.reason,
        "grade_reason": grade.reason,
        "weighted_daily_qty": candidate.turnover.weighted_daily,
        "short_valid": grade.short_valid,
        "medium_valid": grade.medium_valid,
        "short_profit": grade.short_profit,
        "medium_profit": grade.medium_profit,
        "weighted_margin": grade.weighted_margin,
        "startup_valid_days": result.startup_valid_days,
        "repair_valid_days": result.repair_valid_days,
        "consecutive_low_stock_days": candidate.low_streak,
        "inferred_stock_days": len(result.inferred_item_sales_dates),
        "workflow_event": workflow.decision.event,
        "workflow_stage": workflow.pass_stage,
        "workflow_action": workflow.exit.action,
        "workflow_reason": workflow.exit.reason
        if workflow.exit.action != "none"
        else workflow.pass_reason,
        "blockers": list(dict.fromkeys(blockers)),
        "publication_allowed": False,
    }


def _load_listing(session: Session, listing_id: UUID, account_refs: frozenset[str], *, lock=False):
    from sqlalchemy import select

    from app.core.api import ApiError, ErrorCode
    from app.modules.data_pages.models import ListingManagementCurrentMart

    query = select(ListingManagementCurrentMart).where(
        ListingManagementCurrentMart.id == listing_id,
        ListingManagementCurrentMart.source_account_ref.in_(account_refs),
    )
    listing = session.scalar(query.with_for_update() if lock else query)
    if listing is None:
        raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
    return listing


def read_workflow(
    session: Session, listing, account_refs: frozenset[str], *, methods=()
) -> WorkflowReview:
    from sqlalchemy import select, text

    from app.modules.clearance.repository import current_available
    from app.modules.data_pages.models import ListingArchiveState
    from app.modules.listing_rule_config.automation import _manual_override_exists

    key = (listing.source_account_ref, listing.store_id, listing.item_id)
    decision = ListingNewProductEvidenceService(session).read(key=key, account_refs=account_refs)
    archived = listing.lifecycle_status == "已归档" or bool(
        session.scalar(
            select(ListingArchiveState.is_archived).where(
                ListingArchiveState.listing_id == listing.id
            )
        )
    )
    stock = current_available(session, listing)
    active = list(
        session.execute(
            text("""SELECT * FROM biz_clearance_applications
        WHERE source_account_ref=:a AND store_id=:s AND item_id=:i
        AND status IN ('pending','running')"""),
            dict(zip(("a", "s", "i"), key, strict=False)),
        ).mappings()
    )
    if len(active) > 1:
        raise ValueError("MULTIPLE_ACTIVE_CLEARANCES")
    existing = dict(active[0]) if active else None
    locked = _manual_override_exists(session, listing)
    review = make_review(
        decision=decision,
        listing=listing,
        archived=archived,
        actual_stock=stock,
        existing=existing,
        manual_locked=locked,
        methods=methods,
    )
    if existing is None and review.exit.marker:
        previous = list(
            session.execute(
                text("""SELECT * FROM biz_clearance_applications
            WHERE source_account_ref=:a AND store_id=:s AND item_id=:i AND note=:marker"""),
                {**dict(zip(("a", "s", "i"), key, strict=False)), "marker": review.exit.marker},
            ).mappings()
        )
        if len(previous) > 1:
            raise ValueError("DUPLICATE_FORCED_EVENT_APPLICATION")
        if previous:
            review = make_review(
                decision=decision,
                listing=listing,
                archived=archived,
                actual_stock=stock,
                existing=dict(previous[0]),
                manual_locked=locked,
                methods=methods,
            )
    return review


def inspect_listing(
    session: Session, *, listing_id: UUID, account_refs: frozenset[str], cycle
) -> dict:
    """Read current workflow plus daily candidate; never persist or dispatch."""
    with session.no_autoflush:
        listing = _load_listing(session, listing_id, account_refs)
        options = cycle.config.v3
        methods = tuple(options.forced_clearance_methods) if options is not None else ()
        workflow = read_workflow(session, listing, account_refs, methods=methods)
        result = ListingEvaluationEngine(session).evaluate(
            listing_id=listing_id,
            account_refs=account_refs,
            cutoff=cycle.cutoff_date_la,
            rule_version=cycle.rule_version,
        )
        return review_payload(result, workflow, scheduled_at=cycle.scheduled_at)


def use_fixture_task(bind, *, local_environment: bool) -> bool:
    """Existing task handler may select V3 only in a named local fixture."""
    return local_environment and is_local_test_bind(bind)


def fixture_scope(rows) -> tuple[tuple[UUID, ...], frozenset[str]]:
    """Enumerate the exact global fixture scope; no production or manual selection."""
    rows = list(rows)
    if not rows:
        raise RuntimeError("LISTING_V3_FIXTURE_EMPTY")
    ids = [row[0] for row in rows]
    accounts = [row[1] for row in rows]
    if (
        any(not isinstance(i, UUID) for i in ids)
        or len(set(ids)) != len(ids)
        or any(not isinstance(a, str) or not a.strip() for a in accounts)
    ):
        raise RuntimeError("LISTING_V3_FIXTURE_SCOPE_INVALID")
    return tuple(sorted(ids)), frozenset(accounts)


def plan_has_blocker(plan) -> bool:
    """A no-op exclusion is not a failed grade; pending rated evidence is."""
    return plan.grade_action != "publish" and plan.reason != "NON_RATED_STAGE"


TASK_COUNT_KEYS = (
    "examined",
    "stage_changes",
    "grade_published",
    "grade_cleared",
    "workflow_exit_changes",
    "blocked",
    "failed",
)


def task_center_counts(outcome: dict) -> dict[str, int]:
    """A completed transaction can have pending business evidence, not an execution error."""
    counts = {key: outcome[key] for key in TASK_COUNT_KEYS}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        raise RuntimeError("LISTING_V3_RESULT_COUNTER_INVALID")
    if any(value > counts["examined"] for key, value in counts.items() if key != "examined"):
        raise RuntimeError("LISTING_V3_RESULT_COUNTER_INVALID")
    if counts["grade_published"] + counts["grade_cleared"] > counts["examined"]:
        raise RuntimeError("LISTING_V3_RESULT_COUNTER_INVALID")
    if counts["failed"] + counts["blocked"] > counts["examined"]:
        raise RuntimeError("LISTING_V3_RESULT_COUNTER_INVALID")
    return counts


def item_failure(session: Session, exc: Exception, *, listing_id: UUID, phase: str) -> dict:
    """Only isolate a healthy savepoint rollback, never an infrastructure failure."""
    from sqlalchemy.exc import DBAPIError, SQLAlchemyError

    if not session.is_active or not session.in_transaction():
        raise exc
    if isinstance(exc, DBAPIError):
        state = getattr(exc.orig, "sqlstate", None)
        if (
            exc.connection_invalidated
            or not isinstance(state, str)
            or state[:2] not in {"22", "23"}
        ):
            raise exc
        reason = "LISTING_ITEM_DATABASE_DATA_ERROR"
    elif isinstance(exc, SQLAlchemyError):
        raise exc
    elif str(exc) in {
        "LISTING_EVALUATION_WRITE_TARGET_BLOCKED",
        "LISTING_FORMAL_EVALUATION_TARGET_BLOCKED",
        "LISTING_TASK_LEASE_LOST",
        "LISTING_CALCULATION_ALREADY_RUNNING",
        "EXPLICIT_TRANSACTION_REQUIRED",
        "LISTING_EVALUATION_TRANSACTION_REQUIRED",
        "V3_RULE_VERSION_MISSING",
        "INVALID_RULE_VERSION",
        "RULE_VERSION_NOT_FOUND",
        "V3_RUN_SCOPE_CHANGED",
        "V3_DIAGNOSTIC_RUN_NOT_RUNNING",
        "V3_DIAGNOSTIC_RUN_NOT_COMPLETE",
        "V3_AD_TOTALS_CHANGED_DURING_PUBLICATION",
    }:
        raise exc
    else:
        reason = "LISTING_ITEM_EXECUTION_FAILED"
    # Never persist raw exceptions, SQL parameters, credentials or customer data.
    return {"listing_id": str(listing_id), "phase": phase, "error_code": reason}


def assert_cycle_slot_available(existing) -> None:
    """Retry only after rollback left no row; never overwrite a committed date."""
    if existing is None:
        return
    if existing.status in {"succeeded", "partial"}:
        raise RuntimeError("LISTING_V3_CYCLE_ALREADY_COMMITTED")
    raise RuntimeError("LISTING_V3_CYCLE_SLOT_OCCUPIED")


def execute_task_center_cycle(session: Session, *, cycle) -> dict:
    """Run the actual task-center fixture scope using the existing V3 transaction.

    The caller owns the task lease, connection, and commit. No production branch
    is exposed; unlike the manual comparison, this covers the full fixture.
    """
    assert_evaluation_write_target(session)
    if not session.in_transaction():
        raise RuntimeError("LISTING_EVALUATION_TRANSACTION_REQUIRED")
    from sqlalchemy import select

    from app.modules.data_pages.models import ListingManagementCurrentMart

    rows = session.execute(
        select(
            ListingManagementCurrentMart.id, ListingManagementCurrentMart.source_account_ref
        ).order_by(ListingManagementCurrentMart.id)
    ).all()
    ids, refs = fixture_scope(rows)
    return execute_evaluation_cycle(
        session, listing_ids=ids, account_refs=refs, cycle=cycle, _whole_fixture=True
    )


def execute_evaluation_cycle(
    session: Session,
    *,
    listing_ids: tuple[UUID, ...],
    account_refs: frozenset[str],
    cycle,
    methods: tuple[str, ...] = (),
    _whole_fixture: bool = False,
) -> dict:
    """Real adapters in one isolated test transaction. No commit, no dispatch.

    Pass-event writes use the local transactional adapter; receipt/disposal/reversal remain gated.
    This allows verified clearance and calculation cases to be tested without
    silently replacing the production task. The caller must roll back on error.
    """
    assert_evaluation_write_target(session)
    if not session.in_transaction():
        raise RuntimeError("EXPLICIT_TRANSACTION_REQUIRED")
    if (
        not listing_ids
        or (not _whole_fixture and len(listing_ids) > 50)
        or len(set(listing_ids)) != len(listing_ids)
    ):
        raise ValueError("V3_LOCAL_BATCH_INVALID")
    options = cycle.config.v3
    if not methods and options is not None:
        methods = tuple(options.forced_clearance_methods)
    from sqlalchemy import select, text

    from app.modules.listing_rule_config.models import ListingEvaluationRun
    from app.modules.listing_rule_config.task_center import LOCK_IDS

    for key in LOCK_IDS:
        if not session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}):
            raise RuntimeError("LISTING_CALCULATION_ALREADY_RUNNING")
    existing = session.scalar(
        select(ListingEvaluationRun)
        .where(ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn)
        .with_for_update()
    )
    assert_cycle_slot_available(existing)
    run = ListingEvaluationRun(
        id=uuid4(),
        schedule_date_cn=cycle.schedule_date_cn,
        cutoff_date_la=cycle.cutoff_date_la,
        rule_version=cycle.rule_version,
        status="running",
        total_listings=len(listing_ids),
        processed_listings=0,
        blocked_count=0,
        grade_candidate_count=0,
        lifecycle_candidate_count=0,
        started_at=datetime.now(UTC),
        attempt_count=1,
    )
    session.add(run)
    session.flush()
    diagnostic_totals = WindowTotalsCache()
    publisher = ListingEvaluationPublicationService(session, window_totals=diagnostic_totals)
    snapshots = []
    workflows = []
    workflow_stage_changes = 0
    workflow_exit_changes = 0
    failures = []

    def diagnose_listing(listing_id: UUID) -> None:
        nonlocal workflow_stage_changes, workflow_exit_changes
        listing = _load_listing(session, listing_id, account_refs, lock=True)
        review = read_workflow(session, listing, account_refs, methods=methods)
        if (
            review.exit.reason == "RESULT_REVERSAL_REQUIRES_RECONCILIATION"
            and review.decision.effective_at is not None
            and review.decision.effective_at.astimezone(LA).date() <= cycle.cutoff_date_la
        ):
            from app.modules.listing_rule_config.decision_reversal import (
                reconcile_promotion_reversal,
            )

            reversal = reconcile_promotion_reversal(
                session, listing=listing, review=review, account_refs=account_refs
            )
            if reversal == "running":
                workflows.append(
                    {
                        "listing_id": str(listing_id),
                        "action": "apply",
                        "reason": "SYSTEM_CLEARANCE_TERMINATED",
                        "stage": "启动期",
                    }
                )
                workflow_stage_changes += 1
                workflow_exit_changes += 1
                return
            if reversal == "pending":
                review = read_workflow(session, listing, account_refs, methods=methods)
        if review.exit.action != "none":
            # Current events are not replayed against a past calculation date.
            if (
                review.exit.source != "infringement"
                and review.decision.effective_at
                and review.decision.effective_at.astimezone(LA).date() > cycle.cutoff_date_la
            ):
                workflows.append(
                    {
                        "listing_id": str(listing_id),
                        "action": "pending",
                        "reason": "EVENT_AFTER_CUTOFF",
                    }
                )
                run.blocked_count += 1
                return
            if review.exit.action == "pending":
                outcome = review.exit
            else:
                key = (listing.source_account_ref, listing.store_id, listing.item_id)
                outcome = ListingClearanceWorkflow(session).apply(
                    key=key, account_refs=account_refs, methods=methods
                )
            workflows.append(
                {"listing_id": str(listing_id), "action": outcome.action, "reason": outcome.reason}
            )
            run.blocked_count += int(outcome.action == "pending")
            workflow_exit_changes += int(outcome.action in {"archive", "archived", "approved"})
            # Never combine a workflow exit with a competing operating-stage publication.
            return
        if review.pass_stage:
            from app.modules.listing_rule_config.pass_workflow import apply_pass

            outcome = apply_pass(
                session,
                listing_id=listing_id,
                account_refs=account_refs,
                cutoff=cycle.cutoff_date_la,
            )
            workflows.append(
                {
                    "listing_id": str(listing_id),
                    "action": outcome.action,
                    "reason": outcome.reason,
                    "stage": outcome.stage,
                }
            )
            run.blocked_count += int(outcome.action == "pending")
            workflow_stage_changes += int(outcome.action == "apply")
            # Do not calculate grades from a competing pre-transition stage.
            return
        if review.pass_reason in {
            "MANUAL_STAGE_PROTECTED",
            "RESULT_REVERSAL_REQUIRES_RECONCILIATION",
        }:
            workflows.append(
                {"listing_id": str(listing_id), "action": "pending", "reason": review.pass_reason}
            )
            run.blocked_count += 1
            return
        snapshots.append(
            (
                listing_id,
                publisher.create_diagnostic(
                    run_id=run.id, listing_id=listing_id, account_refs=account_refs
                ),
            )
        )

    for listing_id in sorted(listing_ids):
        run.processed_listings += 1
        workflow_count = len(workflows)
        snapshot_count = len(snapshots)
        prior_stage_changes = workflow_stage_changes
        prior_exit_changes = workflow_exit_changes
        try:
            # All writes for this Listing, including clearance and audit, are
            # atomic. The outer lease-fenced transaction is still authoritative.
            with session.begin_nested():
                diagnose_listing(listing_id)
        except Exception as exc:
            # ORM counters roll back with the savepoint; Python accumulators do not.
            del workflows[workflow_count:]
            del snapshots[snapshot_count:]
            workflow_stage_changes = prior_stage_changes
            workflow_exit_changes = prior_exit_changes
            failures.append(
                item_failure(session, exc, listing_id=listing_id, phase="diagnostic")
            )
    run.status = "succeeded"
    run.finished_at = datetime.now(UTC)
    session.flush()
    # Publication never reuses diagnostic totals. Re-read on the first
    # publication and verify the shared window again before caller commit.
    publication_totals = WindowTotalsCache()
    publisher = ListingEvaluationPublicationService(session, window_totals=publication_totals)
    plans = []
    for listing_id, snapshot_id in snapshots:
        try:
            with session.begin_nested():
                plan = publisher.publish_snapshot(
                    snapshot_id=snapshot_id, account_refs=account_refs
                )
            plans.append(plan)
        except Exception as exc:
            failure = item_failure(session, exc, listing_id=listing_id, phase="publication")
            failures.append(failure)
            # Retain the diagnostic but never expose it as an eligible publication.
            from app.modules.listing_rule_config.models import ListingEvaluationSnapshot

            snapshot = session.get(ListingEvaluationSnapshot, snapshot_id)
            if snapshot is None or snapshot.published:
                raise RuntimeError("LISTING_FAILED_SNAPSHOT_INVARIANT") from exc
            snapshot.publication_status = "v3_failed"
            snapshot.evidence_json = [*snapshot.evidence_json, failure["error_code"]]
            session.flush()
    from app.modules.listing_rule_config.grade_publication import _all_stores_day_ad_spend_totals

    publication_totals.assert_unchanged(
        lambda start, end: _all_stores_day_ad_spend_totals(session, start, end)
    )
    run.grade_candidate_count = sum(p.grade_action == "publish" for p in plans)
    run.lifecycle_candidate_count = workflow_stage_changes + sum(p.change_stage for p in plans)
    run.blocked_count += sum(plan_has_blocker(p) for p in plans)
    if failures:
        run.error_code = "LISTING_ITEM_EXECUTION_FAILED"
    if len(failures) == run.processed_listings:
        run.status = "failed"
    elif run.blocked_count or failures:
        run.status = "partial"
    run.finished_at = datetime.now(UTC)
    session.flush()
    return {
        "run_id": str(run.id),
        "examined": run.processed_listings,
        "stage_changes": run.lifecycle_candidate_count,
        "grade_published": run.grade_candidate_count,
        "grade_cleared": sum(p.grade_action == "clear" for p in plans),
        "blocked": run.blocked_count,
        "failed": len(failures),
        "failed_listings": failures,
        "workflow_exit_changes": workflow_exit_changes,
        "workflow_results": workflows,
        "production_ready": False,
    }
