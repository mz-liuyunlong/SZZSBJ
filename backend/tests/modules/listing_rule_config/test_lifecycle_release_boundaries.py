"""Regression coverage for configured lifecycle windows and repair recovery."""

from datetime import date, timedelta
from decimal import Decimal

from app.modules.listing_rule_config.automation import (
    _repair_reasons_from_history,
    _repair_stock_days,
    lifecycle_history_start,
)
from app.modules.listing_rule_config.evaluation import BusinessDay, lifecycle_listing
from app.modules.listing_rule_config.lifecycle_history import (
    REPAIR_RESUME_PREFIX,
    monitor_repair_reasons_since,
    stockout_recovery_days,
)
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
    start = lifecycle_history_start(CUTOFF, config, repair_entered_at=entered)
    assert start == entered - timedelta(days=25)
    days = [BusinessDay(entered + timedelta(days=i), Decimal("6"), Decimal("0")) for i in range(16)]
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
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, True, True) for i in range(26)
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
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, False, None) for i in range(7)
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
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, True, True) for i in range(26)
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
        BusinessDay(CUTOFF - timedelta(days=i), Decimal("10"), None, False, False) for i in range(7)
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


def _stock_days(quantities: list[int | None]) -> list[BusinessDay]:
    start = CUTOFF - timedelta(days=len(quantities) - 1)
    return [
        BusinessDay(start + timedelta(days=i), None if qty is None else Decimal(qty), None)
        for i, qty in enumerate(quantities)
    ]


def test_stockout_recovery_on_later_day_uses_the_recorded_episode():
    rule = InventoryRepairRuleConfig()
    entered = CUTOFF - timedelta(days=4)
    days = _stock_days([10] + [0] * 7 + [12] * 4)
    assert stockout_recovery_days(days, cutoff=CUTOFF, entered_at=entered, rule=rule) == 7
    start = lifecycle_history_start(CUTOFF, ListingGradeRuleConfig(), stockout_entered_at=entered)
    assert start == entered - timedelta(days=26)


def test_long_recovery_does_not_require_a_guessed_previous_stage():
    rule = InventoryRepairRuleConfig()
    days = _stock_days([0] * 26 + [12] * 4)
    duration = stockout_recovery_days(
        days, cutoff=CUTOFF, entered_at=CUTOFF - timedelta(days=5), rule=rule
    )
    assert duration == 26
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="断货期",
        days=days,
        first_effective_stock=True,
        stockout_days_before_recovery=duration,
        stockout_previous_stage=None,
        config=ListingGradeRuleConfig(),
    )
    assert result.stage == "修复期"
    assert result.evidence_complete


def test_missing_boundary_cannot_prove_short_stockout():
    rule = InventoryRepairRuleConfig()
    entered = CUTOFF - timedelta(days=5)
    for quantities in ([0] * 7 + [12] * 4, [10] + [0] * 7 + [None] + [12] * 4):
        days = _stock_days(quantities)
        assert stockout_recovery_days(days, cutoff=CUTOFF, entered_at=entered, rule=rule) is None


def test_short_interruption_preserves_original_repair_causes():
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="断货期",
        days=_stock_days([10] + [0] * 7 + [12] * 4),
        first_effective_stock=True,
        stockout_days_before_recovery=7,
        stockout_previous_stage="修复期",
        repair_reasons=("buybox_abnormal", "strike_price_abnormal"),
        config=ListingGradeRuleConfig(),
    )
    assert result.stage == "修复期"
    assert result.reason.startswith(REPAIR_RESUME_PREFIX)
    assert _repair_reasons_from_history(result.reason) == (
        "strike_price_abnormal",
        "buybox_abnormal",
    )


def test_repair_cause_survives_a_later_incomplete_recovery():
    rule = InventoryRepairRuleConfig()
    start = CUTOFF - timedelta(days=29)
    days = [
        BusinessDay(start + timedelta(days=i), Decimal("10"), None, False, i < 26)
        for i in range(30)
    ]
    reasons = monitor_repair_reasons_since(
        days, entered_at=start + timedelta(days=1), cutoff=CUTOFF, rule=rule
    )
    assert reasons == ("buybox_abnormal",)
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="修复期",
        days=days,
        first_effective_stock=True,
        repair_reasons=("strike_price_abnormal", *reasons),
        config=ListingGradeRuleConfig(),
    )
    assert result.stage == "修复期"
    assert not result.evidence_complete


def test_monitor_history_gap_does_not_prove_a_new_cause():
    rule = InventoryRepairRuleConfig()
    start = CUTOFF - timedelta(days=29)
    days = [
        BusinessDay(start + timedelta(days=i), Decimal("10"), None, False, True)
        for i in range(30)
        if i != 15
    ]
    assert not monitor_repair_reasons_since(days, entered_at=start, cutoff=CUTOFF, rule=rule)


def test_unaccepted_long_stockout_survives_later_short_recovery():
    rule = InventoryRepairRuleConfig()
    days = _stock_days([10] + [0] * 30 + [12] * 3 + [0] * 7 + [12] * 2)
    duration = stockout_recovery_days(days, cutoff=CUTOFF, entered_at=days[7].day, rule=rule)
    assert duration == 30
    result = lifecycle_listing(
        cutoff=CUTOFF,
        previous_stage="断货期",
        days=days,
        first_effective_stock=True,
        stockout_days_before_recovery=duration,
        stockout_previous_stage="稳定期",
        config=ListingGradeRuleConfig(),
    )
    assert result.stage == "修复期"
    assert result.evidence_complete


def test_unaccepted_long_stockout_survives_later_ambiguous_recovery():
    rule = InventoryRepairRuleConfig()
    days = _stock_days([10] + [0] * 30 + [12] * 3 + [None] + [0] * 7 + [12])
    duration = stockout_recovery_days(days, cutoff=CUTOFF, entered_at=days[7].day, rule=rule)
    assert duration == 30


def test_separate_short_stockouts_are_not_added_to_make_a_long_one():
    rule = InventoryRepairRuleConfig()
    days = _stock_days([10] + [0] * 20 + [12] + [0] * 7 + [12])
    duration = stockout_recovery_days(days, cutoff=CUTOFF, entered_at=days[7].day, rule=rule)
    assert duration == 7


def test_long_stockout_before_current_episode_is_not_reused():
    rule = InventoryRepairRuleConfig()
    days = _stock_days([10] + [0] * 30 + [12] * 3 + [0] * 7 + [12])
    duration = stockout_recovery_days(days, cutoff=CUTOFF, entered_at=days[-2].day, rule=rule)
    assert duration == 7
