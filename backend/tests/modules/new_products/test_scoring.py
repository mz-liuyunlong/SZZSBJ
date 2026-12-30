"""Pure business rules tests; synthetic facts are never exposed as operational data."""

from copy import deepcopy
from decimal import Decimal

from app.modules.new_products.risk_conditions import default_risk_rules
from app.modules.new_products.rules import DEFAULT_PARAMETERS, DEFAULT_WEIGHTS, validate
from app.modules.new_products.scoring import evaluate


def config():
    return {
        "weights": deepcopy(DEFAULT_WEIGHTS),
        "confirmedScoring": deepcopy(DEFAULT_PARAMETERS),
        "gradeBands": {
            "S": [9, 10],
            "A": [8, 8.99],
            "B": [7, 7.99],
            "C": [6, 6.99],
            "D": [0, 5.99],
        },
        "quantities": {
            "S": [400, 600],
            "A": [300, 500],
            "B": [200, 400],
            "C": [150, 250],
            "D": [0, 0],
            "Pass": [0, 0],
        },
        "scoreCriteria": {"market": [""] * 5},
        "penalties": [],
        "vetoes": [],
        "riskConditions": default_risk_rules(),
    }


def facts():
    return {
        "market_score": 7,
        "first_order_day": 3,
        "elapsed_days": 14,
        "effective_orders_14d": 20,
        "valid_orders_14d": 20,
        "valid_units_14d": 20,
        "trust_order_units_ratio_pct": Decimal("100"),
        "ad_status": "active",
        "ad_spend_usd": Decimal("20"),
        "ad_clicks": 20,
        "ad_orders": 1,
        "ad_revenue_usd": Decimal("20") / Decimal(".29"),
        "roi": Decimal("1"),
        "gross_margin_pct": Decimal("17.5"),
    }


def test_confirmed_parameters_are_valid():
    assert validate("performance", config())


def test_confirmed_thresholds_and_weighted_scores():
    r = evaluate(facts(), config(), 1)
    assert r["dimensions"]["speed"] == "10"
    assert Decimal(r["dimensions"]["ad"]).quantize(Decimal(".01")) == Decimal("6.95")
    assert Decimal(r["dimensions"]["profit"]) == Decimal("5.00")
    assert r["dimensions"]["trust"] == "10"
    assert r["total"] is not None


def test_no_ad_is_not_implied_by_missing_ad_data():
    f = facts()
    f.update(
        ad_status="unknown", ad_spend_usd=None, ad_orders=None, ad_clicks=None, ad_revenue_usd=None
    )
    r = evaluate(f, config(), 1)
    assert r["grade"] is None and r["total"] is None
    assert r["ad_excluded"] is False


def test_verified_no_ads_reweights_remaining_dimensions():
    f = facts()
    f.update(
        ad_status="not_run", ad_spend_usd=None, ad_orders=None, ad_clicks=None, ad_revenue_usd=None
    )
    r = evaluate(f, config(), 1)
    assert r["ad_excluded"] is True
    assert r["total"] is not None


def test_no_ads_and_no_orders_is_continue_observation_not_pass():
    f = facts()
    f.update(
        market_score=7,
        ad_status="not_run",
        elapsed_days=14,
        effective_orders_14d=0,
        valid_orders_14d=0,
        valid_units_14d=0,
        single_unit_orders_14d=0,
        first_order_day=None,
        roi=None,
        gross_margin_pct=None,
    )
    r = evaluate(f, config(), 1)
    assert r["observation_state"] == "continue_observation"
    assert r["grade"] is None


def test_paid_ads_without_conversion_zero_acos_cvr_and_cpc_counts():
    f = facts()
    f.update(ad_spend_usd=Decimal("12"), ad_clicks=15, ad_orders=0, ad_revenue_usd=0)
    r = evaluate(f, config(), 1)
    assert r["dimensions"]["ad"] == "2"


def test_roi_affects_score_without_retired_generic_veto():
    f = facts()
    f["roi"] = Decimal(".49")
    low = evaluate(f, config(), 1)
    assert low["grade"] not in (None, "Pass")
    assert low["risk"] == []

    f["roi"] = Decimal(".79")
    high = evaluate(f, config(), 1)
    assert high["grade"] not in (None, "Pass")
    assert Decimal(high["dimensions"]["profit"]) > Decimal(low["dimensions"]["profit"])
    assert Decimal(high["total"]) > Decimal(low["total"])


def test_missing_market_blocks_final_rating():
    f = facts()
    f["market_score"] = None
    assert evaluate(f, config(), 1)["grade"] is None


def test_mart_order_units_ratio_regression():
    """14 orders / 19 units = 73.68%, without FACT singles."""
    f = facts()
    f["valid_orders_14d"] = 14
    f["valid_units_14d"] = 19
    f["trust_order_units_ratio_pct"] = Decimal(14) / Decimal(19) * 100
    f.pop("single_unit_orders_14d", None)

    result = evaluate(f, config(), 1)
    expected = Decimal("8.394736842105263157894736842")

    assert abs(Decimal(result["dimensions"]["trust"]) - expected) < Decimal("0.00000001")


def test_missing_mart_ratio_does_not_use_legacy_singles():
    f = facts()
    f.pop("trust_order_units_ratio_pct")
    f["single_unit_orders_14d"] = 20

    result = evaluate(f, config(), 1)

    assert result["dimensions"]["trust"] is None
    assert result["grade"] is None


def test_pending_ad_does_not_turn_into_zero_speed_or_grade():
    for zero in (True, False):
        inputs = dict(
            facts(),
            zero_sales_verified=zero,
            speed_start_source="pending",
            speed_elapsed_days=None,
            effective_orders_14d=None,
            first_order_day=None,
        )
        result = evaluate(inputs, config(), 1)
        assert result["dimensions"]["speed"] is None
        assert result["grade"] is None
        assert result["total"] is None
