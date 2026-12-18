from datetime import UTC, datetime

import pytest

from app.modules.listing_rule_config.clearance_workflow import (
    build_exit_plan,
    configured_forced_methods,
    forced_methods,
)
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

KEY = ("primary", "store", "item")


@pytest.mark.parametrize(
    "raw", [{}, {"v3": None}, {"v3": {}}, {"v3": {"forced_clearance_methods": []}}]
)
def test_legacy_configuration_defaults_to_discount(raw):
    config = ListingGradeRuleConfig.model_validate(raw)
    assert configured_forced_methods(config.v3) == ("降价",)


@pytest.mark.parametrize("methods", [["广告清货"], ["降价", "广告清货"], ["降价"]])
def test_explicit_method_preserved(methods):
    config = ListingGradeRuleConfig.model_validate({"v3": {"forced_clearance_methods": methods}})
    assert configured_forced_methods(config.v3) == tuple(methods)
    assert forced_methods("infringement", tuple(methods)) == ("降价",)


@pytest.mark.parametrize("event", ["testing_fail", "promotion_fail"])
@pytest.mark.parametrize(
    "stock,inbound,action,reason",
    [
        (18, None, "create_approve", "CONFIRMED_FORCED_EXIT"),
        (0, 0, "archive", "ACTUAL_STOCK_ZERO"),
        (0, 3, "pending", "INBOUND_STOCK_REQUIRES_RECONCILIATION"),
        (None, None, "pending", "ACTUAL_STOCK_UNKNOWN"),
    ],
)
def test_discount_default_keeps_stock_guards(event, stock, inbound, action, reason):
    decision = DecisionEvidence(KEY, event, "verified-event", datetime.now(UTC))
    plan = build_exit_plan(
        key=KEY,
        decision=decision,
        provider_tags=[],
        tags_confirmed=True,
        actual_stock=stock,
        inbound_stock=inbound,
        archived=False,
        methods=configured_forced_methods(None),
    )
    assert (plan.action, plan.reason) == (action, reason)
