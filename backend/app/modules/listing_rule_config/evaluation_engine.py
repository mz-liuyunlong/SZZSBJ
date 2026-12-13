"""Listing calendar evaluator over existing scoped WFS and Daily Sales facts.

Sparse sales days after the first sellable date follow the owner-approved zero
policy. Known dated sync failures remain unknown. Item sales never debit WFS.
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
    calendar_days,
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
    archive_restored: bool = False
    workflow_stage: str | None = None
    workflow_status: str | None = None
    sku_operating_since: date | None = None
    workflow_verified_absent: bool = False
    stock_gap_dates: frozenset[date] = frozenset()
    stock_gap_veto_dates: frozenset[date] = frozenset()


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
    archived: bool = False
    financial_inputs: tuple[FinancialInput, ...] = ()


def rules_from_version(config: ListingGradeRuleConfig) -> Rules:
    options = config.v3 or ListingEvaluationOptions()
    return Rules.from_existing(
        config,
        startup_days=options.startup_observation_days,
        low_turnover=options.low_turnover_daily_qty,
        max_inferred_days=options.max_inferred_stock_days,
        startup_long_stockout="repair",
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
    sales_sync_failed_dates: frozenset[date] = frozenset(),
    finance_sync_failed_dates: frozenset[date] = frozenset(),
    monitor_observations: Mapping[date, tuple[bool | None, bool | None]] | None = None,
) -> EvaluationResult:
    """Build the same scoped evidence for lifecycle and grade in one evaluation.

    Missing item/day rows after the first WFS sellable date use the Listing
    sparse-zero policy unless a matching dated sync failure is known.
    Existing real rows still require normal financial validation.
    """
    rules = rules_from_version(config)
    # The existing first sellable date is authoritative for this interim rule.
    # A supplied start is retained only for older internal fixture callers.
    # Never initialize an unrelated unknown historical stage from this fallback.
    if (
        listing.lifecycle_status in {None, "启动期"}
        or (
            history.workflow_verified_absent
            and not history.manual_locked
            and listing.lifecycle_status in {"测品期", "打品期"}
        )
        or history.archive_restored
        or (listing.lifecycle_status == "断货期" and history.stockout_previous_stage == "启动期")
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
    calculation_start = cutoff - timedelta(days=max(30, rules.medium_days) - 1)
    first_wfs = first_sellable_start(history.first_positive_date, cutoff=cutoff)
    zero_start = max(first_wfs, calculation_start) if first_wfs is not None else None
    blocked_finance = sales_sync_failed_dates | finance_sync_failed_dates
    zero_sales_dates = []
    zero_finance_dates = []
    if any(window_start <= day <= cutoff for day in blocked_finance):
        financial_issues.add("GRADE_DAILY_SALES_SYNC_FAILED")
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
            if day in blocked_finance:
                issues = (*issues, "GRADE_DAILY_SALES_SYNC_FAILED")
            financial_issues.update(issues)
            exact_financial.append(
                FinancialInput(
                    day, _number(row.sales_amount), _number(row.gross_profit_amount), not issues
                )
            )
    # Include calendar history from the selected first sellable date.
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
        # Sparse Daily Sales: after the first actual WFS sellable date, absent
        # item rows mean no activity under the owner-approved Listing policy.
        # Do not call this a verified sync certificate, or write synthetic MART rows.
        eligible_zero = zero_start is not None and zero_start <= day <= cutoff
        if day in sales_sync_failed_dates:
            quantity = None
        if not rows:
            if eligible_zero and day not in sales_sync_failed_dates:
                quantity = ZERO
                zero_sales_dates.append(day)
            else:
                missing.append(day)
            if eligible_zero and day >= window_start and day not in blocked_finance:
                exact_financial.append(FinancialInput(day, ZERO, ZERO, True))
                zero_finance_dates.append(day)
        else:
            if day >= window_start and not any(row.msku == key.msku for row in rows):
                financial_issues.add("GRADE_MSKU_FINANCIAL_IDENTITY_UNVERIFIED")
            if quantity is None and day not in sales_sync_failed_dates:
                ambiguous.append(day)
        inputs.append(DayInput(day, stocks.get(day), quantity))
    # Daily Sales Item quantities mix WFS and FBM. Never debit WFS with them.
    days = resolve_inventory(inputs, cutoff=cutoff, rules=rules, allow_sales_inference=False)
    from app.modules.listing_rule_config.stock_gap_evidence import bridge_low_stock_gaps

    first_observed = min(
        (
            day
            for day, qty in stocks.items()
            if day <= cutoff and _nonnegative(qty) is not None and qty > ZERO
        ),
        default=None,
    )
    first_positive = min(
        (day for day in (first_wfs, first_observed) if day is not None), default=None
    )
    continuity_days, gap_inferred = bridge_low_stock_gaps(
        days,
        low=rules.low_stock,
        missing_days=history.stock_gap_dates,
        veto_days=history.stock_gap_veto_dates | sales_sync_failed_dates,
        first_positive=first_positive,
    )
    assumed = tuple(r.day for r in days if r.source == "inferred")
    prior_wfs = first_sellable_start(history.first_positive_date, cutoff=cutoff) is not None or any(
        _nonnegative(qty) is not None and qty > ZERO for qty in stocks.values()
    )
    stage = "已归档" if history.archived else listing.lifecycle_status
    stale_precommercial = (
        not history.archived
        and not history.manual_locked
        and history.workflow_verified_absent
        and stage in {"测品期", "打品期"}
    )
    if stale_precommercial:
        stage = None
    if not history.archived and history.archive_restored and stage == "已归档":
        stage = None
    if (
        not history.archived
        and not history.manual_locked
        and stage not in {"清货期", "已归档"}
        and history.workflow_stage in {"测品期", "打品期"}
    ):
        stage = history.workflow_stage
    startup_valid = calendar_days(history.startup_start, cutoff=cutoff)
    repair_valid = calendar_days(history.repair_entered_at, cutoff=cutoff)
    observed_recovery = _recovery(
        days, history=history, cutoff=cutoff, config=config, observed_only=True
    )
    estimated_recovery = _recovery(
        continuity_days, history=history, cutoff=cutoff, config=config, observed_only=False
    )
    # The actual previously proven long interruption has precedence over an
    # estimated or later short event, matching the existing #412 protection.
    recovered = (
        observed_recovery
        if observed_recovery is not None and observed_recovery >= rules.long_stockout_days
        else estimated_recovery
    )
    if recovered is None:
        recovered = observed_recovery
    notes = []
    notes.extend("LOW_STOCK_GAP_INFERRED:" + day.isoformat() for day in gap_inferred)
    if stale_precommercial:
        notes.append("STALE_PRECOMMERCIAL_STAGE_REEVALUATED")
    if history.workflow_stage:
        notes.append("ACTIVE_NEW_PRODUCT_STAGE:" + history.workflow_stage)
    if history.workflow_status:
        notes.append("ACTIVE_NEW_PRODUCT_STATUS:" + history.workflow_status)
    if history.archive_restored and listing.lifecycle_status == "已归档":
        notes.append("RESTORED_ARCHIVE_STAGE_REEVALUATION")
    notes.extend("ASSUMED_ZERO_SALES:" + day.isoformat() for day in zero_sales_dates)
    notes.extend("ASSUMED_ZERO_FINANCIAL:" + day.isoformat() for day in zero_finance_dates)
    notes.extend(
        "DAILY_SALES_SYNC_FAILED:" + day.isoformat()
        for day in sorted(sales_sync_failed_dates)
        if calculation_start <= day <= cutoff
    )
    notes.extend(
        "DAILY_SALES_FINANCE_SYNC_FAILED:" + day.isoformat()
        for day in sorted(blocked_finance)
        if window_start <= day <= cutoff
    )
    if assumed:
        notes.append("INFERENCE_USES_ITEM_SALES_WITHOUT_DAILY_WFS_FBM_SPLIT")
    if stage == "启动期" and history.startup_start is None:
        notes.append("FIRST_WFS_SELLABLE_DATE_MISSING")
    if stage == "修复期" and history.repair_entered_at is None:
        notes.append("REPAIR_HISTORY_NOT_VERIFIED")
    exact_dates = {r.day for r in exact_financial}
    if len(exact_dates) < len(exact_financial):
        financial_issues.add("DUPLICATE_FINANCIAL_DATES")
    if len(exact_dates) < rules.medium_days:
        financial_issues.add("GRADE_FINANCIAL_DATES_MISSING")
    from app.modules.listing_rule_config.evaluation import BusinessDay, _streak
    from app.modules.listing_rule_config.lifecycle_history import monitor_repair_reasons_since

    repair_start = history.repair_entered_at
    from app.modules.listing_rule_config.historical_recovery import (
        MARKER,
        historical_repair_start,
        recent_long_recovery,
    )

    historical_recovery = None
    recovered_start = None
    if not history.archived and not history.manual_locked and history.workflow_stage is None:
        historical_recovery = recent_long_recovery(
            continuity_days,
            first_positive=first_positive,
            cutoff=cutoff,
            low=rules.low_stock,
            long_days=rules.long_stockout_days,
            repair_days=rules.repair_days,
        )
        recovered_start = historical_repair_start(
            historical_recovery,
            current_stage=stage,
            first_positive=first_positive,
            cutoff=cutoff,
            startup_days=rules.startup_days,
            startup_policy=rules.startup_long_stockout,
        )
    if recovered_start is not None:
        repair_start = recovered_start
        repair_valid = calendar_days(repair_start, cutoff=cutoff)
    monitor_days = [
        BusinessDay(day, None, None, price, buybox)
        for day, (price, buybox) in sorted((monitor_observations or {}).items())
        if day <= cutoff
    ]
    monitor_rule = config.inventory_repair
    monitor_causes = monitor_repair_reasons_since(
        monitor_days, entered_at=cutoff, cutoff=cutoff, rule=monitor_rule
    )
    monitor_repair_causes = tuple(
        dict.fromkeys(
            (
                *history.repair_reasons,
                *monitor_repair_reasons_since(
                    monitor_days,
                    entered_at=repair_start or cutoff,
                    cutoff=cutoff,
                    rule=monitor_rule,
                ),
            )
        )
    )
    monitor_pending = tuple(
        cause
        for cause in monitor_repair_causes
        if cause in {"strike_price_abnormal", "buybox_abnormal"}
        and _streak(monitor_days, cutoff, cause, False) < monitor_rule.abnormal_recovery_days
    )
    if monitor_pending:
        notes.extend("MONITOR_RECOVERY_PENDING:" + cause for cause in monitor_pending)
    context = LifecycleInput(
        current_stage=stage,
        # A positive actual snapshot at least one startup window ago proves
        # minimum age, even if the historical first-stock lock is missing.
        # Never count sale rows or invent the exact first sellable date.
        mature_verified=stage in MATURE_STAGES
        or (
            stage is None
            and history.first_positive_date is None
            and any(
                _nonnegative(qty) is not None
                and qty > ZERO
                and day <= cutoff - timedelta(days=rules.startup_days - 1)
                for day, qty in stocks.items()
            )
        ),
        prior_wfs_verified=prior_wfs,
        startup_start=history.startup_start,
        startup_valid_days=startup_valid,
        repair_start=repair_start,
        repair_valid_days=repair_valid,
        stockout_previous_stage=history.stockout_previous_stage,
        stockout_recovery_days=recovered,
        unaccepted_long_stockout=observed_recovery is not None
        and observed_recovery >= rules.long_stockout_days,
        manual_locked=history.manual_locked,
        monitor_causes_now=monitor_causes,
        monitor_repair_causes=monitor_repair_causes,
        monitor_recovery_pending=monitor_pending,
    )
    if recovered_start is not None:
        context = replace(
            context,
            current_stage="修复期",
            repair_start=recovered_start,
            repair_valid_days=repair_valid,
            monitor_repair_causes=tuple(
                dict.fromkeys(("stockout", *context.monitor_repair_causes))
            ),
        )
    candidate = evaluate_stage(context, continuity_days, cutoff=cutoff, rules=rules)
    if recovered_start is not None and candidate.stage == "修复期":
        candidate = replace(candidate, reason="HISTORICAL_LONG_STOCKOUT_RECOVERY")
        notes.append(MARKER + recovered_start.isoformat())
    elif (
        historical_recovery is not None
        and stage in {None, "启动期", "上升期", "稳定期", "下滑期", "滞销期"}
        and rules.startup_long_stockout is None
        and first_positive is not None
        and (historical_recovery.low_start - first_positive).days + 1 < rules.startup_days
    ):
        candidate = replace(
            candidate,
            stage=stage,
            reason="STARTUP_LONG_STOCKOUT_POLICY_PENDING",
            ready=False,
            owner_policy_pending=True,
        )
    from app.modules.listing_rule_config.evaluation_rules import ALL_STAGES
    from app.modules.listing_rule_config.sku_lifecycle import FALLBACK

    if (
        not history.archived
        and not history.manual_locked
        and stage not in ALL_STAGES
        and (candidate.stage not in ALL_STAGES or not candidate.ready)
        and not candidate.owner_policy_pending
        and not candidate.inferred_evidence
        and (first_wfs is None or (cutoff - first_wfs).days + 1 < rules.startup_days)
    ):
        # Only a locked first sellable date can exclude the startup fallback.
        # An observed positive stock snapshot must not invent a startup clock.
        if first_wfs is None:
            notes.append(
                "SKU_OPERATING_STARTUP_INHERITED"
                if first_sellable_start(history.sku_operating_since, cutoff=cutoff) is not None
                else FALLBACK
            )
        candidate = replace(
            candidate,
            stage="启动期",
            reason="WAITING_FOR_FIRST_WFS_SELLABLE_DATE" if first_wfs is None else candidate.reason,
            ready=True,
            owner_policy_pending=False,
            inferred_evidence=False,
        )
    if (
        not history.archived
        and not history.manual_locked
        and stage == history.workflow_stage
        and stage in {"测品期", "打品期"}
    ):
        candidate = replace(
            candidate,
            reason=(
                "ACTIVE_NEW_PRODUCT_TESTING"
                if stage == "测品期"
                else "ACTIVE_NEW_PRODUCT_PROMOTION"
            ),
        )
    grade_stage = candidate.stage
    grade = evaluate_grade(
        grade_stage, exact_financial, cutoff=cutoff, rules=rules, turnover=candidate.turnover
    )
    if grade_stage == "启动期" and first_wfs is None and history.startup_start is None:
        grade = replace(
            grade, grade=None, action="pending", reason="FIRST_WFS_SELLABLE_DATE_MISSING"
        )
    if grade.action == "pending" and grade.reason in {
        "FINANCIAL_COVERAGE_INSUFFICIENT",
        "FIRST_WFS_SELLABLE_DATE_MISSING",
    }:
        if first_wfs is None:
            financial_issues.add("GRADE_FIRST_WFS_DATE_UNVERIFIED")
        elif first_wfs > window_start:
            financial_issues.add("GRADE_WINDOW_PRECEDES_FIRST_WFS")
    return EvaluationResult(
        listing_id=listing.id,
        cutoff=cutoff,
        rule_version=rule_version,
        current_stage=listing.lifecycle_status,
        current_grade=listing.product_grade,
        stage_candidate=candidate,
        grade_candidate=grade,
        grade_on_stage=grade_stage,
        effective_days=days,
        missing_sales_dates=tuple(missing),
        ambiguous_sales_dates=tuple(ambiguous),
        inferred_item_sales_dates=assumed,
        financial_issues=tuple(sorted(financial_issues)) if grade.action != "clear" else (),
        startup_valid_days=startup_valid,
        repair_valid_days=repair_valid,
        stockout_observed_days=observed_recovery,
        stockout_candidate_days=recovered,
        first_positive_date=history.first_positive_date,
        first_positive_source=history.first_positive_source,
        notes=tuple(notes),
        archived=history.archived,
        financial_inputs=tuple(exact_financial),
    )


# Existing integration governance only: no new certificate, table or write path.
_SALES_INTERFACE = "saleStatPageList"
_AD_INTERFACE = "walmartAdItemSpList"
_REFUND_INTERFACE = "walmartReturnOrderList"


def _load_sync_failure_rows(session, account: str, start: date, cutoff: date):
    """Read exact dated anomalies and explicitly bounded completed runs once per account/window."""
    from datetime import datetime, time
    from zoneinfo import ZoneInfo

    from sqlalchemy import select

    from app.modules.integration_sync.models import IntegrationSyncAnomaly, IntegrationSyncRun

    la = ZoneInfo("America/Los_Angeles")
    start_at = datetime.combine(start, time.min, tzinfo=la)
    end_at = datetime.combine(cutoff + timedelta(days=1), time.min, tzinfo=la)
    run = IntegrationSyncRun
    anomaly = IntegrationSyncAnomaly
    runs = session.execute(
        select(
            run.interface_key,
            run.status,
            run.window_start,
            run.window_end,
            run.finished_at,
            run.work_items_total,
            run.work_items_succeeded,
            run.work_items_failed,
            run.error_code,
        )
        .where(
            run.provider == "lingxing",
            run.source_account_ref == account,
            run.interface_key.in_((_SALES_INTERFACE, _AD_INTERFACE)),
            run.status.in_(("failed", "succeeded")),
            run.finished_at.is_not(None),
            run.window_start < end_at,
            run.window_end >= start_at,
        )
        .order_by(run.finished_at, run.id)
    ).all()
    anomalies = session.execute(
        select(
            anomaly.interface_key,
            anomaly.business_date,
            anomaly.store_id,
            anomaly.item_id,
            anomaly.msku,
            anomaly.error_code,
        )
        .where(
            anomaly.source_account_ref == account,
            anomaly.business_date.between(start, cutoff),
            anomaly.interface_key.in_((_SALES_INTERFACE, _AD_INTERFACE, _REFUND_INTERFACE)),
            anomaly.status.in_(("pending", "investigating", "fix_pending", "review_pending")),
        )
        .order_by(anomaly.business_date, anomaly.id)
    ).all()
    return tuple(tuple(row) for row in runs), tuple(tuple(row) for row in anomalies)


def known_sync_failure_dates(key: ListingKey, rows, *, start: date, cutoff: date):
    """Return separate sales/finance failure dates; never infer a run's missing window.

    A newer exact successful window supersedes a previous failed window. Open
    item/day anomalies still take precedence. Refund event windows themselves
    are not purchase-day finance windows, so only exact dated refund anomalies
    are considered. This is a negative-evidence guard, not a completeness proof.
    """
    from zoneinfo import ZoneInfo

    la = ZoneInfo("America/Los_Angeles")
    runs, anomalies = rows
    state = {}
    for interface, status, left, right, finished, total, succeeded, failed, error in runs:
        if interface not in {_SALES_INTERFACE, _AD_INTERFACE} or left is None or right is None:
            continue
        if left.tzinfo is None or right.tzinfo is None or finished is None:
            continue
        day = max(start, left.astimezone(la).date())
        last = min(cutoff, right.astimezone(la).date())
        # Only an explicitly completed, successful, full run can clear a failure.
        ok = (
            status == "succeeded" and total > 0 and succeeded == total and failed == 0 and not error
        )
        if status != "failed" and not ok:
            continue
        while day <= last:
            state[(interface, day)] = not ok
            day += timedelta(days=1)
    sales = {
        day for (interface, day), bad in state.items() if bad and interface == _SALES_INTERFACE
    }
    finance = {day for (_, day), bad in state.items() if bad}
    for interface, day, store, item, msku, _error in anomalies:
        if (
            not start <= day <= cutoff
            or store not in (None, "", key.store)
            or item not in (None, "", key.item)
        ):
            continue
        if interface == _SALES_INTERFACE:
            # Item sales aggregate all MSKUs, so a matching item's sales anomaly
            # also affects its quantity even when the anomaly names another MSKU.
            sales.add(day)
            finance.add(day)
        elif interface in {_AD_INTERFACE, _REFUND_INTERFACE} and msku in (None, "", key.msku):
            finance.add(day)
    return frozenset(sales), frozenset(finance)


class WindowTotalsCache:
    """One calculation pass only; never share across sessions or runs."""

    def __init__(self):
        self._windows = {}
        self._sync_windows = {}
        self._stock_gap_windows = {}

    def read(self, start, cutoff, loader):
        key = (start, cutoff)
        if key not in self._windows:
            self._windows[key] = dict(loader(start, cutoff))
        # A consumer cannot mutate shared validation evidence.
        return dict(self._windows[key])

    def read_sync_failures(self, account, start, cutoff, loader):
        key = (account, start, cutoff)
        if key not in self._sync_windows:
            self._sync_windows[key] = (loader, loader(account, start, cutoff))
        return self._sync_windows[key][1]

    def read_stock_gaps(self, account, cutoff, loader):
        key = (account, cutoff)
        if key not in self._stock_gap_windows:
            self._stock_gap_windows[key] = (loader, loader(account, cutoff))
        return self._stock_gap_windows[key][1]

    def assert_unchanged(self, loader):
        for key, (read, expected) in self._stock_gap_windows.items():
            if read(*key) != expected:
                raise RuntimeError("LISTING_STOCK_GAP_EVIDENCE_CHANGED_DURING_PUBLICATION")
        for key, (read, expected) in self._sync_windows.items():
            if read(*key) != expected:
                raise RuntimeError("LISTING_SYNC_FAILURE_EVIDENCE_CHANGED_DURING_PUBLICATION")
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
            load_monitor_observations,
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
            from app.modules.listing_rule_config.batch_read_evidence import (
                read_archive_scalar,
                read_listing_scalar,
                read_rule_scalar,
            )

            listing = read_listing_scalar(
                self.session,
                listing_id=listing_id,
                account_refs=account_refs,
                loader=lambda: self.session.scalar(
                    select(ListingManagementCurrentMart).where(
                        ListingManagementCurrentMart.id == listing_id,
                        ListingManagementCurrentMart.source_account_ref.in_(account_refs),
                    )
                ),
            )
            if listing is None:
                raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
            if rule_version == 0:
                config = ListingGradeRuleConfig()
            else:
                row = read_rule_scalar(
                    self.session,
                    version=rule_version,
                    loader=lambda: self.session.scalar(
                        select(ListingGradeRuleVersion).where(
                            ListingGradeRuleVersion.version == rule_version
                        )
                    ),
                )
                if row is None:
                    raise ValueError("RULE_VERSION_NOT_FOUND")
                config = ListingGradeRuleConfig.model_validate(row.config_json)
            key = ListingKey.from_row(listing)
            archive_state = read_archive_scalar(
                self.session,
                listing,
                lambda: self.session.scalar(
                    select(ListingArchiveState).where(ListingArchiveState.listing_id == listing.id)
                ),
            )
            archived = bool(archive_state is not None and archive_state.is_archived)
            if archived:
                # Archive is a business fact; broken inventory or finance cannot block it.
                return evaluate_rows(
                    listing=listing,
                    stock_rows=(),
                    sales_rows=(),
                    all_stores_ad_totals={},
                    cutoff=cutoff,
                    config=config,
                    rule_version=rule_version,
                    history=HistoryEvidence(archived=True),
                )
            archive_restored = bool(
                archive_state is not None
                and not archive_state.is_archived
                and archive_state.restored_at is not None
            )
            manual_locked = _manual_override_exists(self.session, listing)
            workflow_stage = workflow_status = None
            sku_operating_since = None
            workflow_verified_absent = False
            if (
                not archived
                and not manual_locked
                and (listing.lifecycle_status not in {"清货期", "已归档"} or archive_restored)
            ):
                from app.modules.listing_rule_config.new_product_workflow import (
                    ListingNewProductEvidenceService,
                )

                evidence = ListingNewProductEvidenceService(self.session).read_for_listing(
                    listing, account_refs=account_refs
                )
                workflow_stage, workflow_status = evidence.active_stage, evidence.active_status
                sku_operating_since = evidence.sku_operating_since
                workflow_verified_absent = (
                    evidence.event is None
                    and evidence.active_stage is None
                    and evidence.reason in {"", "NO_CONFIRMED_DECISION"}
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
                if (
                    listing.lifecycle_status in {None, "启动期"}
                    or (
                        workflow_verified_absent
                        and not manual_locked
                        and listing.lifecycle_status in {"测品期", "打品期"}
                    )
                    or archive_restored
                    or previous == "启动期"
                )
                else None,
                first_positive_date=first_date,
                first_positive_source=first_source,
                stockout_previous_stage=previous,
                stockout_entered_at=stockout_at,
                repair_entered_at=repair_at,
                repair_reasons=repair_reasons,
                manual_locked=manual_locked,
                archived=archived,
                archive_restored=archive_restored,
                workflow_stage=workflow_stage,
                workflow_status=workflow_status,
                sku_operating_since=sku_operating_since,
                workflow_verified_absent=workflow_verified_absent,
            )
            stock_model = WalmartListingInventoryDailyFact
            # Full existing history for a SINGLE Item, not a full-store scan.
            from app.modules.listing_rule_config.batch_read_evidence import read_history_rows

            stock_rows = read_history_rows(
                self.session,
                model=stock_model,
                key=(key.account, key.store, key.item),
                day_col=stock_model.snapshot_date_la,
                start=None,
                cutoff=cutoff,
                fallback=lambda: list(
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
                ),
            )
            if stock_rows:
                from app.modules.listing_rule_config.stock_gap_evidence import load_gap_evidence

                def load_gaps(account, end):
                    return load_gap_evidence(self.session, account, end)

                gap_evidence = (
                    load_gaps(key.account, cutoff)
                    if self.window_totals is None
                    else self.window_totals.read_stock_gaps(key.account, cutoff, load_gaps)
                )
                history = replace(
                    history,
                    stock_gap_dates=gap_evidence.missing_days,
                    stock_gap_veto_dates=gap_evidence.veto_days(key.store, key.msku),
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
            sales_rows = read_history_rows(
                self.session,
                model=sales_model,
                key=(key.account, key.store, key.item),
                day_col=sales_model.business_date_la,
                start=start,
                cutoff=cutoff,
                fallback=lambda: list(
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
                ),
            )
            window_start = cutoff - timedelta(days=rules.medium_days - 1)

            def load_totals(start, end):
                return _all_stores_day_ad_spend_totals(self.session, start, end)

            totals = (
                load_totals(window_start, cutoff)
                if self.window_totals is None
                else self.window_totals.read(window_start, cutoff, load_totals)
            )
            calculation_start = cutoff - timedelta(days=max(30, rules.medium_days) - 1)

            def load_failures(account, start, end):
                return _load_sync_failure_rows(self.session, account, start, end)

            sync_rows = (
                load_failures(key.account, calculation_start, cutoff)
                if self.window_totals is None
                else self.window_totals.read_sync_failures(
                    key.account, calculation_start, cutoff, load_failures
                )
            )
            sales_failed, finance_failed = known_sync_failure_dates(
                key, sync_rows, start=calculation_start, cutoff=cutoff
            )
            monitor_observations = {}
            if not archived and listing.lifecycle_status not in {
                "测品期",
                "打品期",
                "清货期",
                "已归档",
            }:
                inv = config.inventory_repair
                lookback = max(
                    inv.strike_price_abnormal_days,
                    inv.buybox_abnormal_days,
                    inv.abnormal_recovery_days,
                )
                monitor_start = min(cutoff, repair_at or cutoff) - timedelta(
                    days=lookback + (rules.repair_days - 1 if repair_at is None else 0)
                )
                monitor_observations = load_monitor_observations(
                    self.session, listing, start=monitor_start, cutoff=cutoff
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
                monitor_observations=monitor_observations,
                sales_sync_failed_dates=sales_failed,
                finance_sync_failed_dates=finance_failed,
            )
