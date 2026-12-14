"""Transactional Listing publication with explicit database authorization."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from app.modules.listing_rule_config.evaluation_engine import EvaluationResult
from app.modules.listing_rule_config.evaluation_rules import ALL_STAGES, RATED

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

PREFIX = "v3_"
CANDIDATE = "v3_candidate_only"
APPLIED = "v3_applied"
BLOCKED = "v3_blocked"
DIGEST_PREFIX = "V3_DIAGNOSTIC_SHA256:"


@dataclass(frozen=True)
class PublicationPlan:
    stage: str | None
    change_stage: bool
    grade: str | None
    grade_action: Literal["publish", "clear", "keep"]
    reason: str

    @property
    def writes(self) -> bool:
        return self.change_stage or self.grade_action != "keep"


def allowed_grades(stage: str | None) -> frozenset[str]:
    if stage == "滞销期":
        return frozenset({"D", "E"})
    if stage in RATED:
        return frozenset({"A", "B", "C", "D"})
    return frozenset()


def build_plan(result: EvaluationResult) -> PublicationPlan:
    """Combine stage and grade into one atomic change; never publish stale E.

    Stage readiness applies to its own evidence; unrelated stock gaps are
    not a global grade or lifecycle blocker. Archive state has priority.
    """
    current, old_grade = result.current_stage, result.current_grade
    decision, grade = result.stage_candidate, result.grade_candidate
    if result.archived:
        return PublicationPlan(
            "已归档",
            current != "已归档",
            None,
            "clear" if old_grade is not None else "keep",
            "NON_RATED_STAGE",
        )
    if (
        current is not None
        and current not in ALL_STAGES
        and not (
            decision.ready and decision.stage == "启动期" and not decision.owner_policy_pending
        )
    ):
        return PublicationPlan(current, False, old_grade, "keep", "UNKNOWN_CURRENT_STAGE")
    target = current
    if (
        decision.ready
        and not decision.owner_policy_pending
        and not decision.inferred_evidence
        and decision.stage in ALL_STAGES
    ):
        target = decision.stage
    change = target != current
    if target is None:
        return PublicationPlan(target, change, old_grade, "keep", "STAGE_UNVERIFIED")
    allowed = allowed_grades(target)
    if not allowed:
        return PublicationPlan(
            target, change, None, "clear" if old_grade is not None else "keep", "NON_RATED_STAGE"
        )
    # If the lifecycle candidate cannot be published, its grade is not a
    # substitute for a fresh grade computed against the actual stage.
    grade_matches = result.grade_on_stage == target
    if grade_matches and grade.action == "publish" and grade.grade in allowed:
        if target == "滞销期" and (
            decision.turnover.low is not True
            or decision.inferred_evidence
            or decision.owner_policy_pending
            or not decision.ready
        ):
            grade_matches = False
        else:
            return PublicationPlan(target, change, grade.grade, "publish", grade.reason)
    if old_grade is not None and old_grade not in allowed:
        return PublicationPlan(target, change, None, "clear", "INCOMPATIBLE_PREVIOUS_GRADE")
    if not grade_matches:
        reason = "GRADE_STAGE_MISMATCH"
    elif grade.action == "pending":
        reason = grade.reason
    else:
        reason = "GRADE_NOT_PUBLISHABLE_FOR_STAGE"
    return PublicationPlan(target, change, old_grade, "keep", reason)


def evidence_digest(result: EvaluationResult, *, identity: tuple[str, str, str, str | None]) -> str:
    """Bind the reviewed decision and its stock/sales/financial evidence."""
    value = {"identity": identity, "result": asdict(result)}
    raw = json.dumps(value, default=str, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _evaluation_bind_url(bind):
    """Get a SQLAlchemy URL from Engine, Connection, or an explicit URL."""
    if hasattr(bind, "get_backend_name"):
        return bind
    return getattr(bind, "url", None) or getattr(getattr(bind, "engine", None), "url", None)


def is_local_test_bind(bind) -> bool:
    """Only the dedicated named PostgreSQL fixture, never the production tunnel."""
    url = _evaluation_bind_url(bind)
    return bool(
        url is not None
        and url.get_backend_name() == "postgresql"
        and (url.database or "").startswith("listing_evaluation_test_")
        and url.host in {None, "localhost", "127.0.0.1", "::1"}
        and not url.query
    )


def is_formal_evaluation_bind(bind, settings) -> bool:
    """Match the actual bound database to the approved production configuration."""
    from app.core.config import AppEnvironment, get_database_url

    if settings.app_env is not AppEnvironment.PRODUCTION:
        return False
    if not all(
        (
            settings.listing_lifecycle_auto_enabled,
            settings.listing_lifecycle_production_approved,
            settings.listing_evaluation_scheduler_enabled,
            settings.listing_evaluation_publish_enabled,
            settings.listing_evaluation_preview_enabled,
        )
    ):
        return False
    url = _evaluation_bind_url(bind)
    return bool(
        url is not None
        and url.get_backend_name() == "postgresql"
        and url.database == "szzsbj_app"
        and url == get_database_url(settings)
    )


def select_evaluation_route(bind, settings) -> bool:
    """Production is the formal route; an invalid production binding fails closed."""
    from app.core.config import AppEnvironment

    if settings.app_env is AppEnvironment.PRODUCTION:
        if not is_formal_evaluation_bind(bind, settings):
            raise RuntimeError("LISTING_FORMAL_EVALUATION_TARGET_BLOCKED")
        return True
    return settings.app_env in {AppEnvironment.LOCAL, AppEnvironment.TEST} and is_local_test_bind(
        bind
    )


def assert_evaluation_write_target(session: Session) -> None:
    """Allow the isolated fixture or the exact approved production database only."""
    from app.core.config import get_settings

    bind = session.get_bind()
    if is_local_test_bind(bind):
        return
    if not is_formal_evaluation_bind(bind, get_settings()):
        raise RuntimeError("LISTING_EVALUATION_WRITE_TARGET_BLOCKED")


def _identity(listing: Any) -> tuple[str, str, str, str | None]:
    return listing.source_account_ref, listing.store_id, listing.item_id, listing.msku


def _check_run(run: Any, result: EvaluationResult) -> None:
    if (
        run is None
        or run.rule_version != result.rule_version
        or run.cutoff_date_la != result.cutoff
    ):
        raise ValueError("V3_RUN_SCOPE_CHANGED")


class ListingEvaluationPublicationService:
    """Local DB transaction adapter; caller owns begin/commit/rollback.

    The same V3 evaluator is called twice, diagnostic then publication. The
    latter locks the snapshot and Listing, rechecks the exact evidence, and
    rejects stale official publications and reuses the same daily snapshot.
    """

    def __init__(
        self, session: Session, *, window_totals=None, replace_daily: bool = False
    ) -> None:
        self.session = session
        self.window_totals = window_totals
        self.replace_daily = replace_daily

    def _daily_snapshot_id(self, run, listing):
        from sqlalchemy import select

        from app.modules.listing_rule_config.models import ListingEvaluationSnapshot

        existing = self.session.scalar(
            select(ListingEvaluationSnapshot)
            .where(
                ListingEvaluationSnapshot.run_id == run.id,
                ListingEvaluationSnapshot.listing_id == listing.id,
            )
            .with_for_update()
        )
        if existing is None:
            return uuid4()
        if not self.replace_daily:
            raise ValueError("V3_DIAGNOSTIC_EXISTS")
        if (
            existing.source_account_ref != listing.source_account_ref
            or existing.store_id != listing.store_id
            or existing.item_id != listing.item_id
            or existing.cutoff_date_la != run.cutoff_date_la
        ):
            raise ValueError("V3_DAILY_SNAPSHOT_SCOPE_CHANGED")
        return existing.id

    def _store_daily_snapshot(self, snapshot):
        # Stable primary key preserves follow-up references. Every replacement
        # stays in the enclosing all-or-nothing daily recalculation transaction.
        if self.replace_daily:
            self.session.merge(snapshot)
        else:
            self.session.add(snapshot)
        self.session.flush()

    def _read(
        self, listing: Any, run: Any, startup_start=None, *, account_refs=None
    ) -> EvaluationResult:
        from app.modules.listing_rule_config.evaluation_engine import ListingEvaluationEngine

        return ListingEvaluationEngine(self.session, window_totals=self.window_totals).evaluate(
            listing_id=listing.id,
            account_refs=account_refs
            if account_refs is not None
            else frozenset({listing.source_account_ref}),
            cutoff=run.cutoff_date_la,
            rule_version=run.rule_version,
            verified_startup_start=startup_start,
        )

    def create_diagnostic(
        self,
        *,
        run_id: UUID,
        listing_id: UUID,
        account_refs: frozenset[str],
        verified_startup_start=None,
    ) -> UUID:
        """Persist a V3-only snapshot into a running local test run."""
        assert_evaluation_write_target(self.session)
        from sqlalchemy import select

        from app.modules.data_pages.models import ListingManagementCurrentMart
        from app.modules.listing_rule_config.models import (
            ListingEvaluationRun,
            ListingEvaluationSnapshot,
        )

        s = self.session
        run = s.scalar(
            select(ListingEvaluationRun).where(ListingEvaluationRun.id == run_id).with_for_update()
        )
        if run is None or run.status != "running":
            raise ValueError("V3_DIAGNOSTIC_RUN_NOT_RUNNING")
        listing = s.scalar(
            select(ListingManagementCurrentMart)
            .where(
                ListingManagementCurrentMart.id == listing_id,
                ListingManagementCurrentMart.source_account_ref.in_(account_refs),
            )
            .with_for_update()
        )
        if listing is None:
            raise ValueError("V3_LISTING_NOT_FOUND")
        snap_id = self._daily_snapshot_id(run, listing)
        result = self._read(listing, run, verified_startup_start, account_refs=account_refs)
        _check_run(run, result)
        plan = build_plan(result)
        turnover = result.stage_candidate.turnover
        snap = ListingEvaluationSnapshot(
            id=snap_id,
            run_id=run_id,
            listing_id=listing.id,
            source_account_ref=listing.source_account_ref,
            store_id=listing.store_id,
            item_id=listing.item_id,
            msku=listing.msku,
            cutoff_date_la=result.cutoff,
            current_lifecycle=listing.lifecycle_status,
            current_grade=listing.product_grade,
            lifecycle_candidate=plan.stage,
            grade_candidate=plan.grade if plan.grade_action == "publish" else None,
            valid_short=result.grade_candidate.short_valid,
            valid_medium=result.grade_candidate.medium_valid,
            weighted_margin_percent=result.grade_candidate.weighted_margin,
            valid_stock_days_30=0,
            observed_stock_days_7=0,
            low_stock_days_7=0,
            prior_effective_stock=any((r.observed_stock or 0) > 0 for r in result.effective_days),
            currently_archived=result.archived,
            rule_version=result.rule_version,
            rule_source="database" if result.rule_version else "default",
            evidence_json=[
                DIGEST_PREFIX + evidence_digest(result, identity=_identity(listing)),
                "V3_GRADE_ACTION:" + plan.grade_action,
                "V3_GRADE_REASON:" + result.grade_candidate.reason,
                "V3_STAGE_REASON:" + result.stage_candidate.reason,
                "V3_PLAN_REASON:" + plan.reason,
                "V3_WEIGHTED_DAILY_QTY:" + str(turnover.weighted_daily),
                "V3_LOW_STOCK_STREAK:" + str(result.stage_candidate.low_streak),
                "V3_STOCKOUT_OBSERVED_DAYS:" + str(result.stockout_observed_days),
                "V3_STOCKOUT_CANDIDATE_DAYS:" + str(result.stockout_candidate_days),
                *result.notes,
                *result.financial_issues,
            ],
            publication_status=CANDIDATE,
            published=False,
            created_at=datetime.now(UTC),
        )
        # Fill stock diagnostics from effective evidence, using the actual
        # immutable rule version rather than hard-coded low stock thresholds.
        from datetime import timedelta

        from app.modules.listing_rule_config.models import ListingGradeRuleVersion
        from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

        row = s.get(ListingGradeRuleVersion, run.rule_version) if run.rule_version else None
        if run.rule_version and row is None:
            raise ValueError("V3_RULE_VERSION_MISSING")
        config = (
            ListingGradeRuleConfig.model_validate(row.config_json)
            if row
            else ListingGradeRuleConfig()
        )
        # Diagnose incomplete coverage without manufacturing zero days or a grade.
        # Store dates in the immutable snapshot, not the Daily Sales MART.
        if result.grade_candidate.action == "pending":
            start = result.cutoff - timedelta(days=config.medium_days - 1)
            dates = {r.day for r in result.financial_inputs}
            missing = [
                start + timedelta(days=i)
                for i in range(config.medium_days)
                if start + timedelta(days=i) not in dates
            ]
            invalid = sorted({r.day for r in result.financial_inputs if not r.verified})
            snap.evidence_json = [
                *snap.evidence_json,
                *("V3_FINANCIAL_DATE_MISSING:" + day.isoformat() for day in missing),
                *("V3_FINANCIAL_DATE_UNVERIFIED:" + day.isoformat() for day in invalid),
            ]
        low = config.inventory_repair.low_stock_max_units
        snap.valid_stock_days_30 = sum(
            r.effective_stock is not None and r.effective_stock > low
            for r in result.effective_days
            if result.cutoff - timedelta(days=29) <= r.day <= result.cutoff
        )
        last7 = [
            r
            for r in result.effective_days
            if result.cutoff - timedelta(days=6) <= r.day <= result.cutoff
        ]
        snap.observed_stock_days_7 = sum(
            r.observed_stock is not None and r.observed_stock >= 0 for r in last7
        )
        snap.low_stock_days_7 = sum(
            r.observed_stock is not None and 0 <= r.observed_stock <= low for r in last7
        )
        self._store_daily_snapshot(snap)
        return snap_id

    def record_workflow_snapshot(
        self, *, run, listing, previous_stage, previous_grade, action: str, reason: str
    ) -> UUID:
        """One audit row per workflow-only outcome; caller holds item savepoint."""
        from app.modules.listing_rule_config.models import ListingEvaluationSnapshot

        assert_evaluation_write_target(self.session)
        if run.status != "running":
            raise ValueError("V3_DIAGNOSTIC_RUN_NOT_RUNNING")
        snap = ListingEvaluationSnapshot(
            id=self._daily_snapshot_id(run, listing),
            run_id=run.id,
            listing_id=listing.id,
            source_account_ref=listing.source_account_ref,
            store_id=listing.store_id,
            item_id=listing.item_id,
            msku=listing.msku,
            cutoff_date_la=run.cutoff_date_la,
            rule_version=run.rule_version,
            rule_source="database" if run.rule_version else "default",
            current_lifecycle=previous_stage,
            current_grade=previous_grade,
            lifecycle_candidate=listing.lifecycle_status,
            grade_candidate=None,
            published=False,
            currently_archived=listing.lifecycle_status == "已归档",
            valid_short=0,
            valid_medium=0,
            weighted_margin_percent=None,
            valid_stock_days_30=0,
            observed_stock_days_7=0,
            low_stock_days_7=0,
            prior_effective_stock=False,
            created_at=datetime.now(UTC),
            publication_status=(
                "v3_failed" if action == "failed" else BLOCKED if action == "pending" else APPLIED
            ),
            evidence_json=[
                "V3_WORKFLOW_ACTION:" + action,
                "V3_WORKFLOW_REASON:" + reason,
                "V3_WORKFLOW_STAGE_AFTER:" + str(listing.lifecycle_status),
                "V3_CURRENT_GRADE:" + str(listing.product_grade),
                *(
                    ["V3_APPLIED_STAGE:" + str(listing.lifecycle_status)]
                    if action not in {"failed", "pending"}
                    else []
                ),
                "V3_GRADE_ACTION:workflow_not_rated",
            ],
        )
        self._store_daily_snapshot(snap)
        return snap.id

    def mark_failed_snapshot(
        self,
        *,
        snapshot_id: UUID,
        run_id: UUID,
        listing_id: UUID,
        account_refs: frozenset[str],
        error_code: str,
    ) -> None:
        """After item rollback, mark only the original unpublished diagnostic."""
        assert_evaluation_write_target(self.session)
        from sqlalchemy import select

        from app.modules.listing_rule_config.models import ListingEvaluationSnapshot

        s = self.session
        # A flushed ORM instance may have been garbage-collected and reloaded
        # inside the savepoint. Rollback does not reliably expire that new
        # identity-map entry. Refresh explicitly from the surviving transaction.
        # No pending business writes may be flushed while checking this state.
        with s.no_autoflush:
            snap = s.scalar(
                select(ListingEvaluationSnapshot)
                .where(
                    ListingEvaluationSnapshot.id == snapshot_id,
                    ListingEvaluationSnapshot.run_id == run_id,
                    ListingEvaluationSnapshot.listing_id == listing_id,
                    ListingEvaluationSnapshot.source_account_ref.in_(account_refs),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        if snap is None or snap.published or snap.publication_status != CANDIDATE:
            raise RuntimeError("LISTING_FAILED_SNAPSHOT_INVARIANT")
        snap.publication_status = "v3_failed"
        snap.evidence_json = list(dict.fromkeys([*(snap.evidence_json or []), error_code]))
        s.flush()

    def publish_snapshot(
        self, *, snapshot_id: UUID, account_refs: frozenset[str], verified_startup_start=None
    ) -> PublicationPlan:
        """Lock/re-read/recheck and update current fields plus immutable evidence."""
        assert_evaluation_write_target(self.session)
        from sqlalchemy import select, text

        from app.modules.data_pages.models import ListingManagementCurrentMart
        from app.modules.listing_rule_config.models import (
            ListingEvaluationRun,
            ListingEvaluationSnapshot,
        )

        s = self.session
        snap = s.scalar(
            select(ListingEvaluationSnapshot)
            .where(
                ListingEvaluationSnapshot.id == snapshot_id,
                ListingEvaluationSnapshot.source_account_ref.in_(account_refs),
            )
            .with_for_update()
        )
        if snap is None or snap.publication_status != CANDIDATE or snap.published:
            raise ValueError("V3_SNAPSHOT_NOT_PENDING")
        run = s.get(ListingEvaluationRun, snap.run_id)
        if (
            run is None
            or run.status != "succeeded"
            or run.rule_version != snap.rule_version
            or run.cutoff_date_la != snap.cutoff_date_la
        ):
            raise ValueError("V3_DIAGNOSTIC_RUN_NOT_COMPLETE")
        listing = s.scalar(
            select(ListingManagementCurrentMart)
            .where(
                ListingManagementCurrentMart.id == snap.listing_id,
                ListingManagementCurrentMart.source_account_ref == snap.source_account_ref,
                ListingManagementCurrentMart.store_id == snap.store_id,
                ListingManagementCurrentMart.item_id == snap.item_id,
            )
            .with_for_update()
        )
        if (
            listing is None
            or listing.msku != snap.msku
            or listing.lifecycle_status != snap.current_lifecycle
            or listing.product_grade != snap.current_grade
        ):
            raise ValueError("V3_LISTING_SCOPE_OR_STATE_CHANGED")
        if (
            s.scalar(
                select(ListingEvaluationSnapshot.id)
                .where(
                    ListingEvaluationSnapshot.listing_id == listing.id,
                    ListingEvaluationSnapshot.id != snapshot_id,
                    ListingEvaluationSnapshot.published.is_(True),
                    ListingEvaluationSnapshot.cutoff_date_la > snap.cutoff_date_la,
                )
                .limit(1)
            )
            is not None
        ):
            raise ValueError("V3_EQUAL_OR_NEWER_GRADE_EXISTS")
        result = self._read(listing, run, verified_startup_start, account_refs=account_refs)
        _check_run(run, result)
        marker = DIGEST_PREFIX + evidence_digest(result, identity=_identity(listing))
        if marker not in (snap.evidence_json or []):
            raise ValueError("V3_EVIDENCE_CHANGED_REDIAGNOSTIC_REQUIRED")
        plan = build_plan(result)
        if snap.lifecycle_candidate != plan.stage or snap.grade_candidate != (
            plan.grade if plan.grade_action == "publish" else None
        ):
            raise ValueError("V3_PLAN_CHANGED")
        # Strictly newer lifecycle evidence remains authoritative. The same
        # LA day is replaced, not appended, under the Listing row lock.
        if s.scalar(
            text("""
            SELECT EXISTS (SELECT 1 FROM biz_listing_lifecycle_auto_history
             WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
               AND cutoff_date_la>:cutoff)
        """),
            {
                "account": listing.source_account_ref,
                "store": listing.store_id,
                "item": listing.item_id,
                "cutoff": snap.cutoff_date_la,
            },
        ):
            raise ValueError("V3_EQUAL_OR_NEWER_LIFECYCLE_EXISTS")
        if plan.change_stage:
            from app.modules.listing_rule_config.lifecycle_history import repair_cause_labels

            reason = "V3:" + result.stage_candidate.reason
            if plan.stage == "修复期":
                from app.modules.listing_rule_config.historical_recovery import MARKER

                markers = [note for note in result.notes if note.startswith(MARKER)]
                if len(markers) > 1:
                    raise ValueError("MULTIPLE_HISTORICAL_RECOVERY_DATES")
                if markers:
                    reason += ";" + markers[0]
            labels = repair_cause_labels(result.stage_candidate.repair_causes)
            if labels:
                reason += ";" + ";".join(labels)
            s.execute(
                text("""
                INSERT INTO biz_listing_lifecycle_auto_history
                (id,source_account_ref,store_id,item_id,listing_id,msku,cutoff_date_la,
                 previous_stage,new_stage,reason,valid_stock_days_30,consecutive_low_stock_days,
                 first_positive_date_la,rule_version,created_at)
                VALUES (:id,:account,:store,:item,:listing,:msku,:cutoff,:previous,:new,:reason,
                        :valid30,:streak,:first_positive,:version,:created)
                ON CONFLICT ON CONSTRAINT uq_listing_lifecycle_auto_identity_cutoff
                DO UPDATE SET
                    new_stage=EXCLUDED.new_stage,
                    reason=EXCLUDED.reason,
                    valid_stock_days_30=EXCLUDED.valid_stock_days_30,
                    consecutive_low_stock_days=EXCLUDED.consecutive_low_stock_days,
                    first_positive_date_la=EXCLUDED.first_positive_date_la,
                    rule_version=EXCLUDED.rule_version,
                    created_at=EXCLUDED.created_at
            """),
                {
                    "id": uuid4(),
                    "account": listing.source_account_ref,
                    "store": listing.store_id,
                    "item": listing.item_id,
                    "listing": listing.id,
                    "msku": listing.msku,
                    "cutoff": snap.cutoff_date_la,
                    "previous": listing.lifecycle_status,
                    "new": plan.stage,
                    "reason": reason,
                    "valid30": snap.valid_stock_days_30,
                    "streak": result.stage_candidate.low_streak,
                    "first_positive": result.first_positive_date,
                    "version": snap.rule_version,
                    "created": datetime.now(UTC),
                },
            )
            listing.lifecycle_status = plan.stage
        if plan.grade_action in {"publish", "clear"}:
            listing.product_grade = plan.grade
        # A lifecycle-only change is audited by lifecycle history; mark only
        # a real grade publication/clear as published in the grade snapshot.
        snap.published = plan.grade_action in {"publish", "clear"}
        snap.publication_status = APPLIED if plan.writes else BLOCKED
        snap.evidence_json = [
            *(snap.evidence_json or []),
            "V3_APPLIED_GRADE_ACTION:" + plan.grade_action,
            "V3_APPLIED_STAGE:" + str(plan.stage),
            "V3_APPLIED_REASON:" + plan.reason,
            *(
                ["V3_RETAINED_GRADE:" + str(plan.grade)]
                if plan.grade_action == "keep" and plan.grade is not None
                else []
            ),
        ]
        s.flush()
        if plan.grade_action == "publish" and plan.grade in {"C", "D"}:
            from app.modules.listing_rule_config.batch import ensure_published_followup

            ensure_published_followup(s, snap, listing.owner_ref, run.schedule_date_cn)
            s.flush()
        return plan
