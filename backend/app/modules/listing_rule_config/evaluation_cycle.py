"""Listing evaluation cycle and workflow review; caller owns the transaction."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.modules.listing_rule_config.clearance_workflow import (
    ExitPlan,
    ListingClearanceWorkflow,
    build_exit_plan,
    configured_forced_methods,
    infringement_tag,
    previous_forced_application,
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
        # A manual stage lock prevents automatic stage transitions, not rating.
        # Forced exit and unresolved reversals remain blocking business facts.
        return (
            self.exit.action != "none"
            or self.pass_stage is not None
            or self.pass_reason == "RESULT_REVERSAL_REQUIRES_RECONCILIATION"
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
    first_stock_mature: bool = False,
) -> WorkflowReview:
    key = (listing.source_account_ref, listing.store_id, listing.item_id)
    exit_plan = build_exit_plan(
        key=key,
        decision=decision,
        provider_tags=listing.product_tags_json,
        tags_confirmed=listing.product_tags_match_status == "matched",
        actual_stock=actual_stock,
        inbound_stock=getattr(listing, "inbound_quantity", None),
        archived=archived,
        existing=existing,
        methods=methods,
    )
    if archived:
        return WorkflowReview(
            decision, ExitPlan("none", "ALREADY_ARCHIVED"), manual_locked=manual_locked
        )
    if exit_plan.action != "none" or infringement_tag(listing.product_tags_json):
        return WorkflowReview(decision, exit_plan, manual_locked=manual_locked)
    if existing and existing.get("status") == "running" and listing.lifecycle_status != "清货期":
        return WorkflowReview(
            decision,
            ExitPlan("pending", "RUNNING_CLEARANCE_STAGE_MISMATCH"),
            manual_locked=manual_locked,
        )
    from app.modules.listing_rule_config.historical_recovery import historical_success_may_operate

    if existing is None and historical_success_may_operate(
        decision,
        current_stage=listing.lifecycle_status,
        first_stock_mature=first_stock_mature,
    ):
        return WorkflowReview(
            decision,
            exit_plan,
            pass_reason="HISTORICAL_TRACKING_EVIDENCE_INCOMPLETE",
            manual_locked=manual_locked,
        )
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


def workflow_event_after_cutoff(workflow: WorkflowReview, cutoff) -> bool:
    """Apply the daily LA cutoff to business transitions, not live event hooks.

    Infringement is an independent current safety event and retains its priority.
    Historical success and manually protected stages have no new transition.
    """
    if workflow.exit.source == "infringement" or workflow.exit.action == "restore_clearance_stage":
        return False
    if workflow.exit.action == "none" and workflow.pass_stage is None:
        return False
    stamp = workflow.decision.effective_at
    return bool(stamp and stamp.astimezone(LA).date() > cutoff)


def review_payload(
    result: EvaluationResult, workflow: WorkflowReview, *, scheduled_at: datetime
) -> dict:
    # The preview must not advertise an action the daily writer would defer.
    if workflow_event_after_cutoff(workflow, result.cutoff):
        from dataclasses import replace

        workflow = replace(
            workflow,
            exit=ExitPlan(
                "pending", "EVENT_AFTER_CUTOFF", workflow.exit.source, workflow.exit.marker
            ),
            pass_stage=None,
            pass_reason=None,
        )
    plan = build_plan(result)
    candidate = result.stage_candidate
    grade = result.grade_candidate
    blockers = list(
        dict.fromkeys(
            [
                *(
                    note
                    for note in result.notes
                    if not note.startswith(
                        (
                            "ACTIVE_NEW_PRODUCT_",
                            "LOW_STOCK_GAP_INFERRED:",
                            "HISTORICAL_STOCKOUT_RECOVERY_DATE:",
                            "ASSUMED_ZERO_",
                            "VERIFIED_ZERO_",
                            "DEFAULT_STARTUP_FALLBACK",
                            "SKU_OPERATING_STARTUP_INHERITED",
                            "STALE_PRECOMMERCIAL_STAGE_REEVALUATED",
                            "UPSTREAM_SALES_SYNC_WARNING:",
                            "UPSTREAM_FINANCE_SYNC_WARNING:",
                        )
                    )
                ),
                *result.financial_issues,
            ]
        )
    )
    if not candidate.ready or candidate.owner_policy_pending:
        blockers.append(candidate.reason)
    if grade.action == "pending":
        blockers.append(grade.reason)
    if plan.grade_action == "keep" and plan.reason != "NON_RATED_STAGE":
        blockers.append(plan.reason)
    if workflow.exit.action == "pending":
        blockers.append(workflow.exit.reason)
    if workflow.pass_reason == "RESULT_REVERSAL_REQUIRES_RECONCILIATION":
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
        "inferred_stock_days": len(
            {day.isoformat() for day in result.inferred_item_sales_dates}
            | {
                note.removeprefix("LOW_STOCK_GAP_INFERRED:")
                for note in result.notes
                if note.startswith("LOW_STOCK_GAP_INFERRED:")
            }
        ),
        "workflow_event": workflow.decision.event,
        "workflow_stage": workflow.pass_stage,
        "workflow_action": workflow.exit.action,
        "workflow_reason": workflow.exit.reason
        if workflow.exit.action != "none"
        else workflow.pass_reason,
        "blockers": list(dict.fromkeys(blockers)),
        "default_startup_fallback": "DEFAULT_STARTUP_FALLBACK" in result.notes
        and not blocked_by_workflow,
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
    if lock:
        listing = session.scalar(query.with_for_update())
    else:
        from app.modules.listing_rule_config.batch_read_evidence import read_listing_scalar

        listing = read_listing_scalar(
            session,
            listing_id=listing_id,
            account_refs=account_refs,
            loader=lambda: session.scalar(query),
        )
    if listing is None:
        raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
    return listing


def _startup_days_for_review(config):
    from app.modules.listing_rule_config.evaluation_engine import rules_from_version

    return rules_from_version(config).startup_days


def read_workflow(
    session: Session,
    listing,
    account_refs: frozenset[str],
    *,
    methods=(),
    cutoff=None,
    startup_days=None,
) -> WorkflowReview:
    from sqlalchemy import select, text

    from app.modules.clearance.repository import current_available
    from app.modules.data_pages.models import ListingArchiveState
    from app.modules.listing_rule_config.automation import _manual_override_exists

    key = (listing.source_account_ref, listing.store_id, listing.item_id)
    decision = ListingNewProductEvidenceService(session).read_for_listing(
        listing, account_refs=account_refs
    )
    from app.modules.listing_rule_config.batch_read_evidence import read_archive_scalar

    archive = read_archive_scalar(
        session,
        listing,
        lambda: session.scalar(
            select(ListingArchiveState).where(ListingArchiveState.listing_id == listing.id)
        ),
    )
    archived = (
        bool(archive.is_archived) if archive is not None else listing.lifecycle_status == "已归档"
    )
    from app.modules.listing_rule_config.batch_read_evidence import (
        read_active_clearances,
        read_current_stock,
    )

    stock = read_current_stock(session, listing, lambda: current_available(session, listing))
    active = read_active_clearances(
        session,
        listing,
        lambda: list(
            session.execute(
                text("""SELECT * FROM biz_clearance_applications
        WHERE source_account_ref=:a AND store_id=:s AND item_id=:i
        AND status IN ('pending','running')"""),
                dict(zip(("a", "s", "i"), key, strict=False)),
            ).mappings()
        ),
    )
    if len(active) > 1:
        raise ValueError("MULTIPLE_ACTIVE_CLEARANCES")
    existing = dict(active[0]) if active else None
    locked = _manual_override_exists(session, listing)
    first_stock_mature = False
    if (
        listing.lifecycle_status is None
        and decision.historical_success_projection
        and cutoff is not None
        and startup_days is not None
    ):
        from app.modules.listing_rule_config.automation import _first_wfs_date

        first, _ = _first_wfs_date(session, listing)
        first_stock_mature = (
            first is not None and first <= cutoff and (cutoff - first).days + 1 >= startup_days
        )
    review = make_review(
        decision=decision,
        listing=listing,
        archived=archived,
        actual_stock=stock,
        existing=existing,
        manual_locked=locked,
        methods=methods,
        first_stock_mature=first_stock_mature,
    )
    if review.exit.reason == "RUNNING_CLEARANCE_STAGE_MISMATCH" and cutoff is not None:
        from app.modules.clearance.lifecycle_v28 import verified_running_lifecycle

        if verified_running_lifecycle(session, listing=listing, cutoff=cutoff) is not None:
            return WorkflowReview(
                decision,
                ExitPlan("restore_clearance_stage", "RUNNING_CLEARANCE_APPROVAL_VERIFIED"),
                manual_locked=locked,
            )
    if existing is None and review.exit.marker:
        previous = previous_forced_application(
            session, key=key, decision=decision, plan=review.exit
        )
        if previous is not None:
            review = make_review(
                decision=decision,
                listing=listing,
                archived=archived,
                actual_stock=stock,
                existing=previous,
                manual_locked=locked,
                methods=methods,
                first_stock_mature=first_stock_mature,
            )
    return review


def inspect_listing(
    session: Session,
    *,
    listing_id: UUID,
    account_refs: frozenset[str],
    cycle,
    window_totals: WindowTotalsCache | None = None,
) -> dict:
    """Read current workflow plus daily candidate; never persist or dispatch."""
    with session.no_autoflush:
        listing = _load_listing(session, listing_id, account_refs)
        methods = configured_forced_methods(cycle.config.v3)
        workflow = read_workflow(
            session,
            listing,
            account_refs,
            methods=methods,
            cutoff=cycle.cutoff_date_la,
            startup_days=_startup_days_for_review(cycle.config),
        )
        result = ListingEvaluationEngine(session, window_totals=window_totals).evaluate(
            listing_id=listing_id,
            account_refs=account_refs,
            cutoff=cycle.cutoff_date_la,
            rule_version=cycle.rule_version,
        )
        payload = review_payload(result, workflow, scheduled_at=cycle.scheduled_at)
        # This is an internal calculation/reporting contract, not a page field.
        from app.modules.listing_rule_config.sku_lifecycle import canonical_sku

        sku = canonical_sku(getattr(listing, "local_sku", None))
        payload["local_sku"] = sku
        payload["historical_stockout_recovery_date"] = next(
            (
                note.split(":", 1)[1]
                for note in result.notes
                if note.startswith("HISTORICAL_STOCKOUT_RECOVERY_DATE:")
            ),
            None,
        )
        payload["inventory_gap_inferred_dates"] = [
            note.split(":", 1)[1]
            for note in result.notes
            if note.startswith("LOW_STOCK_GAP_INFERRED:")
        ]
        payload["sku_operating_startup_inherited"] = (
            "SKU_OPERATING_STARTUP_INHERITED" in result.notes and not workflow.blocks_calculation
        )
        payload["default_startup_fallback_reason"] = (
            ("NO_CONFIRMED_SKU_OR_LISTING_HISTORY" if sku else "SKU_IDENTITY_MISSING")
            if payload["default_startup_fallback"]
            else None
        )
        return payload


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
    from billiard.exceptions import SoftTimeLimitExceeded
    from sqlalchemy.exc import DBAPIError, SQLAlchemyError

    if isinstance(exc, (SoftTimeLimitExceeded, MemoryError, ConnectionError, TimeoutError)):
        raise exc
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


BATCH_SIZE = 50


def _lock_cycle_slot(session: Session, cycle):
    from sqlalchemy import select, text

    from app.modules.listing_rule_config.models import ListingEvaluationRun
    from app.modules.listing_rule_config.task_center import LOCK_IDS

    for key in LOCK_IDS:
        if not session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}):
            raise RuntimeError("LISTING_CALCULATION_ALREADY_RUNNING")
    return session.scalar(
        select(ListingEvaluationRun)
        .where(
            ListingEvaluationRun.cutoff_date_la == cycle.cutoff_date_la,
            ListingEvaluationRun.is_canonical.is_(True),
        )
        .with_for_update()
    )


def _assert_latest_cutoff(session: Session, cycle) -> None:
    """Do not replay a past day over a newer official result or workflow."""
    from sqlalchemy import select

    from app.modules.listing_rule_config.models import ListingEvaluationRun

    if (
        session.scalar(
            select(ListingEvaluationRun.id)
            .where(
                ListingEvaluationRun.is_canonical.is_(True),
                ListingEvaluationRun.cutoff_date_la > cycle.cutoff_date_la,
            )
            .limit(1)
        )
        is not None
    ):
        raise RuntimeError("LISTING_CALCULATION_SUPERSEDED")


def _new_run(session: Session, cycle, listing_ids):
    from app.modules.listing_rule_config.models import ListingEvaluationRun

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
    return run


def _apply_counts(run, counts, *, final: bool):
    run.processed_listings = counts["examined"]
    run.grade_candidate_count = counts["grade_published"]
    run.lifecycle_candidate_count = counts["stage_changes"]
    run.blocked_count = counts["blocked"]
    run.error_code = "LISTING_ITEM_EXECUTION_FAILED" if counts["failed"] else None
    if final:
        run.finished_at = datetime.now(UTC)
        if counts["failed"] == counts["examined"]:
            run.status = "failed"
        elif counts["blocked"] or counts["failed"]:
            run.status = "partial"
        else:
            run.status = "succeeded"
    else:
        run.status = "running"
        run.finished_at = None


def _shared_totals(session: Session, cycle) -> dict[str, str]:
    from app.modules.listing_rule_config.grade_publication import _all_stores_day_ad_spend_totals

    cutoff = cycle.cutoff_date_la
    start = cutoff - timedelta(days=cycle.config.medium_days - 1)
    return {
        day.isoformat(): str(amount)
        for day, amount in _all_stores_day_ad_spend_totals(session, start, cutoff).items()
    }


def _require_session_locks(session: Session) -> None:
    """Batch commits must retain the worker's physical session advisory locks."""
    from sqlalchemy import Connection, text

    from app.modules.listing_rule_config.task_center import LOCK_IDS

    if not isinstance(session.get_bind(), Connection):
        raise RuntimeError("LISTING_BATCH_CONNECTION_REQUIRED")
    if session.scalar(
        text("""
            SELECT count(DISTINCT objid) FROM pg_locks
            WHERE locktype='advisory' AND pid=pg_backend_pid() AND granted
              AND mode='ExclusiveLock' AND classid::bigint=0 AND objsubid=1
              AND objid::bigint IN (:first, :second)
        """),
        {"first": LOCK_IDS[0], "second": LOCK_IDS[1]},
    ) != len(LOCK_IDS):
        raise RuntimeError("LISTING_BATCH_SESSION_LOCK_LOST")


def _checkpoint_scope(checkpoint, run, cycle):
    """Validate committed progress before trusting it to skip any Listing."""
    if (
        checkpoint.get("version") != 1
        or run.rule_version != cycle.rule_version
        or run.cutoff_date_la != cycle.cutoff_date_la
        or checkpoint.get("scheduled_at") != cycle.scheduled_at.isoformat()
    ):
        raise RuntimeError("LISTING_BATCH_SCOPE_CHANGED")
    ids = tuple(UUID(value) for value in checkpoint["listing_ids"])
    refs = frozenset(checkpoint["account_refs"])
    counts = task_center_counts(checkpoint["counts"])
    cursor = checkpoint["cursor"]
    failures = checkpoint["failed_listings"]
    if (
        not ids
        or tuple(sorted(set(ids))) != ids
        or not refs
        or any(not isinstance(ref, str) or not ref.strip() for ref in refs)
        or run.total_listings != len(ids)
        or type(cursor) is not int
        or not 0 <= cursor <= len(ids)
        or cursor != counts["examined"]
        or cursor != run.processed_listings
        or len(failures) != counts["failed"]
        or len({failure["listing_id"] for failure in failures}) != len(failures)
        or not {failure["listing_id"] for failure in failures}.issubset(
            {str(value) for value in ids[:cursor]}
        )
        or run.grade_candidate_count != counts["grade_published"]
        or run.lifecycle_candidate_count != counts["stage_changes"]
        or run.blocked_count != counts["blocked"]
    ):
        raise RuntimeError("LISTING_BATCH_CHECKPOINT_INVALID")
    return ids, refs, cursor, counts, failures


def _replace_daily_result(
    session: Session,
    *,
    run,
    cycle,
    load_scope,
    on_batch=None,
    on_heartbeat=None,
    batch_size: int = BATCH_SIZE,
) -> dict:
    """Replace the same LA day's result atomically, retaining stable snapshot IDs.

    Do not commit individual batches during a recalculation. A failed item or
    lost lease must leave the entire previously committed daily result intact.
    """
    with session.begin_nested():
        ids, refs = load_scope()
        run.schedule_date_cn = cycle.schedule_date_cn
        run.rule_version = cycle.rule_version
        run.started_at = datetime.now(UTC)
        run.status = "running"
        run.finished_at = None
        run.total_listings = len(ids)
        run.attempt_count += 1
        counts = dict.fromkeys(TASK_COUNT_KEYS, 0)
        totals = _shared_totals(session, cycle)
        methods = configured_forced_methods(cycle.config.v3)
        failures = []
        for start in range(0, len(ids), batch_size):
            if on_heartbeat is not None:
                on_heartbeat()
            batch_ids = ids[start : start + batch_size]
            result = _execute_evaluation_batch(
                session,
                run=run,
                listing_ids=batch_ids,
                account_refs=refs,
                cycle=cycle,
                methods=methods,
                replace_daily=True,
            )
            delta = task_center_counts(result)
            if delta["examined"] != len(batch_ids):
                raise RuntimeError("LISTING_BATCH_COUNT_MISMATCH")
            if delta["failed"]:
                raise RuntimeError("LISTING_DAILY_RECALCULATION_FAILED")
            counts = {key: counts[key] + delta[key] for key in TASK_COUNT_KEYS}
            if _shared_totals(session, cycle) != totals:
                raise RuntimeError("LISTING_BATCH_SHARED_TOTALS_CHANGED")
            if on_batch is not None:
                on_batch(result, counts)
        run.batch_checkpoint = {
            "version": 1,
            "scheduled_at": cycle.scheduled_at.isoformat(),
            "listing_ids": [str(value) for value in ids],
            "account_refs": sorted(refs),
            "cursor": len(ids),
            "counts": counts,
            "failed_listings": failures,
            "shared_totals": totals,
        }
        _apply_counts(run, counts, final=True)
        session.flush()
        return {
            "run_id": str(run.id),
            **counts,
            "failed_listings": failures,
            "workflow_results": [],
            "production_ready": False,
        }


def execute_batched_cycle(
    session: Session,
    *,
    cycle,
    load_scope,
    on_batch=None,
    batch_size: int = BATCH_SIZE,
    recompute: bool = False,
    on_heartbeat=None,
) -> dict:
    """Durable, lease-fenced batches. Only a committed checkpoint can skip work.

    The task-center caller holds both session locks and installs its before_commit
    lease fence. A failed transaction leaves the last committed cursor intact.
    The caller commits the final run status together with its terminal task event.
    """
    assert_evaluation_write_target(session)
    if not session.in_transaction() or not 1 <= batch_size <= BATCH_SIZE:
        raise RuntimeError("LISTING_BATCH_EXECUTION_INVALID")
    _require_session_locks(session)
    run = _lock_cycle_slot(session, cycle)
    if recompute:
        _assert_latest_cutoff(session, cycle)
        if run is not None and (
            run.status != "running"
            or run.batch_checkpoint is None
            or run.rule_version != cycle.rule_version
            or run.batch_checkpoint.get("scheduled_at") != cycle.scheduled_at.isoformat()
        ):
            return _replace_daily_result(
                session,
                run=run,
                cycle=cycle,
                load_scope=load_scope,
                on_batch=on_batch,
                on_heartbeat=on_heartbeat,
                batch_size=batch_size,
            )
    if run is None:
        ids, refs = load_scope()
        run = _new_run(session, cycle, ids)
        run.batch_checkpoint = {
            "version": 1,
            "scheduled_at": cycle.scheduled_at.isoformat(),
            "listing_ids": [str(value) for value in ids],
            "account_refs": sorted(refs),
            "cursor": 0,
            "counts": dict.fromkeys(TASK_COUNT_KEYS, 0),
            "failed_listings": [],
            "shared_totals": _shared_totals(session, cycle),
        }
    else:
        if run.status != "running" or run.batch_checkpoint is None:
            assert_cycle_slot_available(run)
        run.attempt_count += 1
    checkpoint = dict(run.batch_checkpoint)
    ids, refs, cursor, counts, failures = _checkpoint_scope(checkpoint, run, cycle)
    run_id = run.id
    # Commit the frozen scope/attempt and renew the task lease before doing work.
    session.commit()
    methods = configured_forced_methods(cycle.config.v3)
    while cursor < len(ids):
        _require_session_locks(session)
        run = _lock_cycle_slot(session, cycle)
        if (
            run is None
            or run.id != run_id
            or run.status != "running"
            or run.batch_checkpoint != checkpoint
        ):
            raise RuntimeError("LISTING_BATCH_CHECKPOINT_CHANGED")
        if _shared_totals(session, cycle) != checkpoint["shared_totals"]:
            raise RuntimeError("LISTING_BATCH_SHARED_TOTALS_CHANGED")
        batch_ids = ids[cursor : cursor + batch_size]
        result = _execute_evaluation_batch(
            session,
            run=run,
            listing_ids=batch_ids,
            account_refs=refs,
            cycle=cycle,
            methods=methods,
        )
        if _shared_totals(session, cycle) != checkpoint["shared_totals"]:
            raise RuntimeError("LISTING_BATCH_SHARED_TOTALS_CHANGED")
        delta = task_center_counts(result)
        if delta["examined"] != len(batch_ids):
            raise RuntimeError("LISTING_BATCH_COUNT_MISMATCH")
        counts = {key: counts[key] + delta[key] for key in TASK_COUNT_KEYS}
        failures = [*failures, *result["failed_listings"]]
        cursor += len(batch_ids)
        checkpoint = {
            **checkpoint,
            "cursor": cursor,
            "counts": counts,
            "failed_listings": failures,
        }
        run.batch_checkpoint = checkpoint
        _apply_counts(run, counts, final=False)
        if on_batch is not None:
            on_batch(result, counts)
        # Business writes, failure audit, and cursor advance commit atomically.
        session.commit()

    _require_session_locks(session)
    run = _lock_cycle_slot(session, cycle)
    if (
        run is None
        or run.id != run_id
        or run.status != "running"
        or run.batch_checkpoint != checkpoint
    ):
        raise RuntimeError("LISTING_BATCH_CHECKPOINT_CHANGED")
    _apply_counts(run, counts, final=True)
    session.flush()
    return {
        "run_id": str(run_id),
        **counts,
        "failed_listings": failures,
        "workflow_results": [],
        "production_ready": False,
    }


def execute_task_center_cycle(
    session: Session, *, cycle, on_batch=None, recompute: bool = False, on_heartbeat=None
) -> dict:
    """Freeze the global Listing scope once; resume only its uncommitted suffix."""
    from sqlalchemy import select

    from app.modules.data_pages.models import ListingManagementCurrentMart

    def load_scope():
        rows = session.execute(
            select(
                ListingManagementCurrentMart.id, ListingManagementCurrentMart.source_account_ref
            ).order_by(ListingManagementCurrentMart.id)
        ).all()
        return fixture_scope(rows)

    return execute_batched_cycle(
        session,
        cycle=cycle,
        load_scope=load_scope,
        on_batch=on_batch,
        recompute=recompute,
        on_heartbeat=on_heartbeat,
    )


def execute_evaluation_cycle(
    session: Session,
    *,
    listing_ids: tuple[UUID, ...],
    account_refs: frozenset[str],
    cycle,
    methods: tuple[str, ...] = (),
    _whole_fixture: bool = False,
    recompute: bool = False,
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
    if not methods:
        methods = configured_forced_methods(cycle.config.v3)
    existing = _lock_cycle_slot(session, cycle)
    if recompute and existing is not None:
        _assert_latest_cutoff(session, cycle)
        return _replace_daily_result(
            session,
            run=existing,
            cycle=cycle,
            load_scope=lambda: (tuple(sorted(listing_ids)), account_refs),
        )
    assert_cycle_slot_available(existing)
    run = _new_run(session, cycle, listing_ids)
    result = _execute_evaluation_batch(
        session,
        run=run,
        listing_ids=listing_ids,
        account_refs=account_refs,
        cycle=cycle,
        methods=methods,
    )
    _apply_counts(run, task_center_counts(result), final=True)
    session.flush()
    return result


def validate_batch_snapshot_coverage(listing_ids, snapshot_ids, failures) -> None:
    """Every examined identity has a snapshot or an explicit failed-audit record.

    A removed/inaccessible identity cannot have a fabricated snapshot. Other
    omissions must stop the current batch before its checkpoint is committed.
    """
    expected = set(listing_ids)
    actual = set(snapshot_ids)
    missing = {str(value) for value in expected - actual}
    explicitly_failed_audits = {
        failure["listing_id"] for failure in failures if failure.get("snapshot_error_code")
    }
    if len(actual) != len(snapshot_ids) or not actual <= expected:
        raise RuntimeError("LISTING_BATCH_SNAPSHOT_SCOPE_INVALID")
    if missing != explicitly_failed_audits:
        raise RuntimeError("LISTING_BATCH_SNAPSHOT_COVERAGE_INVALID")


def _verify_batch_snapshot_coverage(session, *, run_id, listing_ids, failures) -> None:
    from sqlalchemy import select

    from app.modules.listing_rule_config.models import ListingEvaluationSnapshot

    session.flush()
    ids = list(
        session.scalars(
            select(ListingEvaluationSnapshot.listing_id).where(
                ListingEvaluationSnapshot.run_id == run_id,
                ListingEvaluationSnapshot.listing_id.in_(listing_ids),
            )
        ).all()
    )
    validate_batch_snapshot_coverage(listing_ids, ids, failures)


def _execute_evaluation_batch(
    session: Session,
    *,
    run,
    listing_ids,
    account_refs,
    cycle,
    methods,
    replace_daily: bool = False,
) -> dict:
    """One bounded business transaction; no commit inside item savepoints."""
    diagnostic_totals = WindowTotalsCache()
    publisher = ListingEvaluationPublicationService(
        session, window_totals=diagnostic_totals, replace_daily=replace_daily
    )
    snapshots = []
    workflows = []
    workflow_stage_changes = 0
    workflow_exit_changes = 0
    blocked = 0
    failures = []

    def diagnose_listing(listing_id: UUID) -> None:
        nonlocal workflow_stage_changes, workflow_exit_changes, blocked
        from sqlalchemy import select

        from app.modules.data_pages.models import ListingArchiveState
        from app.modules.listing_rule_config.models import ListingEvaluationSnapshot

        listing = _load_listing(session, listing_id, account_refs, lock=True)
        previous_stage, previous_grade = listing.lifecycle_status, listing.product_grade

        def audit(action, reason):
            publisher.record_workflow_snapshot(
                run=run,
                listing=listing,
                previous_stage=previous_stage,
                previous_grade=previous_grade,
                action=action,
                reason=reason,
            )

        def diagnose():
            snapshot_id = publisher.create_diagnostic(
                run_id=run.id, listing_id=listing_id, account_refs=account_refs
            )
            snapshots.append((listing_id, snapshot_id))
            return session.get(ListingEvaluationSnapshot, snapshot_id)

        # Authoritative archive state precedes old new-product decisions.
        archived = bool(
            session.scalar(
                select(ListingArchiveState.is_archived).where(
                    ListingArchiveState.listing_id == listing_id
                )
            )
        )
        if archived:
            diagnose()
            return
        review = read_workflow(
            session,
            listing,
            account_refs,
            methods=methods,
            cutoff=cycle.cutoff_date_la,
            startup_days=_startup_days_for_review(cycle.config),
        )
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
                audit("apply", "SYSTEM_CLEARANCE_TERMINATED")
                return
            if reversal == "pending":
                review = read_workflow(
                    session,
                    listing,
                    account_refs,
                    methods=methods,
                    cutoff=cycle.cutoff_date_la,
                    startup_days=_startup_days_for_review(cycle.config),
                )
        if review.exit.action != "none":
            # Current events are not replayed against a past calculation date.
            if workflow_event_after_cutoff(review, cycle.cutoff_date_la):
                workflows.append(
                    {
                        "listing_id": str(listing_id),
                        "action": "pending",
                        "reason": "EVENT_AFTER_CUTOFF",
                    }
                )
                blocked += 1
                audit("pending", "EVENT_AFTER_CUTOFF")
                return
            if review.exit.action == "pending":
                outcome = review.exit
            elif review.exit.action == "restore_clearance_stage":
                from app.modules.clearance.lifecycle_v28 import restore_verified_running_lifecycle

                restored = restore_verified_running_lifecycle(
                    session, listing=listing, cutoff=cycle.cutoff_date_la
                )
                outcome = ExitPlan(
                    "apply" if restored else "pending",
                    "RUNNING_CLEARANCE_APPROVAL_VERIFIED"
                    if restored
                    else "RUNNING_CLEARANCE_STAGE_MISMATCH",
                )
                workflow_stage_changes += int(restored)
            else:
                key = (listing.source_account_ref, listing.store_id, listing.item_id)
                outcome = ListingClearanceWorkflow(session).apply(
                    key=key, account_refs=account_refs, methods=methods
                )
            workflows.append(
                {"listing_id": str(listing_id), "action": outcome.action, "reason": outcome.reason}
            )
            blocked += int(outcome.action == "pending")
            workflow_exit_changes += int(outcome.action in {"archive", "archived", "approved"})
            # Never combine a workflow exit with a competing operating-stage publication.
            audit(outcome.action, outcome.reason)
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
            blocked += int(outcome.action == "pending")
            workflow_stage_changes += int(outcome.action == "apply")
            if outcome.action == "pending":
                audit("pending", outcome.reason)
                return
            # Evaluate the actual post-transition stage in the same cycle.
            snap = diagnose()
            snap.evidence_json = [
                *(snap.evidence_json or []),
                "V3_WORKFLOW_ACTION:" + outcome.action,
                "V3_WORKFLOW_REASON:" + outcome.reason,
                "V3_WORKFLOW_PREVIOUS_STAGE:" + str(previous_stage),
                "V3_WORKFLOW_PREVIOUS_GRADE:" + str(previous_grade),
            ]
            return
        if review.pass_reason == "RESULT_REVERSAL_REQUIRES_RECONCILIATION":
            workflows.append(
                {"listing_id": str(listing_id), "action": "pending", "reason": review.pass_reason}
            )
            blocked += 1
            audit("pending", review.pass_reason)
            return
        snap = diagnose()
        if review.pass_reason in {
            "HISTORICAL_TRACKING_EVIDENCE_INCOMPLETE",
            "MANUAL_STAGE_PROTECTED",
        }:
            snap.evidence_json = [*(snap.evidence_json or []), review.pass_reason]

    for listing_id in sorted(listing_ids):
        workflow_count = len(workflows)
        snapshot_count = len(snapshots)
        prior_stage_changes = workflow_stage_changes
        prior_exit_changes = workflow_exit_changes
        prior_blocked = blocked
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
            blocked = prior_blocked
            failure = item_failure(session, exc, listing_id=listing_id, phase="diagnostic")
            failures.append(failure)
            try:
                with session.begin_nested():
                    failed_listing = _load_listing(session, listing_id, account_refs, lock=True)
                    publisher.record_workflow_snapshot(
                        run=run,
                        listing=failed_listing,
                        previous_stage=failed_listing.lifecycle_status,
                        previous_grade=failed_listing.product_grade,
                        action="failed",
                        reason=failure["error_code"],
                    )
            except Exception as audit_exc:
                # A removed/inaccessible identity cannot have a fabricated snapshot.
                # Preserve the error in the durable checkpoint; infrastructure failures still abort.
                audit_failure = item_failure(
                    session, audit_exc, listing_id=listing_id, phase="failure_audit"
                )
                failure["snapshot_error_code"] = audit_failure["error_code"]
    # Publication adapter requires a completed diagnostic. This is transient
    # inside the current transaction; the caller restores running before commit.
    run.status = "succeeded"
    session.flush()
    # Publication never reuses diagnostic totals. Re-read on the first
    # publication and verify the shared window again before caller commit.
    publication_totals = WindowTotalsCache()
    publisher = ListingEvaluationPublicationService(
        session, window_totals=publication_totals, replace_daily=replace_daily
    )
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
            # The savepoint has rolled back. Re-read the database state instead
            # of trusting an ORM object reloaded inside the failed savepoint.
            publisher.mark_failed_snapshot(
                snapshot_id=snapshot_id,
                run_id=run.id,
                listing_id=listing_id,
                account_refs=account_refs,
                error_code=failure["error_code"],
            )
    from app.modules.listing_rule_config.grade_publication import _all_stores_day_ad_spend_totals

    publication_totals.assert_unchanged(
        lambda start, end: _all_stores_day_ad_spend_totals(session, start, end)
    )
    run.status = "running"
    _verify_batch_snapshot_coverage(
        session, run_id=run.id, listing_ids=listing_ids, failures=failures
    )
    return {
        "run_id": str(run.id),
        "examined": len(listing_ids),
        "stage_changes": workflow_stage_changes + sum(p.change_stage for p in plans),
        "grade_published": sum(p.grade_action == "publish" for p in plans),
        "grade_cleared": sum(p.grade_action == "clear" for p in plans),
        "blocked": blocked + sum(plan_has_blocker(p) for p in plans),
        "failed": len(failures),
        "failed_listings": failures,
        "workflow_exit_changes": workflow_exit_changes,
        "workflow_results": workflows,
        "production_ready": False,
    }
