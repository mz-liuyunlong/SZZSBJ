"""Regression coverage for configured lifecycle windows and repair recovery."""

from datetime import date, timedelta
from decimal import Decimal

from app.modules.listing_rule_config.automation import lifecycle_history_start
from app.modules.listing_rule_config.evaluation import BusinessDay
from app.modules.listing_rule_config.lifecycle_history import (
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


def test_repair_clock_uses_calendar_dates_not_valid_stock_days():
    from app.modules.listing_rule_config.evaluation_rules import calendar_days

    entered = CUTOFF - timedelta(days=70)
    assert lifecycle_history_start(
        CUTOFF, ListingGradeRuleConfig(), repair_entered_at=entered
    ) == entered - timedelta(days=25)
    assert calendar_days(entered, cutoff=CUTOFF) == 71


def test_simultaneous_monitor_repairs_are_recorded_and_both_must_recover():
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    causes = ("strike_price_abnormal", "buybox_abnormal")
    entered = _stage(LifecycleInput("稳定期", monitor_causes_now=causes))
    assert entered.stage == "修复期" and entered.repair_causes == causes
    partial = _stage(
        LifecycleInput(
            "修复期",
            repair_start=CUTOFF - timedelta(days=20),
            monitor_repair_causes=causes,
            monitor_recovery_pending=(causes[1],),
        )
    )
    assert partial.stage == "修复期" and not partial.ready


def test_long_stockout_recovery_preserves_simultaneous_monitor_causes():
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    causes = ("strike_price_abnormal", "buybox_abnormal")
    result = _stage(
        LifecycleInput(
            "断货期",
            stockout_previous_stage="稳定期",
            stockout_recovery_days=26,
            monitor_causes_now=causes,
        )
    )
    assert result.stage == "修复期" and set(result.repair_causes) == {"stockout", *causes}


def test_repair_without_known_sales_does_not_invent_startup():
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    result = _stage(
        LifecycleInput(
            "修复期",
            repair_start=CUTOFF - timedelta(days=20),
            monitor_repair_causes=("strike_price_abnormal", "buybox_abnormal"),
        )
    )
    assert result.stage == "修复期" and not result.ready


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
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    days = _stock_days([0] * 26 + [12] * 4)
    duration = stockout_recovery_days(
        days, cutoff=CUTOFF, entered_at=CUTOFF - timedelta(days=5), rule=InventoryRepairRuleConfig()
    )
    assert duration == 26
    result = _stage(LifecycleInput("断货期", stockout_recovery_days=duration))
    assert result.stage == "修复期" and result.ready


def test_missing_boundary_cannot_prove_short_stockout():
    rule = InventoryRepairRuleConfig()
    entered = CUTOFF - timedelta(days=5)
    for quantities in ([0] * 7 + [12] * 4, [10] + [0] * 7 + [None] * 18 + [12] * 4):
        days = _stock_days(quantities)
        assert stockout_recovery_days(days, cutoff=CUTOFF, entered_at=entered, rule=rule) is None


def test_bounded_short_recovery_with_missing_left_boundary():
    days = _stock_days([10, None] + [0] * 7 + [12] * 4)
    assert (
        stockout_recovery_days(
            days, cutoff=CUTOFF, entered_at=days[8].day, rule=InventoryRepairRuleConfig()
        )
        == 7
    )


def test_short_interruption_preserves_original_repair_causes():
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    causes = ("buybox_abnormal", "strike_price_abnormal")
    result = _stage(
        LifecycleInput(
            "断货期",
            stockout_previous_stage="修复期",
            stockout_recovery_days=7,
            monitor_repair_causes=causes,
        )
    )
    assert result.stage == "修复期" and result.reason == "SHORT_STOCKOUT_RECOVERY"
    assert set(result.repair_causes) == set(causes)


def test_repair_cause_survives_a_later_incomplete_recovery():
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    rule = InventoryRepairRuleConfig()
    start = CUTOFF - timedelta(days=29)
    days = [
        BusinessDay(start + timedelta(days=i), Decimal(10), None, False, i < 26) for i in range(30)
    ]
    reasons = monitor_repair_reasons_since(
        days, entered_at=start + timedelta(days=1), cutoff=CUTOFF, rule=rule
    )
    assert reasons == ("buybox_abnormal",)
    result = _stage(
        LifecycleInput(
            "修复期",
            repair_start=start,
            monitor_repair_causes=("strike_price_abnormal", *reasons),
            monitor_recovery_pending=reasons,
        )
    )
    assert result.stage == "修复期" and not result.ready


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
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    days = _stock_days([10] + [0] * 30 + [12] * 3 + [0] * 7 + [12] * 2)
    duration = stockout_recovery_days(
        days, cutoff=CUTOFF, entered_at=days[7].day, rule=InventoryRepairRuleConfig()
    )
    assert duration == 30
    result = _stage(
        LifecycleInput("断货期", stockout_previous_stage="稳定期", stockout_recovery_days=duration)
    )
    assert result.stage == "修复期" and result.ready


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


def _stage(context):
    from app.modules.listing_rule_config.evaluation_rules import EffectiveDay, Rules, evaluate_stage

    return evaluate_stage(
        context,
        (EffectiveDay(CUTOFF, Decimal(12), Decimal(12), None, "observed"),),
        cutoff=CUTOFF,
        rules=Rules(),
    )


def test_historical_combined_repair_reasons_still_read():
    from app.modules.listing_rule_config.automation import _repair_reasons_from_history

    assert _repair_reasons_from_history("断货、划线价、购物车") == (
        "stockout",
        "strike_price_abnormal",
        "buybox_abnormal",
    )
