"""Read-only, provisional Listing evaluation from existing daily MARTs.

This module intentionally does not initialize lifecycle state, confirm upstream
advertising, publish grades, or persist any calculation.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.modules.data_pages.models import ListingArchiveState, ListingManagementCurrentMart
from app.modules.listing_rule_config.clearance_workflow import configured_forced_methods
from app.modules.listing_rule_config.models import (
    ListingEvaluationSnapshot,
    ListingGradeRuleVersion,
)
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

if TYPE_CHECKING:
    from app.modules.listing_rule_config.evaluation_engine import EvaluationResult

logger = logging.getLogger(__name__)
ZERO = Decimal("0")
LOS_ANGELES = ZoneInfo("America/Los_Angeles")


class SavedExplanation(BaseModel):
    source: str
    result: str
    reason: str
    cutoff_la: date | None = None
    recorded_at: datetime | None = None
    rule_version: int | None = None
    evidence: dict[str, str] = Field(default_factory=dict)


class FinancialWindowEvidence(BaseModel):
    days: int
    valid_days: int
    sales_amount: Decimal | None
    profit_amount: Decimal | None
    margin_percent: Decimal | None
    weight_percent: int
    currency_code: str = "USD"


class ListingEvaluationPreview(BaseModel):
    """Diagnostic candidate only; no result is a published lifecycle or grade."""

    listing_id: UUID
    cutoff_la: date
    current_lifecycle: str | None
    current_grade: str | None
    lifecycle_evidence_reason: str | None = None
    first_positive_date_la: date | None = None
    cutoff_wfs_available_quantity: Decimal | None = None
    consecutive_low_stock_days: int = 0
    valid_stock_days_30: int = 0
    grade_publication_status: str = "upstream_unconfirmed"
    lifecycle_candidate: str | None = None
    grade_candidate: str | None = None
    valid_short: int = 0
    valid_medium: int = 0
    weighted_margin_percent: Decimal | None = None
    observed_stock_days_7: int = 0
    low_stock_days_7: int = 0
    prior_effective_stock: bool = False
    currently_archived: bool = False
    rule_version: int = 0
    rule_source: str = "default"
    missing_evidence: list[str] = Field(default_factory=list)
    published: bool = False
    lifecycle_history: SavedExplanation | None = None
    grade_history: SavedExplanation | None = None
    lifecycle_history_error: bool = False
    grade_history_error: bool = False
    preview_error: str | None = None
    short_financial: FinancialWindowEvidence | None = None
    medium_financial: FinancialWindowEvidence | None = None
    weekly_valid_days: tuple[int, ...] | None = None
    weekly_average_sales: tuple[Decimal | None, ...] | None = None
    weighted_daily_qty: Decimal | None = None
    startup_calendar_days: int | None = None
    repair_calendar_days: int | None = None


class ListingEvaluationPreviewService:
    """Account-scoped, exact-identity, read-only diagnostic for one Listing."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def evaluate_v3_shadow(
        self,
        *,
        listing_id: UUID,
        account_refs: frozenset[str],
        cutoff: date,
        rule_version: int,
        verified_startup_start: date | None = None,
    ) -> EvaluationResult:
        """Explicit local comparison only; the V2 preview/publisher remains unchanged."""
        from app.modules.listing_rule_config.evaluation_engine import ListingEvaluationEngine

        return ListingEvaluationEngine(self.session).evaluate(
            listing_id=listing_id,
            account_refs=account_refs,
            cutoff=cutoff,
            rule_version=rule_version,
            verified_startup_start=verified_startup_start,
        )

    def _saved_lifecycle(self, listing: ListingManagementCurrentMart) -> SavedExplanation | None:
        identity = {
            "account": listing.source_account_ref,
            "store": listing.store_id,
            "item": listing.item_id,
        }
        archive = self.session.scalar(
            select(ListingArchiveState).where(
                ListingArchiveState.listing_id == listing.id,
                ListingArchiveState.source_account_ref == listing.source_account_ref,
                ListingArchiveState.store_id == listing.store_id,
                ListingArchiveState.item_id == listing.item_id,
                ListingArchiveState.is_archived.is_(True),
            )
        )
        if archive is not None:
            return SavedExplanation(
                source="archive",
                result="已归档",
                reason=archive.archive_reason or "已归档，原因未记录",
                recorded_at=archive.archived_at,
            )
        manual = (
            self.session.execute(
                text("""
                SELECT stage, reason, updated_at
                FROM biz_listing_lifecycle_manual_states
                WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
            """),
                identity,
            )
            .mappings()
            .first()
        )
        if manual is not None:
            return SavedExplanation(
                source="manual",
                result=manual["stage"],
                reason=manual["reason"],
                recorded_at=manual["updated_at"],
            )
        auto = (
            self.session.execute(
                text("""
                SELECT new_stage, previous_stage, reason, cutoff_date_la, created_at,
                       rule_version, valid_stock_days_30, consecutive_low_stock_days,
                       first_positive_date_la
                FROM biz_listing_lifecycle_auto_history
                WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
                  AND previous_stage IS DISTINCT FROM new_stage
                ORDER BY created_at DESC, id DESC LIMIT 1
            """),
                identity,
            )
            .mappings()
            .first()
        )
        if auto is None or auto["new_stage"] != listing.lifecycle_status:
            return None
        # Only the latest matching recorded automatic event is evidence. It is
        # not proof that every subsequent workflow event was recorded.
        return SavedExplanation(
            source="automatic",
            result=auto["new_stage"],
            reason=auto["reason"],
            recorded_at=auto["created_at"],
            cutoff_la=auto["cutoff_date_la"],
            rule_version=auto["rule_version"],
            evidence={
                "原生命周期": auto["previous_stage"] or "未判定",
                "原有效销量天数": str(auto["valid_stock_days_30"]),
                "原连续低库存天数": str(auto["consecutive_low_stock_days"]),
                "原首次有货日期": str(auto["first_positive_date_la"] or "缺失"),
            },
        )

    def _saved_grade(self, listing: ListingManagementCurrentMart) -> SavedExplanation | None:
        snap = self.session.scalar(
            select(ListingEvaluationSnapshot)
            .where(
                ListingEvaluationSnapshot.listing_id == listing.id,
                ListingEvaluationSnapshot.source_account_ref == listing.source_account_ref,
                ListingEvaluationSnapshot.store_id == listing.store_id,
                ListingEvaluationSnapshot.item_id == listing.item_id,
                ListingEvaluationSnapshot.msku.is_not_distinct_from(listing.msku),
                ListingEvaluationSnapshot.published.is_(True),
                ListingEvaluationSnapshot.publication_status.in_(("published", "v3_applied")),
            )
            .order_by(
                ListingEvaluationSnapshot.cutoff_date_la.desc(),
                ListingEvaluationSnapshot.created_at.desc(),
                ListingEvaluationSnapshot.id.desc(),
            )
            .limit(1)
        )
        if snap is None or snap.grade_candidate != listing.product_grade:
            return None
        # The snapshot preserves candidate metrics, not the independent formal
        # recalculation totals. Keep that distinction visible.
        return SavedExplanation(
            source="published_grade",
            result=snap.grade_candidate,
            reason="已找到正式发布批次。历史发布日与本轮只读候选分别展示。",
            cutoff_la=snap.cutoff_date_la,
            rule_version=snap.rule_version,
            evidence={
                "原试算短期有效天数": str(snap.valid_short),
                "原试算中期有效天数": str(snap.valid_medium),
                "原试算加权利润率": (
                    str(snap.weighted_margin_percent) + "%"
                    if snap.weighted_margin_percent is not None
                    else "缺失"
                ),
            },
        )

    def explain(
        self, *, listing_id: UUID, account_refs: frozenset[str], cutoff: date
    ) -> ListingEvaluationPreview:
        """Scoped current explanation; no publication or business writes."""
        listing = self.session.scalar(
            select(ListingManagementCurrentMart).where(
                ListingManagementCurrentMart.id == listing_id,
                ListingManagementCurrentMart.source_account_ref.in_(account_refs),
            )
        )
        if listing is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        history = {}
        for name, reader in (
            ("lifecycle_history", self._saved_lifecycle),
            ("grade_history", self._saved_grade),
        ):
            try:
                with self.session.begin_nested():
                    history[name] = reader(listing)
            except (ApiError, SQLAlchemyError) as exc:
                logger.warning("Listing saved explanation failed: %s", type(exc).__name__)
                history[name + "_error"] = True
        try:
            with self.session.begin_nested():
                result = self.evaluate_calendar(
                    listing_id=listing_id, account_refs=account_refs, cutoff=cutoff
                )
        except (ApiError, SQLAlchemyError) as exc:
            logger.warning("Listing current diagnostic failed: %s", type(exc).__name__)
            result = ListingEvaluationPreview(
                listing_id=listing_id,
                cutoff_la=cutoff,
                current_lifecycle=listing.lifecycle_status,
                current_grade=listing.product_grade,
                preview_error="LISTING_DIAGNOSTIC_READ_FAILED",
            )
        return result.model_copy(update=history)

    def evaluate_calendar(
        self, *, listing_id: UUID, account_refs: frozenset[str], cutoff: date
    ) -> ListingEvaluationPreview:
        """Current UI read only; use the formal calendar kernel and workflow guards."""
        from app.modules.listing_rule_config.calculation_cycle import resolve_listing_cycle
        from app.modules.listing_rule_config.evaluation_cycle import read_workflow
        from app.modules.listing_rule_config.evaluation_engine import (
            ListingEvaluationEngine,
            WindowTotalsCache,
            rules_from_version,
        )
        from app.modules.listing_rule_config.evaluation_publication import build_plan

        cycle = resolve_listing_cycle(self.session, now=datetime.now(UTC), manual=True)
        # The UI's latest business day must use exactly the same rule as task center.
        # Historical explicit requests retain the recorded run's version, not a
        # newly edited rule; if no such run exists they use the effective rule at
        # this cycle and remain explicitly diagnostic only.
        config = cycle.config
        version = cycle.rule_version
        if cutoff != cycle.cutoff_date_la:
            from app.modules.listing_rule_config.models import ListingEvaluationRun

            run = self.session.scalar(
                select(ListingEvaluationRun)
                .where(
                    ListingEvaluationRun.cutoff_date_la == cutoff,
                    ListingEvaluationRun.is_canonical.is_(True),
                )
                .order_by(ListingEvaluationRun.created_at.desc())
                .limit(1)
            )
            if run is not None:
                version = run.rule_version
                record = (
                    self.session.scalar(
                        select(ListingGradeRuleVersion).where(
                            ListingGradeRuleVersion.version == version
                        )
                    )
                    if version
                    else None
                )
                if version and record is None:
                    raise ValueError("V3_RULE_VERSION_MISSING")
                config = (
                    ListingGradeRuleConfig.model_validate(record.config_json)
                    if record
                    else ListingGradeRuleConfig()
                )
        listing = self.session.scalar(
            select(ListingManagementCurrentMart).where(
                ListingManagementCurrentMart.id == listing_id,
                ListingManagementCurrentMart.source_account_ref.in_(account_refs),
            )
        )
        if listing is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        if not hasattr(self, "_calendar_totals"):
            self._calendar_totals = WindowTotalsCache()
        result = ListingEvaluationEngine(
            self.session, window_totals=self._calendar_totals
        ).evaluate(
            listing_id=listing_id,
            account_refs=account_refs,
            cutoff=cutoff,
            rule_version=version,
        )
        rules = rules_from_version(config)
        plan = build_plan(result)
        decision = result.stage_candidate
        grade = result.grade_candidate
        missing = [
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
                )
            )
        ]
        missing.extend(result.financial_issues)
        workflow_blocked = False
        if not result.archived:
            workflow = read_workflow(
                self.session,
                listing,
                account_refs,
                methods=configured_forced_methods(config.v3),
                cutoff=cutoff,
                startup_days=rules.startup_days,
            )
            workflow_blocked = workflow.blocks_calculation
            if workflow_blocked:
                missing.append(
                    workflow.exit.reason
                    if workflow.exit.action != "none"
                    else workflow.pass_reason or "WORKFLOW_TRANSITION_PENDING"
                )
        if not decision.ready or decision.owner_policy_pending:
            missing.append(decision.reason)
        if grade.action == "pending":
            missing.append(grade.reason)
        if plan.grade_action == "keep" and plan.reason != "NON_RATED_STAGE":
            missing.append(plan.reason)
        if grade.action == "clear":
            missing.append("LIFECYCLE_EXCLUDED_FROM_GRADING")
        if cutoff != cycle.cutoff_date_la:
            missing.append("HISTORICAL_PREVIEW_CURRENT_WORKFLOW_STATE")
        by_day = {r.day: r for r in result.effective_days}
        recent7 = [by_day.get(cutoff - timedelta(days=i)) for i in range(7)]
        observed = sum(
            r is not None and r.observed_stock is not None and r.observed_stock >= ZERO
            for r in recent7
        )
        low = sum(
            r is not None
            and r.observed_stock is not None
            and ZERO <= r.observed_stock <= rules.low_stock
            for r in recent7
        )
        today = by_day.get(cutoff)
        stock30 = sum(
            r.observed_stock is not None and r.observed_stock > rules.low_stock
            for r in result.effective_days
            if cutoff - timedelta(days=29) <= r.day <= cutoff
        )
        weeks, averages = [], []
        for i in range(4):
            start = cutoff - timedelta(days=27 - i * 7)
            values = [by_day.get(start + timedelta(days=j)) for j in range(7)]
            quantities = [
                r.sales_qty
                for r in values
                if r is not None
                and r.sales_qty is not None
                and r.sales_qty.is_finite()
                and r.sales_qty >= ZERO
            ]
            weeks.append(len(quantities))
            averages.append(sum(quantities, ZERO) / 7 if len(quantities) == 7 else None)

        def window(length, weight):
            start = cutoff - timedelta(days=length - 1)
            rows = [r for r in result.financial_inputs if start <= r.day <= cutoff]
            valid = [
                r
                for r in rows
                if r.verified
                and r.sales is not None
                and r.sales.is_finite()
                and r.sales >= ZERO
                and r.profit is not None
                and r.profit.is_finite()
            ]
            complete = len(rows) == len(valid) == len({r.day for r in valid}) == length
            sales = sum((r.sales for r in valid), ZERO) if complete else None
            profit = sum((r.profit for r in valid), ZERO) if complete else None
            return FinancialWindowEvidence(
                days=length,
                valid_days=len({r.day for r in valid}),
                sales_amount=sales,
                profit_amount=profit,
                margin_percent=profit / sales * 100
                if sales is not None and sales > ZERO and profit is not None
                else None,
                weight_percent=weight,
            )

        ready = plan.grade_action == "publish" and not workflow_blocked
        return ListingEvaluationPreview(
            listing_id=listing_id,
            cutoff_la=cutoff,
            current_lifecycle=result.current_stage,
            current_grade=result.current_grade,
            lifecycle_evidence_reason=decision.reason,
            first_positive_date_la=result.first_positive_date,
            cutoff_wfs_available_quantity=today.observed_stock if today is not None else None,
            consecutive_low_stock_days=decision.low_streak,
            valid_stock_days_30=stock30,
            grade_publication_status="verified_candidate" if ready else "upstream_unconfirmed",
            lifecycle_candidate=plan.stage if not workflow_blocked else result.current_stage,
            grade_candidate=plan.grade if ready else None,
            valid_short=grade.short_valid,
            valid_medium=grade.medium_valid,
            weighted_margin_percent=grade.weighted_margin if ready else None,
            observed_stock_days_7=observed,
            low_stock_days_7=low,
            prior_effective_stock=result.first_positive_date is not None
            or any(
                r.observed_stock is not None and r.observed_stock > ZERO
                for r in result.effective_days
            ),
            currently_archived=result.archived,
            rule_version=version,
            rule_source="database" if version else "default",
            missing_evidence=list(dict.fromkeys(missing)),
            short_financial=window(rules.short_days, rules.short_weight),
            medium_financial=window(rules.medium_days, rules.medium_weight),
            weekly_valid_days=tuple(weeks),
            weekly_average_sales=tuple(averages),
            weighted_daily_qty=decision.turnover.weighted_daily,
            startup_calendar_days=result.startup_valid_days,
            repair_calendar_days=result.repair_valid_days,
        )
