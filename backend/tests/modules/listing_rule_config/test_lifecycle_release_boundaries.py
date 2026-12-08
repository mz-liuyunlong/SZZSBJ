"""Regression coverage for configured lifecycle windows and repair recovery."""

from datetime import date, timedelta
from decimal import Decimal

from app.modules.listing_rule_config.automation import (
    _repair_reasons_from_history,
    _repair_stock_days,
    lifecycle_history_start,
)
from app.modules.listing_rule_config.evaluation import BusinessDay, lifecycle_listing
from app.modules.listing_rule_config.schemas import (
    InventoryRepairRuleConfig,
    ListingGradeRuleConfig,
)

CUTOFF = date(2026, 12, 6)


def test_history_window_covers_all_configured_thresholds():
    rule = InventoryRepairRuleConfig(
        stockout_consecutive_days=40,
        long_stockout_days=60,
        strike_price_abnormal_days=90,
        buybox_abnormal_days=100,
    )
    config = ListingGradeRuleConfig(inventory_repair=rule)
    assert lifecycle_history_start(CUTOFF, config) == CUTOFF - timedelta(days=100)


def test_stockout_recovery_reads_the_day_before_the_long_threshold():
    config = ListingGradeRuleConfig(
        inventory_repair=InventoryRepairRuleConfig(long_stockout_days=60)
    )
    assert lifecycle_history_start(CUTOFF, config) == CUTOFF - timedelta(days=61)


def test_cumulative_stock_repair_does_not_discard_old_valid_days():
    entered = CUTOFF - timedelta(days=70)
    config = ListingGradeRuleConfig()
    assert lifecycle_history_start(CUTOFF, config, repair_entered_at=entered) == entered
    days = [
        BusinessDay(entered + timedelta(days=i), Decimal("6"), Decimal("0"))
        for i in range(16)
    ]
    days.extend(
        [
            BusinessDay(CUTOFF, Decimal("6"), None),
            BusinessDay(CUTOFF - timedelta(days=1), Decimal("5"), Decimal("0")),
        ]
    )
    assert _repair_stock_days(days, entered, 5) == 15


def test_simultaneous_monitor_repairs_are_recorded_and_both_must_recover():
    config = ListingGradeRuleConfig()
    abnormal_days = [
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, True, True)
        for i in range(26)
    ]
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="稳定期",
        days=abnormal_days,
        first_effective_stock=True,
        config=config,
    )
    assert result.stage == "修复期"
    reasons = _repair_reasons_from_history(result.reason)
    assert reasons == ("strike_price_abnormal", "buybox_abnormal")
    partially_recovered = [
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, False, None)
        for i in range(7)
    ]
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="修复期",
        days=partially_recovered,
        first_effective_stock=True,
        config=config,
        repair_reasons=reasons,
    )
    assert result.stage == "修复期"


def test_long_stockout_recovery_preserves_simultaneous_monitor_causes():
    config = ListingGradeRuleConfig()
    days = [
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, True, True)
        for i in range(26)
    ]
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="断货期",
        days=days,
        first_effective_stock=True,
        config=config,
        stockout_previous_stage="稳定期",
        stockout_days_before_recovery=26,
    )
    assert result.stage == "修复期"
    assert _repair_reasons_from_history(result.reason) == (
        "stockout",
        "strike_price_abnormal",
        "buybox_abnormal",
    )


def test_verified_repair_can_exit_without_a_complete_sales_trend():
    days = [
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, False, False)
        for i in range(7)
    ]
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="修复期",
        days=days,
        first_effective_stock=True,
        config=ListingGradeRuleConfig(),
        repair_reasons=("strike_price_abnormal", "buybox_abnormal"),
    )
    assert result.stage == "启动期"
    assert result.evidence_complete
