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
from app.modules.data_pages.models import (
    DailySalesItemDayMart,
    ListingArchiveState,
    ListingManagementCurrentMart,
    WalmartListingInventoryDailyFact,
)
from app.modules.listing_rule_config.automation import evaluate_listing
from app.modules.listing_rule_config.financial_read_check import (
    financial_day_issues,
    financial_window_issues,
)
from app.modules.listing_rule_config.grade_publication import (
    _all_stores_day_ad_spend_totals,
    verified_financial_result,
)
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


def lifecycle_allows_grade(
    stage: str | None,
    *,
    archived: bool,
    config: ListingGradeRuleConfig,
) -> bool:
    return not archived and stage in config.included_stages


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


def _qualified_financial_rows(
    days: list[DailySalesItemDayMart],
    *,
    cutoff: date,
    config: ListingGradeRuleConfig,
) -> tuple[list[DailySalesItemDayMart], list[DailySalesItemDayMart]]:
    """Diagnostic margin *only*, never evidence of ad/fee finalization.

    The MART contains no trusted zero-business-day publication marker: absent
    rows do not become zero dates. Missing currency is excluded, not assumed USD.
    """
    start_medium = cutoff - timedelta(days=config.medium_days - 1)
    start_short = cutoff - timedelta(days=config.short_days - 1)
    qualified: dict[date, DailySalesItemDayMart] = {}
    for day in days:
        if not start_medium <= day.business_date_la <= cutoff:
            continue
        if (
            day.cost_status != "complete"
            or day.gross_profit_amount is None
            or day.sales_amount is None
            or not day.sales_amount.is_finite()
            or not day.gross_profit_amount.is_finite()
            or day.sales_amount < ZERO
            or day.missing_cost_codes_json
            or day.sales_currency_code != "USD"
            or day.gross_profit_currency_code != "USD"
        ):
            continue
        qualified[day.business_date_la] = day

    medium = list(qualified.values())
    short = [row for row in medium if row.business_date_la >= start_short]
    return short, medium


def _financial_window(
    rows: list[DailySalesItemDayMart], *, days: int, weight: int
) -> FinancialWindowEvidence:
    sales = sum((row.sales_amount or ZERO for row in rows), ZERO) if rows else None
    profit = sum((row.gross_profit_amount or ZERO for row in rows), ZERO) if rows else None
    margin = None
    if sales is not None and sales > ZERO and profit is not None:
        margin = profit / sales * 100
    return FinancialWindowEvidence(
        days=days,
        valid_days=len(rows),
        sales_amount=sales,
        profit_amount=profit,
        margin_percent=margin,
        weight_percent=weight,
    )


def basic_financial_candidate(
    days: list[DailySalesItemDayMart],
    *,
    cutoff: date,
    config: ListingGradeRuleConfig,
) -> tuple[str | None, int, int, Decimal | None]:
    short, medium = _qualified_financial_rows(days, cutoff=cutoff, config=config)
    n_short, n_medium = len(short), len(medium)
    if n_short < config.short_min_valid_days or n_medium < config.medium_min_valid_days:
        return None, n_short, n_medium, None

    sales_short = sum((row.sales_amount or ZERO for row in short), ZERO)
    profit_short = sum((row.gross_profit_amount or ZERO for row in short), ZERO)
    sales_medium = sum((row.sales_amount or ZERO for row in medium), ZERO)
    profit_medium = sum((row.gross_profit_amount or ZERO for row in medium), ZERO)

    if sales_short == ZERO and profit_short < ZERO:
        return "D", n_short, n_medium, None
    if sales_short <= ZERO or sales_medium <= ZERO:
        return None, n_short, n_medium, None

    margin = (
        (profit_short / sales_short * 100) * Decimal(config.short_weight_percent)
        + (profit_medium / sales_medium * 100) * Decimal(config.medium_weight_percent)
    ) / 100
    if margin > config.a_above_percent:
        grade = "A"
    elif margin >= config.b_min_percent:
        grade = "B"
    elif margin >= config.c_min_percent:
        grade = "C"
    else:
        grade = "D"
    return grade, n_short, n_medium, margin


def stockout_candidate(
    inventory: list[WalmartListingInventoryDailyFact],
    *,
    cutoff: date,
    low_limit: int,
    prior_effective_stock: bool,
    fulfillment_type: str | None,
    currently_archived: bool,
    consecutive_days: int = 7,
) -> tuple[str | None, int, int]:
    """Only Item-level WFS inventory evidence decides stockout eligibility."""
    since = cutoff - timedelta(days=consecutive_days - 1)
    recent = {
        row.snapshot_date_la: row for row in inventory if since <= row.snapshot_date_la <= cutoff
    }
    observed = sum(row.wfs_available_quantity is not None for row in recent.values())
    low = sum(
        row.wfs_available_quantity is not None and row.wfs_available_quantity <= low_limit
        for row in recent.values()
    )
    candidate = (
        "断货期"
        if (
            not currently_archived
            and prior_effective_stock
            and observed == consecutive_days
            and low == consecutive_days
        )
        else None
    )
    return candidate, observed, low


class ListingEvaluationPreviewService:
    """Account-scoped, exact-identity, read-only diagnostic for one Listing."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self._ad_totals = {}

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
                ListingEvaluationSnapshot.publication_status == "published",
            )
            .order_by(ListingEvaluationSnapshot.cutoff_date_la.desc())
            .limit(1)
        )
        if snap is None or snap.grade_candidate != listing.product_grade:
            return None
        # The snapshot preserves candidate metrics, not the independent formal
        # recalculation totals. Keep that distinction visible.
        return SavedExplanation(
            source="published_grade",
            result=snap.grade_candidate,
            reason="已找到正式发布批次；该批次的原试算指标如下，正式重算明细未单独保存。",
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
                result = self.evaluate(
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

    def evaluate(
        self,
        *,
        listing_id: UUID,
        account_refs: frozenset[str],
        cutoff: date,
        config: ListingGradeRuleConfig | None = None,
        rule_version: int | None = None,
    ) -> ListingEvaluationPreview:
        listing = self.session.scalar(
            select(ListingManagementCurrentMart).where(
                ListingManagementCurrentMart.id == listing_id,
                ListingManagementCurrentMart.source_account_ref.in_(account_refs),
            )
        )
        if listing is None:
            # Hidden records and unknown identifiers share the same response.
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)

        if config is None:
            now = datetime.now(UTC)
            version = self.session.scalar(
                select(ListingGradeRuleVersion)
                .where(ListingGradeRuleVersion.effective_from <= now)
                .order_by(ListingGradeRuleVersion.version.desc())
                .limit(1)
            )
            config = (
                ListingGradeRuleConfig.model_validate(version.config_json)
                if version is not None
                else ListingGradeRuleConfig()
            )
            rule_version = version.version if version is not None else 0
        elif rule_version is None:
            raise ValueError("rule_version is required when config is provided")

        # Financial candidate stays MSKU-scoped. Lifecycle must instead use the
        # SAME account/store/Item WFS history and multi-MSKU sales aggregation
        # as the audited automatic publisher. ERP fulfillment_type is not proof.
        start = cutoff - timedelta(days=config.medium_days - 1)
        sales = list(
            self.session.scalars(
                select(DailySalesItemDayMart).where(
                    DailySalesItemDayMart.source_account_ref == listing.source_account_ref,
                    DailySalesItemDayMart.store_id == listing.store_id,
                    DailySalesItemDayMart.item_id == listing.item_id,
                    DailySalesItemDayMart.msku.is_not_distinct_from(listing.msku),
                    DailySalesItemDayMart.business_date_la.between(start, cutoff),
                )
            ).all()
        )
        stock_start = cutoff - timedelta(
            days=max(30, config.inventory_repair.stockout_consecutive_days) - 1
        )
        stock = list(
            self.session.scalars(
                select(WalmartListingInventoryDailyFact).where(
                    WalmartListingInventoryDailyFact.source_account_ref
                    == listing.source_account_ref,
                    WalmartListingInventoryDailyFact.store_id == listing.store_id,
                    WalmartListingInventoryDailyFact.item_id == listing.item_id,
                    WalmartListingInventoryDailyFact.snapshot_date_la.between(stock_start, cutoff),
                )
            ).all()
        )
        stock_by_day = {row.snapshot_date_la: row.wfs_available_quantity for row in stock}
        recent7 = [stock_by_day.get(cutoff - timedelta(days=i)) for i in range(7)]
        observed = sum(quantity is not None for quantity in recent7)
        low = sum(
            quantity is not None and quantity <= config.inventory_repair.low_stock_max_units
            for quantity in recent7
        )
        prior = self.session.scalar(
            select(WalmartListingInventoryDailyFact.snapshot_date_la)
            .where(
                WalmartListingInventoryDailyFact.source_account_ref == listing.source_account_ref,
                WalmartListingInventoryDailyFact.store_id == listing.store_id,
                WalmartListingInventoryDailyFact.item_id == listing.item_id,
                WalmartListingInventoryDailyFact.snapshot_date_la <= cutoff,
                WalmartListingInventoryDailyFact.wfs_available_quantity > 0,
            )
            .limit(1)
        )
        archive = self.session.scalar(
            select(ListingArchiveState).where(ListingArchiveState.listing_id == listing.id)
        )
        archived = bool(archive is not None and archive.is_archived)
        grade, n_short, n_medium, margin = basic_financial_candidate(
            sales, cutoff=cutoff, config=config
        )
        # Read-only authoritative decision: this is the same function the
        # publisher uses, including the locked first-stock provenance, manual
        # overrides, archive protections and item-level WFS facts.
        decision = evaluate_listing(self.session, listing, cutoff=cutoff, config=config)
        stage = decision.stage
        lifecycle_reason = decision.reason
        stock_valid30 = decision.valid_stock_days_30
        short_rows, medium_rows = _qualified_financial_rows(sales, cutoff=cutoff, config=config)
        known_stages = {
            "测品期",
            "打品期",
            "启动期",
            "上升期",
            "稳定期",
            "下滑期",
            "断货期",
            "修复期",
            "清货期",
            "已归档",
        }
        missing = []
        totals = {}
        if sales and lifecycle_allows_grade(
            listing.lifecycle_status, archived=archived, config=config
        ):
            key = (start, cutoff)
            if key not in self._ad_totals:
                self._ad_totals[key] = _all_stores_day_ad_spend_totals(self.session, start, cutoff)
            totals = self._ad_totals[key]
        verified = verified_financial_result(
            sales,
            cutoff=cutoff,
            stage=listing.lifecycle_status,
            config=config,
            all_stores_ad_totals=totals,
        )
        if lifecycle_allows_grade(listing.lifecycle_status, archived=archived, config=config):
            # Show exactly the same valid-day sample that formal publication uses.
            # Invalid dates must not change the diagnostic grade or displayed margin.
            medium_rows = (
                [row for row in sales if not financial_day_issues(row, all_stores_ad_totals=totals)]
                if verified is not None
                else []
            )
            short_start = cutoff - timedelta(days=config.short_days - 1)
            short_rows = [row for row in medium_rows if row.business_date_la >= short_start]
            n_short, n_medium = len(short_rows), len(medium_rows)
            grade = verified.grade if verified and verified.grade in {"A", "B", "C", "D"} else None
            margin = verified.weighted_margin if grade is not None else None
            if verified is None:
                missing.append("DUPLICATE_FINANCIAL_DATES")
            elif (
                verified.valid_short < config.short_min_valid_days
                or verified.valid_medium < config.medium_min_valid_days
            ):
                missing.append("DAILY_SALES_VALID_DAYS_INSUFFICIENT")
                missing.extend(
                    financial_window_issues(
                        sales,
                        cutoff=cutoff,
                        medium_days=config.medium_days,
                        all_stores_ad_totals=totals,
                    )
                )
        if stage is None and listing.lifecycle_status not in known_stages:
            missing.append("HISTORICAL_LIFECYCLE_APPROVAL_EVENTS_UNVERIFIED")
        if lifecycle_reason and stage is None:
            missing.append(lifecycle_reason)
        if stock_valid30 < config.lifecycle.growth_min_valid_days_30:
            missing.append("SALES_TREND_VALID_STOCK_DAYS_INSUFFICIENT")
        if listing.lifecycle_status not in known_stages:
            missing.append("PREVIOUS_LIFECYCLE_STAGE_UNVERIFIED")
        if not rule_version:
            missing.append("RULE_VERSION_NOT_PUBLISHED")
        if not lifecycle_allows_grade(
            listing.lifecycle_status,
            archived=archived,
            config=config,
        ):
            grade = None
            margin = None
            missing.append("LIFECYCLE_EXCLUDED_FROM_GRADING")
        if grade is None and "LIFECYCLE_EXCLUDED_FROM_GRADING" not in missing:
            missing.append("BASIC_FINANCIAL_SAMPLE_INSUFFICIENT_OR_UNCALCULABLE")
        if observed < 7:
            missing.append("LATEST_WFS_SNAPSHOT_INCOMPLETE")
        if prior is None:
            missing.append("NO_POSITIVE_WFS_HISTORY")
        if archived:
            missing.append("CURRENT_ARCHIVE_STATE_NOT_AS_OF_CUTOFF")
        if stage is None and listing.lifecycle_status is None:
            missing.append("LIFECYCLE_INITIAL_STATE_UNVERIFIED")

        ready = bool(
            grade in {"A", "B", "C", "D"}
            and verified is not None
            and verified.grade == grade
            and not archived
            and rule_version
        )
        if grade is not None and verified is not None and verified.grade != grade:
            missing.append("VERIFIED_GRADE_DIFFERS_FROM_DIAGNOSTIC")
        return ListingEvaluationPreview(
            grade_publication_status="verified_candidate" if ready else "upstream_unconfirmed",
            listing_id=listing.id,
            cutoff_la=cutoff,
            current_lifecycle=listing.lifecycle_status,
            current_grade=listing.product_grade,
            lifecycle_evidence_reason=lifecycle_reason,
            first_positive_date_la=decision.first_positive_date_la,
            cutoff_wfs_available_quantity=stock_by_day.get(cutoff),
            consecutive_low_stock_days=decision.consecutive_low_stock_days,
            valid_stock_days_30=stock_valid30,
            lifecycle_candidate=stage,
            grade_candidate=grade,
            valid_short=n_short,
            valid_medium=n_medium,
            weighted_margin_percent=margin,
            short_financial=_financial_window(
                short_rows, days=config.short_days, weight=config.short_weight_percent
            ),
            medium_financial=_financial_window(
                medium_rows, days=config.medium_days, weight=config.medium_weight_percent
            ),
            weekly_valid_days=decision.weekly_valid_days,
            weekly_average_sales=decision.weekly_average_sales,
            observed_stock_days_7=observed,
            low_stock_days_7=low,
            prior_effective_stock=prior is not None,
            currently_archived=archived,
            rule_version=rule_version or 0,
            rule_source="database" if rule_version else "default",
            missing_evidence=missing,
        )
