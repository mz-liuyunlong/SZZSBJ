from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from app.modules.listing_rule_config.evaluation_rules import (
    EffectiveDay,
    LifecycleInput,
    Rules,
    evaluate_stage,
)
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.sku_progress_membership import apply_progress_membership
from app.modules.listing_rule_config.stock_gap_evidence import (
    GAP_SOURCE,
    GapEvidence,
    bridge_low_stock_gaps,
)

KEY = ("primary", "store", "item")
START = date(2026, 12, 1)
SKU = "YC01713"


def member(decision, members=frozenset({("primary", SKU)})):
    return apply_progress_membership(
        decision, sku=SKU, member_accounts={"primary"}, membership=members
    )


def test_unregistered_current_new_product_is_testing():
    result = member(DecisionEvidence(KEY, None, reason="NO_CONFIRMED_DECISION"))
    assert result.active_stage == "测品期"
    assert result.active_status == "新品管理推进中"


def test_existing_promotion_and_terminal_outcomes_preserved():
    for original in (
        DecisionEvidence(KEY, None, active_stage="打品期"),
        DecisionEvidence(KEY, "testing_pass"),
        DecisionEvidence(KEY, "testing_fail"),
        DecisionEvidence(KEY, "promotion_pass"),
        DecisionEvidence(KEY, "promotion_fail"),
        DecisionEvidence(KEY, "infringement"),
        DecisionEvidence(KEY, None, reason="SKU_TERMINAL_DECISION_CONFLICT"),
    ):
        assert member(original) == original


def test_wrong_account_or_missing_membership_does_not_initialize_testing():
    original = DecisionEvidence(KEY, None, reason="NO_CONFIRMED_DECISION")
    assert member(original, frozenset({("other", SKU)})) == original
    assert member(original, frozenset()) == original


def series(values):
    return tuple(
        EffectiveDay(
            START + timedelta(days=i),
            None if qty is None else Decimal(qty),
            None if qty is None else Decimal(qty),
            Decimal(0),
            "unknown" if qty is None else "observed",
            note="WFS_ONLY_SALES_NOT_VERIFIED" if qty is None else "",
        )
        for i, qty in enumerate(values)
    )


def bridge(days, *, missing=None, veto=(), first=START):
    return bridge_low_stock_gaps(
        days,
        low=5,
        missing_days=frozenset(row.day for row in days if row.observed_stock is None)
        if missing is None
        else frozenset(missing),
        veto_days=frozenset(veto),
        first_positive=first,
    )


def test_two_days_bridge_and_real_inventory_is_unchanged():
    days = series([20, 0, 0, None, None, 0, 0, 0])
    view, inferred = bridge(days)
    assert inferred == (days[3].day, days[4].day)
    assert all(view[i].source == GAP_SOURCE for i in (3, 4))
    assert all(days[i].effective_stock is None for i in (3, 4))
    assert all(view[i].observed_stock is None for i in (3, 4))
    result = evaluate_stage(
        LifecycleInput("稳定期", mature_verified=True, prior_wfs_verified=True),
        view,
        cutoff=days[-1].day,
        rules=Rules(),
    )
    assert result.stage == "断货期" and result.ready and result.low_streak == 7


def test_partial_item_gap_not_treated_as_account_outage():
    days = series([20, 0, None, 0])
    assert bridge(days, missing=())[1] == ()


def test_no_bridge_without_prior_positive_stock():
    days = series([0, None, 0])
    assert bridge(days, first=None)[1] == ()
    assert bridge(days, first=days[-1].day)[1] == ()


def test_no_bridge_with_healthy_boundary_or_positive_open_gap():
    for values in ([20, 0, None, 10], [20, 2, None], [None, 0, 0]):
        assert bridge(series(values))[1] == ()


def test_long_gap_and_open_zero_stock_tail():
    for values in ([20, 0, None, None, None, 0, 0, 0], [20, 0] + [None] * 6):
        days = series(values)
        view, inferred = bridge(days)
        assert inferred == tuple(row.day for row in days if row.observed_stock is None)
        result = evaluate_stage(
            LifecycleInput("稳定期", mature_verified=True, prior_wfs_verified=True),
            view,
            cutoff=days[-1].day,
            rules=Rules(),
        )
        assert result.stage == "断货期" and result.ready and result.low_streak == 7
        assert all(row.observed_stock is None for row in view if row.day in inferred)


def test_long_or_open_gap_requires_known_zero_sales_and_no_veto():
    for values in ([20, 0, None, None, None, 0], [20, 0, None, None]):
        days = list(series(values))
        assert bridge(days, veto=(days[2].day,))[1] == ()
        for quantity in (None, Decimal(1)):
            changed = days.copy()
            changed[2] = replace(changed[2], sales_qty=quantity)
            assert bridge(changed)[1] == ()


def test_dated_movement_blocks_bridge():
    days = series([20, 0, None, None, 0])
    assert bridge(days, veto=(days[2].day,))[1] == ()
    assert bridge(days, veto=(days[4].day,))[1] == ()


def test_invalid_or_unverified_observation_is_not_overwritten():
    days = list(series([20, 0, None, 0]))
    days[2] = replace(days[2], source="conflict")
    assert bridge(days)[1] == ()


def test_long_recovery_uses_continuity_without_changing_actual_stock():
    from types import SimpleNamespace

    from app.modules.listing_rule_config.lifecycle_history import stockout_recovery_days
    from app.modules.listing_rule_config.schemas import InventoryRepairRuleConfig

    days = series([20] + [0] * 11 + [None, None] + [0] * 12 + [20])
    view, inferred = bridge(days)
    assert len(inferred) == 2
    duration = stockout_recovery_days(
        [SimpleNamespace(day=r.day, wfs_qty=r.effective_stock) for r in view],
        cutoff=days[-1].day,
        entered_at=days[7].day,
        rule=InventoryRepairRuleConfig(),
    )
    assert duration == 25
    assert all(r.observed_stock is None for r in view if r.day in inferred)


def test_workflow_and_archive_still_override_stockout():
    days = series([20, 0, 0, None, None, 0, 0, 0])
    view, _ = bridge(days)
    for stage in ("测品期", "打品期", "清货期", "已归档"):
        result = evaluate_stage(
            LifecycleInput(stage, prior_wfs_verified=True),
            view,
            cutoff=days[-1].day,
            rules=Rules(),
        )
        assert result.stage == stage


def test_veto_is_exact_store_msku_and_date():
    evidence = GapEvidence(frozenset({START}), frozenset({("store", "sku", START)}))
    assert evidence.veto_days("store", "sku") == frozenset({START})
    assert not evidence.veto_days("other", "sku")
    assert not evidence.veto_days("store", "other")
    assert evidence.veto_days("store", None) == frozenset({START})
