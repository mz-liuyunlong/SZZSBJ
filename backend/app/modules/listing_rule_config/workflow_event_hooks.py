"""Consume confirmed new-product decisions in the caller transaction."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.modules.listing_rule_config.evaluation_publication import assert_evaluation_write_target

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def active_evaluation_options(session: Session, *, now: datetime):
    """Load effective options for the allowed target, including legacy versions."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session as OrmSession

    if not isinstance(session, OrmSession):
        return None
    try:
        assert_evaluation_write_target(session)
    except RuntimeError:
        return None
    from app.modules.listing_rule_config.models import ListingGradeRuleVersion
    from app.modules.listing_rule_config.schemas import (
        ListingEvaluationOptions,
        ListingGradeRuleConfig,
    )

    row = session.scalar(
        select(ListingGradeRuleVersion)
        .where(
            ListingGradeRuleVersion.effective_from <= now,
        )
        .order_by(ListingGradeRuleVersion.version.desc())
        .limit(1)
    )
    config = (
        ListingGradeRuleConfig.model_validate(row.config_json) if row else ListingGradeRuleConfig()
    )
    return config.v3 or ListingEvaluationOptions()


def apply_new_product_event(
    session: Session,
    *,
    key: tuple[str, str, str],
    account_refs: frozenset[str],
    now: datetime | None = None,
) -> dict | None:
    """Consume an already saved decision in its caller's transaction.

    Immediate business transitions use the current LA date, not the daily
    financial T-2 cutoff. Pending evidence is not a successful transition.
    Never commit, alter a production DB, or call Walmart from this hook.
    """
    now = now or datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("V3_EVENT_TIME_NOT_AWARE")
    options = active_evaluation_options(session, now=now)
    if options is None:
        return None
    if key[0] not in account_refs or not all(key):
        raise ValueError("WORKFLOW_SCOPE_DENIED")
    if not session.in_transaction():
        raise RuntimeError("EXPLICIT_TRANSACTION_REQUIRED")
    from sqlalchemy import text

    from app.modules.clearance.repository import find_listing
    from app.modules.listing_rule_config.clearance_workflow import (
        ListingClearanceWorkflow,
        configured_forced_methods,
    )
    from app.modules.listing_rule_config.evaluation_cycle import read_workflow
    from app.modules.listing_rule_config.new_product_workflow import LA
    from app.modules.listing_rule_config.pass_workflow import apply_pass
    from app.modules.listing_rule_config.task_center import LOCK_IDS

    # Use the same advisory lock order as the existing daily task. No waiting
    # on locks held by a competing task while holding new-product row locks.
    for lock_id in LOCK_IDS:
        if not session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_id}):
            raise RuntimeError("LISTING_CALCULATION_ALREADY_RUNNING")
    session.flush()  # flush the authoritative source decision in this transaction
    listing = find_listing(session, *key, lock=True)
    if listing is None:
        return {"action": "pending", "reason": "LISTING_NOT_FOUND"}
    if (listing.source_account_ref, listing.store_id, listing.item_id) != key:
        raise ValueError("WORKFLOW_LISTING_SCOPE_MISMATCH")
    methods = configured_forced_methods(options)
    review = read_workflow(session, listing, account_refs, methods=methods)
    if review.exit.reason == "RESULT_REVERSAL_REQUIRES_RECONCILIATION":
        from app.modules.listing_rule_config.decision_reversal import reconcile_promotion_reversal

        reversal = reconcile_promotion_reversal(
            session, listing=listing, review=review, account_refs=account_refs
        )
        if reversal == "running":
            return {"action": "apply", "reason": "SYSTEM_CLEARANCE_TERMINATED", "stage": "启动期"}
        if reversal == "pending":
            review = read_workflow(session, listing, account_refs, methods=methods)
    if review.exit.action == "pending":
        return asdict(review.exit)
    if review.exit.action != "none":
        return asdict(
            ListingClearanceWorkflow(session).apply(
                key=key, account_refs=account_refs, methods=methods
            )
        )
    if review.pass_reason in {"MANUAL_STAGE_PROTECTED", "RESULT_REVERSAL_REQUIRES_RECONCILIATION"}:
        return {"action": "pending", "reason": review.pass_reason}
    if review.pass_stage:
        return asdict(
            apply_pass(
                session,
                listing_id=listing.id,
                account_refs=account_refs,
                cutoff=now.astimezone(LA).date(),
            )
        )
    if review.decision.event is None and review.decision.reason != "NO_CONFIRMED_DECISION":
        return {"action": "pending", "reason": review.decision.reason or "DECISION_UNVERIFIED"}
    return {"action": "none", "reason": review.pass_reason or review.exit.reason}


def _new_startup_eligible(review, *, first_wfs, active_clearance, cutoff):
    from app.modules.listing_rule_config.evaluation_cycle import workflow_event_after_cutoff

    return (
        not review.manual_locked
        and not review.blocks_calculation
        and review.exit.reason != "ALREADY_ARCHIVED"
        and review.decision.active_stage is None
        and review.decision.event in {None, "promotion_pass"}
        and not workflow_event_after_cutoff(review, cutoff)
        and first_wfs is None
        and not active_clearance
    )


def initialize_new_listing_startups(
    session: Session, *, source_account_ref: str, created_since: datetime, now: datetime
) -> int:
    """Initialize only safe new links after MART commit, without rating or exit actions.

    The scheduled task remains the authority for full evaluation, failures and
    mature links. A paused, busy or unauthorized task is not bypassed here.
    """
    from uuid import uuid4

    from sqlalchemy import select, text

    from app.core.config import get_settings
    from app.modules.data_pages.models import ListingManagementCurrentMart as Listing
    from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncConfig
    from app.modules.listing_rule_config.automation import _first_wfs_date
    from app.modules.listing_rule_config.calculation_cycle import resolve_listing_cycle
    from app.modules.listing_rule_config.evaluation_cycle import (
        _startup_days_for_review,
        read_workflow,
    )
    from app.modules.listing_rule_config.evaluation_engine import (
        ListingEvaluationEngine,
        WindowTotalsCache,
    )
    from app.modules.listing_rule_config.evaluation_publication import build_plan
    from app.modules.listing_rule_config.task_center import (
        ACCOUNT,
        INTERFACE_KEY,
        LOCK_IDS,
        PROVIDER,
        flags_ready,
    )

    if not flags_ready(get_settings()):
        return 0
    try:
        assert_evaluation_write_target(session)
    except RuntimeError:
        return 0
    enabled = session.scalar(
        select(IntegrationSyncConfig.id)
        .join(IntegrationInterface)
        .where(
            IntegrationInterface.provider == PROVIDER,
            IntegrationInterface.interface_key == INTERFACE_KEY,
            IntegrationInterface.outbound_enabled.is_(True),
            IntegrationSyncConfig.source_account_ref == ACCOUNT,
            IntegrationSyncConfig.is_enabled.is_(True),
            IntegrationSyncConfig.schedule_enabled.is_(True),
        )
    )
    if enabled is None:
        return 0
    for lock_id in LOCK_IDS:
        if not session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_id}):
            return 0
    cycle = resolve_listing_cycle(session, now=now)
    refs = frozenset({source_account_ref})
    rows = session.scalars(
        select(Listing)
        .where(
            Listing.source_account_ref == source_account_ref,
            Listing.created_at >= created_since,
            Listing.lifecycle_status.is_(None),
            Listing.product_grade.is_(None),
        )
        .order_by(Listing.id)
        .limit(50)
        .with_for_update(skip_locked=True)
    ).all()
    engine = ListingEvaluationEngine(session, window_totals=WindowTotalsCache())
    initialized = 0
    for listing in rows:
        review = read_workflow(
            session,
            listing,
            refs,
            cutoff=cycle.cutoff_date_la,
            startup_days=_startup_days_for_review(cycle.config),
        )
        active_clearance = session.scalar(
            text("""
                SELECT EXISTS (
                    SELECT 1 FROM biz_clearance_applications
                    WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
                      AND status IN ('pending','running')
                )
            """),
            {
                "account": listing.source_account_ref,
                "store": listing.store_id,
                "item": listing.item_id,
            },
        )
        if not _new_startup_eligible(
            review,
            first_wfs=_first_wfs_date(session, listing)[0],
            active_clearance=active_clearance,
            cutoff=cycle.cutoff_date_la,
        ):
            continue
        result = engine.evaluate(
            listing_id=listing.id,
            account_refs=refs,
            cutoff=cycle.cutoff_date_la,
            rule_version=cycle.rule_version,
        )
        plan = build_plan(result)
        if result.archived or plan.stage != "启动期" or not plan.change_stage:
            continue
        session.execute(
            text("""
                INSERT INTO biz_listing_lifecycle_manual_history
                  (id,source_account_ref,store_id,item_id,listing_id,msku,
                   previous_stage,new_stage,reason,actor_ref,changed_at)
                VALUES (:id,:account,:store,:item,:listing,:msku,
                        NULL,'启动期',:reason,'system',:at)
            """),
            {
                "id": uuid4(),
                "account": listing.source_account_ref,
                "store": listing.store_id,
                "item": listing.item_id,
                "listing": listing.id,
                "msku": listing.msku,
                "reason": "V3:NEW_LISTING_STARTUP;" + result.stage_candidate.reason,
                "at": now,
            },
        )
        listing.lifecycle_status = "启动期"
        initialized += 1
    session.flush()
    return initialized
