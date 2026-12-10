"""Read-only V3 comparison over the existing Listing and Daily Sales sources.

Not a publication route or a scheduled task. In particular, the existing
Daily Sales Item MART has no daily WFS/FBM quantity split. For a shadow
estimate only, its Item sales can be used for inventory debit, with that
unverified assumption recorded. This must not be used as approval evidence.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.modules.listing_rule_config.evaluation_rules import (
    DayInput,
    EffectiveDay,
    FinancialInput,
    GradeDecision,
    LifecycleInput,
    MixedProfitPolicy,
    Rules,
    StageDecision,
    evaluate_grade,
    evaluate_stage,
    resolve_inventory,
)
from app.modules.listing_rule_config.financial_read_check import financial_day_issues
from app.modules.listing_rule_config.lifecycle_history import stockout_recovery_days
from app.modules.listing_rule_config.schemas import ListingEvaluationOptions, ListingGradeRuleConfig

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

ZERO = Decimal("0")
MATURE_STAGES = frozenset({"上升期", "稳定期", "下滑期", "滞销期", "修复期"})


@dataclass(frozen=True)
class ListingKey:
    account: str
    store: str
    item: str
    msku: str | None

    @classmethod
    def from_row(cls, row: Any) -> ListingKey:
        return cls(row.source_account_ref, row.store_id, row.item_id, row.msku)

    def matches_item(self, row: Any) -> bool:
        return (row.source_account_ref, row.store_id, row.item_id) == (
            self.account,
            self.store,
            self.item,
        )


@dataclass(frozen=True)
class HistoryEvidence:
    """Existing first observed WFS date and separately recorded lifecycle history."""

    startup_start: date | None = None
    first_positive_date: date | None = None
    first_positive_source: str | None = None
    stockout_previous_stage: str | None = None
    stockout_entered_at: date | None = None
    repair_entered_at: date | None = None
    repair_reasons: tuple[str, ...] = ()
    manual_locked: bool = False
    archived: bool = False


@dataclass(frozen=True)
class StockEvidence:
    day: date
    wfs_qty: Decimal | None


@dataclass(frozen=True)
class EvaluationResult:
    listing_id: UUID
    cutoff: date
    rule_version: int
    current_stage: str | None
    current_grade: str | None
    stage_candidate: StageDecision
    grade_candidate: GradeDecision
    grade_on_stage: str | None
    effective_days: tuple[EffectiveDay, ...]
    missing_sales_dates: tuple[date, ...]
    ambiguous_sales_dates: tuple[date, ...]
    inferred_item_sales_dates: tuple[date, ...]
    financial_issues: tuple[str, ...]
    startup_valid_days: int | None
    repair_valid_days: int | None
    stockout_observed_days: int | None
    stockout_candidate_days: int | None
    first_positive_date: date | None
    first_positive_source: str | None
    notes: tuple[str, ...]
    # There is deliberately no callable publish method or activation flag.
    publication_allowed: bool = False


def rules_from_version(config: ListingGradeRuleConfig) -> Rules:
    options = config.v3 or ListingEvaluationOptions()
    return Rules.from_existing(
        config,
        startup_days=options.startup_observation_days,
        low_turnover=options.low_turnover_daily_qty,
        max_inferred_days=options.max_inferred_stock_days,
        startup_long_stockout=options.startup_long_stockout,
        mixed_profit=(
            MixedProfitPolicy(options.mixed_profit_policy)
            if options.mixed_profit_policy is not None
            else None
        ),
    )


def _number(value: Any) -> Decimal | None:
    # The authoritative MART uses Decimal. Reject strings/floats rather than
    # silently converting malformed data into a usable observation.
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return None
    result = Decimal(value)
    return result if result.is_finite() else None


def _nonnegative(value: Any) -> Decimal | None:
    result = _number(value)
    return result if result is not None and result >= ZERO else None


def _item_quantity(rows: Sequence[Any]) -> Decimal | None:
    """Match the existing Item/day aggregation; duplicate MSKUs are ambiguous."""
    if not rows:
        return None
    keys = [row.msku.strip() if isinstance(row.msku, str) else "" for row in rows]
    if len(rows) > 1 and (not all(keys) or len(set(keys)) != len(keys)):
        return None
    quantities = [_nonnegative(row.sales_qty) for row in rows]
    if any(value is None for value in quantities):
        return None
    return sum(quantities, ZERO)


def _valid_count(days: Sequence[EffectiveDay], start: date | None, low: int) -> int | None:
    if start is None:
        return None
    return sum(
        row.day >= start
        and row.effective_stock is not None
        and row.effective_stock > low
        and row.sales_qty is not None
        for row in days
    )


def _recovery(
    days: Sequence[EffectiveDay],
    *,
    history: HistoryEvidence,
    cutoff: date,
    config: ListingGradeRuleConfig,
    observed_only: bool,
) -> int | None:
    if not days or history.stockout_entered_at is None:
        return None
    values = [
        StockEvidence(r.day, _nonnegative(r.observed_stock if observed_only else r.effective_stock))
        for r in days
    ]
    # A verified historical recovery remains evidence even when the current
    # snapshot is missing. The stage kernel still checks current stock first.
    if observed_only:
        healthy = [
            r.day
            for r in values
            if r.wfs_qty is not None and r.wfs_qty > config.inventory_repair.low_stock_max_units
        ]
        if not healthy:
            return None
        cutoff = max(healthy)
    return stockout_recovery_days(
        values,
        cutoff=cutoff,
        entered_at=history.stockout_entered_at,
        rule=config.inventory_repair,
    )


def first_sellable_start(day: date | None, *, cutoff: date) -> date | None:
    """V3 interim business rule: the existing first observed WFS sellable LA date."""
    return day if type(day) is date and day <= cutoff else None


def evaluate_rows(
    *,
    listing: Any,
    stock_rows: Sequence[Any],
    sales_rows: Sequence[Any],
    all_stores_ad_totals: Mapping[date, Decimal | None],
    cutoff: date,
    config: ListingGradeRuleConfig,
    rule_version: int,
    history: HistoryEvidence,
) -> EvaluationResult:
    """Build the same scoped evidence for lifecycle and grade in one evaluation.

    No row is manufactured for financial or sales coverage. Missing item/day
    sales are not silently zero; explicit zero rows are counted normally.
    Existing Daily Sales financial validation is reused unchanged.
    """
    rules = rules_from_version(config)
    # The existing first sellable date is authoritative for this interim rule.
    # A supplied start is retained only for older internal fixture callers.
    # Never initialize an unrelated unknown historical stage from this fallback.
    if listing.lifecycle_status == "启动期" or (
        listing.lifecycle_status == "断货期" and history.stockout_previous_stage == "启动期"
    ):
        first = first_sellable_start(history.first_positive_date, cutoff=cutoff)
        fixture_start = first_sellable_start(history.startup_start, cutoff=cutoff)
        history = replace(
            history,
            startup_start=first or (fixture_start if history.first_positive_date is None else None),
        )
    key = ListingKey.from_row(listing)
    stocks = {}
    sales_by_day = defaultdict(list)
    exact_financial = []
    financial_issues = set()
    window_start = cutoff - timedelta(days=rules.medium_days - 1)
    # Include enough real history for startup/recovery, even if the old trend
    # evaluator only needs 30 days. All actual queries below are Item-scoped.
    start = cutoff - timedelta(days=max(30, rules.medium_days, rules.long_stockout_days + 2) - 1)
    for row in stock_rows:
        if not key.matches_item(row):
            raise ValueError("STOCK_SCOPE_MISMATCH")
        day = row.snapshot_date_la
        if day > cutoff:
            continue
        if day in stocks:
            raise ValueError("DUPLICATE_STOCK_DATE")
        value = row.wfs_available_quantity
        # Invalid non-null data must not be converted into a missing snapshot
        # and then repaired by the inference fallback.
        stocks[day] = _number(value) if value is not None else None
        if value is not None and stocks[day] is None:
            stocks[day] = Decimal("-1")
        start = min(start, day)
    for row in sales_rows:
        if not key.matches_item(row):
            raise ValueError("SALES_SCOPE_MISMATCH")
        day = row.business_date_la
        if day > cutoff:
            continue
        sales_by_day[day].append(row)
        if day >= window_start and row.msku == key.msku:
            issues = financial_day_issues(row, all_stores_ad_totals=all_stores_ad_totals)
            financial_issues.update(issues)
            exact_financial.append(
                FinancialInput(
                    day, _number(row.sales_amount), _number(row.gross_profit_amount), not issues
                )
            )
    # Count only effective days on or after the selected first sellable date.
    for history_day in (
        history.startup_start,
        history.stockout_entered_at,
        history.repair_entered_at,
    ):
        if history_day is not None and history_day <= cutoff:
            start = min(start, history_day)
    inputs = []
    missing = []
    ambiguous = []
    for offset in range((cutoff - start).days + 1):
        day = start + timedelta(days=offset)
        rows = sales_by_day.get(day, ())
        quantity = _item_quantity(rows)
        if not rows:
            missing.append(day)
        elif quantity is None:
            ambiguous.append(day)
        inputs.append(DayInput(day, stocks.get(day), quantity))
    days = resolve_inventory(inputs, cutoff=cutoff, rules=rules)
    assumed = tuple(r.day for r in days if r.source == "inferred")
    prior_wfs = any(_nonnegative(qty) is not None and qty > ZERO for qty in stocks.values())
    observed_mature_days = sum(
        r.source == "observed"
        and r.effective_stock is not None
        and r.effective_stock > rules.low_stock
        and r.sales_qty is not None
        for r in days
    )
    stage = "已归档" if history.archived else listing.lifecycle_status
    startup_valid = _valid_count(days, history.startup_start, rules.low_stock)
    repair_valid = _valid_count(days, history.repair_entered_at, rules.low_stock)
    observed_recovery = _recovery(
        days, history=history, cutoff=cutoff, config=config, observed_only=True
    )
    estimated_recovery = _recovery(
        days, history=history, cutoff=cutoff, config=config, observed_only=False
    )
    # The actual previously proven long interruption has precedence over an
    # estimated or later short event, matching the existing #412 protection.
    recovered = (
        observed_recovery
        if observed_recovery is not None and observed_recovery > rules.long_stockout_days
        else estimated_recovery
    )
    if recovered is None:
        recovered = observed_recovery
    notes = []
    if assumed:
        notes.append("INFERENCE_USES_ITEM_SALES_WITHOUT_DAILY_WFS_FBM_SPLIT")
    if stage == "启动期" and history.startup_start is None:
        notes.append("FIRST_WFS_SELLABLE_DATE_MISSING")
    if stage == "修复期" and history.repair_entered_at is None:
        notes.append("REPAIR_HISTORY_NOT_VERIFIED")
    if stage == "修复期" and history.repair_reasons and "stockout" not in history.repair_reasons:
        notes.append("LEGACY_MONITOR_REPAIR_REQUIRES_V3_MIGRATION_REVIEW")
    exact_dates = {r.day for r in exact_financial}
    if len(exact_dates) < len(exact_financial):
        financial_issues.add("DUPLICATE_FINANCIAL_DATES")
    if len(exact_dates) < rules.medium_days:
        financial_issues.add("GRADE_FINANCIAL_DATES_MISSING")
    # Old repair due solely to price/buybox is not automatically migrated by
    # this shadow adapter: preserve it pending a deliberate migration policy.
    repair_start = history.repair_entered_at
    if stage == "修复期" and history.repair_reasons and "stockout" not in history.repair_reasons:
        repair_start, repair_valid = None, None
    context = LifecycleInput(
        current_stage=stage,
        mature_verified=stage in MATURE_STAGES or observed_mature_days >= rules.startup_days,
        prior_wfs_verified=prior_wfs,
        startup_start=history.startup_start,
        startup_valid_days=startup_valid,
        repair_start=repair_start,
        repair_valid_days=repair_valid,
        stockout_previous_stage=history.stockout_previous_stage,
        stockout_recovery_days=recovered,
        unaccepted_long_stockout=observed_recovery is not None
        and observed_recovery > rules.long_stockout_days,
        manual_locked=history.manual_locked,
    )
    candidate = evaluate_stage(context, days, cutoff=cutoff, rules=rules)
    grade_stage = candidate.stage
    grade = evaluate_grade(
        grade_stage, exact_financial, cutoff=cutoff, rules=rules, turnover=candidate.turnover
    )
    return EvaluationResult(
        listing_id=listing.id,
        cutoff=cutoff,
        rule_version=rule_version,
        current_stage=stage,
        current_grade=listing.product_grade,
        stage_candidate=candidate,
        grade_candidate=grade,
        grade_on_stage=grade_stage,
        effective_days=days,
        missing_sales_dates=tuple(missing),
        ambiguous_sales_dates=tuple(ambiguous),
        inferred_item_sales_dates=assumed,
        financial_issues=tuple(sorted(financial_issues)),
        startup_valid_days=startup_valid,
        repair_valid_days=repair_valid,
        stockout_observed_days=observed_recovery,
        stockout_candidate_days=recovered,
        first_positive_date=history.first_positive_date,
        first_positive_source=history.first_positive_source,
        notes=tuple(notes),
    )


class WindowTotalsCache:
    """One calculation pass only; never share across sessions or runs."""

    def __init__(self):
        self._windows = {}

    def read(self, start, cutoff, loader):
        key = (start, cutoff)
        if key not in self._windows:
            self._windows[key] = dict(loader(start, cutoff))
        # A consumer cannot mutate shared validation evidence.
        return dict(self._windows[key])

    def assert_unchanged(self, loader):
        # READ COMMITTED may observe new finance data during a long cycle.
        # Reject the transaction if the publication-pass totals have changed.
        for (start, cutoff), expected in self._windows.items():
            if dict(loader(start, cutoff)) != expected:
                raise RuntimeError("V3_AD_TOTALS_CHANGED_DURING_PUBLICATION")


class ListingEvaluationEngine:
    """Backend-internal read-only service; no route or automatic caller yet."""

    def __init__(self, session: Session, *, window_totals: WindowTotalsCache | None = None) -> None:
        self.session = session
        self.window_totals = window_totals

    def evaluate(
        self,
        *,
        listing_id: UUID,
        account_refs: frozenset[str],
        cutoff: date,
        rule_version: int,
        # Legacy internal argument retained for API compatibility; not a user field.
        # The actual ORM path uses only the existing first WFS sellable date.
        verified_startup_start: date | None = None,
    ) -> EvaluationResult:
        from sqlalchemy import select

        from app.core.api import ApiError, ErrorCode
        from app.modules.data_pages.models import (
            DailySalesItemDayMart,
            ListingArchiveState,
            ListingManagementCurrentMart,
            WalmartListingInventoryDailyFact,
        )
        from app.modules.listing_rule_config.automation import (
            _first_wfs_date,
            _manual_override_exists,
            _stockout_history,
        )
        from app.modules.listing_rule_config.grade_publication import (
            _all_stores_day_ad_spend_totals,
        )
        from app.modules.listing_rule_config.models import ListingGradeRuleVersion

        # The caller supplies the same immutable rule version and LA cutoff as
        # the review cycle. Do not select whichever version happens to be newest.
        if rule_version < 0:
            raise ValueError("INVALID_RULE_VERSION")
        with self.session.no_autoflush:
            listing = self.session.scalar(
                select(ListingManagementCurrentMart).where(
                    ListingManagementCurrentMart.id == listing_id,
                    ListingManagementCurrentMart.source_account_ref.in_(account_refs),
                )
            )
            if listing is None:
                raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
            if rule_version == 0:
                config = ListingGradeRuleConfig()
            else:
                row = self.session.scalar(
                    select(ListingGradeRuleVersion).where(
                        ListingGradeRuleVersion.version == rule_version
                    )
                )
                if row is None:
                    raise ValueError("RULE_VERSION_NOT_FOUND")
                config = ListingGradeRuleConfig.model_validate(row.config_json)
            key = ListingKey.from_row(listing)
            archived = bool(
                self.session.scalar(
                    select(ListingArchiveState.is_archived).where(
                        ListingArchiveState.listing_id == listing.id
                    )
                )
            )
            first_date, first_source = _first_wfs_date(self.session, listing)
            previous = None
            stockout_at = None
            repair_at = None
            repair_reasons = ()
            if listing.lifecycle_status == "断货期":
                previous, _, stockout_at = _stockout_history(self.session, listing, cutoff=cutoff)
                if previous == "修复期" and stockout_at is not None:
                    _, repair_reasons, repair_at = _stockout_history(
                        self.session,
                        listing,
                        cutoff=stockout_at - timedelta(days=1),
                        stage="修复期",
                    )
            elif listing.lifecycle_status == "修复期":
                _, repair_reasons, repair_at = _stockout_history(
                    self.session, listing, cutoff=cutoff
                )
            startup_start = first_sellable_start(first_date, cutoff=cutoff)
            history = HistoryEvidence(
                startup_start=startup_start
                if (listing.lifecycle_status == "启动期" or previous == "启动期")
                else None,
                first_positive_date=first_date,
                first_positive_source=first_source,
                stockout_previous_stage=previous,
                stockout_entered_at=stockout_at,
                repair_entered_at=repair_at,
                repair_reasons=repair_reasons,
                manual_locked=_manual_override_exists(self.session, listing),
                archived=archived,
            )
            stock_model = WalmartListingInventoryDailyFact
            # Full existing history for a SINGLE Item, not a full-store scan.
            stock_rows = list(
                self.session.scalars(
                    select(stock_model)
                    .where(
                        stock_model.source_account_ref == key.account,
                        stock_model.store_id == key.store,
                        stock_model.item_id == key.item,
                        stock_model.snapshot_date_la <= cutoff,
                    )
                    .order_by(stock_model.snapshot_date_la)
                ).all()
            )
            rules = rules_from_version(config)
            start = cutoff - timedelta(
                days=max(30, rules.medium_days, rules.long_stockout_days + 2) - 1
            )
            earlier = [r.snapshot_date_la for r in stock_rows]
            earlier.extend(
                d
                for d in (history.startup_start, stockout_at, repair_at)
                if d is not None and d <= cutoff
            )
            start = min([start, *earlier])
            sales_model = DailySalesItemDayMart
            sales_rows = list(
                self.session.scalars(
                    select(sales_model)
                    .where(
                        sales_model.source_account_ref == key.account,
                        sales_model.store_id == key.store,
                        sales_model.item_id == key.item,
                        sales_model.business_date_la.between(start, cutoff),
                    )
                    .order_by(sales_model.business_date_la)
                ).all()
            )
            window_start = cutoff - timedelta(days=rules.medium_days - 1)

            def load_totals(start, end):
                return _all_stores_day_ad_spend_totals(self.session, start, end)

            totals = (
                load_totals(window_start, cutoff)
                if self.window_totals is None
                else self.window_totals.read(window_start, cutoff, load_totals)
            )
            return evaluate_rows(
                listing=listing,
                stock_rows=stock_rows,
                sales_rows=sales_rows,
                all_stores_ad_totals=totals,
                cutoff=cutoff,
                config=config,
                rule_version=rule_version,
                history=history,
            )
