from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.modules.listing_rule_config.evaluation import rating_cutoff_la
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CFG = ListingGradeRuleConfig()
CUTOFF = date(2026, 10, 23)


def _day(n: int) -> date:
    return CUTOFF - timedelta(days=n)


def test_new_listing_never_classed_stockout_without_prior_effective_stock() -> None:
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    result = _canonical_stage(LifecycleInput("启动期", startup_start=_day(9)), [0] * 10)
    assert result.stage == "启动期"


def test_stockout_after_verified_stock() -> None:
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    result = _canonical_stage(LifecycleInput("稳定期", prior_wfs_verified=True), [0] * 7)
    assert result.stage == "断货期"


def test_unknown_sales_and_missing_stock_do_not_invent_a_transition() -> None:
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    result = _canonical_stage(LifecycleInput("稳定期", prior_wfs_verified=True), [None] + [0] * 7)
    assert result.stage == "稳定期" and not result.ready


def test_la_t_minus_two_in_summer_and_winter() -> None:
    assert rating_cutoff_la(
        datetime(2026, 10, 25, 22, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    ) == date(2026, 10, 23)
    assert rating_cutoff_la(
        datetime(2026, 12, 25, 22, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    ) == date(2026, 12, 23)


def test_short_stockout_recovers_previous_stage_without_sales_trend() -> None:
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    ctx = LifecycleInput("断货期", stockout_previous_stage="稳定期", stockout_recovery_days=7)
    result = _canonical_stage(ctx, [20] + [0] * 7)
    assert result.stage == "稳定期" and result.ready


def test_short_stockout_without_previous_stage_stays_blocked() -> None:
    from app.modules.listing_rule_config.evaluation_rules import LifecycleInput

    result = _canonical_stage(LifecycleInput("断货期", stockout_recovery_days=7), [20] + [0] * 7)
    assert result.stage == "断货期" and not result.ready


def _canonical_finance(sales, profit, verified=True, offsets=range(14)):
    from app.modules.listing_rule_config.evaluation_rules import FinancialInput

    return [FinancialInput(_day(i), Decimal(sales), Decimal(profit), verified) for i in offsets]


def test_grade_never_counts_unconfirmed_ads_as_zero() -> None:
    from app.modules.listing_rule_config.evaluation_rules import Rules, evaluate_grade

    result = evaluate_grade(
        "稳定期", _canonical_finance(100, 15, False), cutoff=CUTOFF, rules=Rules()
    )
    assert result.action == "pending" and result.medium_valid == 0


def test_grade_requires_complete_natural_day_windows() -> None:
    from app.modules.listing_rule_config.evaluation_rules import Rules, evaluate_grade

    result = evaluate_grade(
        "启动期", _canonical_finance(100, 15, offsets=range(8, 14)), cutoff=CUTOFF, rules=Rules()
    )
    assert result.action == "pending" and result.short_valid == 0


def test_grade_exact_boundary_and_nonzero_denominator() -> None:
    from app.modules.listing_rule_config.evaluation_rules import Rules, evaluate_grade

    result = evaluate_grade("稳定期", _canonical_finance(100, 15), cutoff=CUTOFF, rules=Rules())
    assert result.grade == "B" and result.weighted_margin == Decimal(15)


def test_zero_sales_losses_generate_special_d() -> None:
    from app.modules.listing_rule_config.evaluation_rules import Rules, evaluate_grade

    result = evaluate_grade("稳定期", _canonical_finance(0, -4), cutoff=CUTOFF, rules=Rules())
    assert result.grade == "D" and result.weighted_margin is None


def test_clearance_excluded_even_if_profitable() -> None:
    from app.modules.listing_rule_config.evaluation_rules import Rules, evaluate_grade

    result = evaluate_grade("清货期", _canonical_finance(100, 30), cutoff=CUTOFF, rules=Rules())
    assert result.grade is None and result.action == "clear"


def test_canonical_grade_scenarios() -> None:
    from app.modules.listing_rule_config.evaluation_rules import Rules, evaluate_grade

    for sales, profit, verified, stage, expected, action, margin in (
        (100, 20, True, "启动期", "A", "publish", 20),
        (100, 12, True, "启动期", "B", "publish", 12),
        (100, 7, True, "启动期", "C", "publish", 7),
        (100, 2, True, "启动期", "D", "publish", 2),
        (0, -5, True, "启动期", "D", "publish", None),
        (100, 20, False, "启动期", None, "pending", None),
        (100, 20, True, "清货期", None, "clear", None),
    ):
        result = evaluate_grade(
            stage,
            _canonical_finance(sales, profit, verified),
            cutoff=CUTOFF,
            rules=Rules(),
        )
        assert (result.grade, result.action) == (expected, action)
        assert result.weighted_margin == (Decimal(margin) if margin is not None else None)
        if not verified:
            assert (result.short_valid, result.medium_valid) == (0, 0)
        elif action == "publish":
            assert (result.short_valid, result.medium_valid) == (7, 14)
            if sales == 0:
                assert result.short_profit == Decimal(-35)


def _canonical_stage(context, quantities):
    from app.modules.listing_rule_config.evaluation_rules import EffectiveDay, Rules, evaluate_stage

    days = tuple(
        EffectiveDay(
            _day(i),
            None if q is None else Decimal(q),
            None if q is None else Decimal(q),
            None,
            "observed",
        )
        for i, q in enumerate(quantities)
    )
    return evaluate_stage(context, days, cutoff=CUTOFF, rules=Rules())
