from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.modules.integration_sync.data_pages_business_rules_v2 import _cost_totals
from app.modules.product_management.daily_sales_costs import load_daily_sales_costs
from app.modules.product_management.repository import ProductManagementRepository


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        ("27.09", "CNY", "27.0900"),
        ("0", "CNY", "0.0000"),
        ("0", "USD", "0.0000"),
        ("10.50", "USD", "69.3000"),
        (None, None, None),
        ("10", "EUR", None),
    ],
)
def test_daily_sales_reads_lingxing_first_leg(
    monkeypatch: pytest.MonkeyPatch,
    amount: str | None,
    currency: str | None,
    expected: str | None,
) -> None:
    monkeypatch.setattr(
        ProductManagementRepository,
        "get_effective_rule",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "app.modules.product_management.daily_sales_costs.load_usd_cny_rates",
        lambda _session: {
            "2026-10": Decimal("6.6"),
            "2026-11": Decimal("7.2"),
        },
    )
    session = MagicMock(spec=Session)
    row = {
        "identity_id": "synthetic-identity-a",
        "owner_ref": "synthetic-owner",
        "purchase_cost_cny": Decimal("20"),
        "us_first_leg_cost": Decimal(amount) if amount is not None else None,
        "us_first_leg_currency": currency,
        "product_gross_weight_g": Decimal("800"),
        "package_length_cm": Decimal("16"),
        "package_width_cm": Decimal("13"),
        "package_height_cm": Decimal("13"),
        "image_count": 2,
        "product_sku": "LOCAL-SKU",
        "identity_sku": "SOURCE-SKU",
        "current_sku": "CURRENT-SKU",
    }

    session.execute.return_value.mappings.return_value.all.return_value = [row]

    costs = load_daily_sales_costs(
        session,
        source_account_ref="synthetic-account",
        business_date=date(2026, 10, 15),
    )

    sql = str(session.execute.call_args.args[0])
    assert "c.us_first_leg_cost" in sql
    assert "c.us_first_leg_currency" in sql

    cost = costs["local-sku"]
    assert cost.exchange_rate == Decimal("6.6")
    assert cost.fx_date == date(2026, 10, 1)
    assert cost.fx_source == "lingxing_my_rate"

    assert costs["source-sku"] == cost
    assert costs["current-sku"] == cost

    expected_cost = Decimal(expected) if expected is not None else None
    assert cost.first_leg_cost_unit_cny == expected_cost

    _, first_leg_total, _, _ = _cost_totals(cost, Decimal("2"))

    if expected_cost is None:
        assert first_leg_total is None
        assert "missing_first_leg_cost" in cost.root_missing_codes
    else:
        assert first_leg_total == expected_cost * Decimal("2") / Decimal("6.6")
        assert "missing_first_leg_cost" not in cost.root_missing_codes

    # A later read must reflect the latest provider value.
    row["us_first_leg_cost"] = Decimal("5")
    row["us_first_leg_currency"] = "CNY"

    refreshed = load_daily_sales_costs(
        session,
        source_account_ref="synthetic-account",
        business_date=date(2026, 10, 15),
    )
    assert refreshed["local-sku"].first_leg_cost_unit_cny == Decimal("5")

    november = load_daily_sales_costs(
        session,
        source_account_ref="synthetic-account",
        business_date=date(2026, 11, 20),
    )["local-sku"]

    assert november.exchange_rate == Decimal("7.2")
    assert november.fx_date == date(2026, 11, 1)
    assert november.first_leg_cost_unit_cny == Decimal("5")

    _, november_first_leg, _, _ = _cost_totals(november, Decimal("2"))
    assert november_first_leg == Decimal("10") / Decimal("7.2")

    missing_fx = load_daily_sales_costs(
        session,
        source_account_ref="synthetic-account",
        business_date=date(2026, 12, 20),
    )["local-sku"]

    assert missing_fx.exchange_rate is None
    assert missing_fx.fx_date is None
    assert missing_fx.fx_source == "lingxing_my_rate_missing"

    purchase, first_leg, _, _ = _cost_totals(missing_fx, Decimal("2"))
    assert purchase is None
    assert first_leg is None


@pytest.mark.parametrize(("currency", "amount"), [("USD", "5.45"), ("CNY", "38.15")])
def test_standard_manual_rate_is_scoped(currency, amount):
    from uuid import uuid4

    from app.modules.product_management.calculations import (
        IdentityWfsOverride,
        SkuPricingRule,
        calculate_sku_pricing,
    )

    identity = uuid4()
    rule = SkuPricingRule(
        usd_cny_rate=Decimal(7),
        wfs_overrides=(IdentityWfsOverride(identity, Decimal(amount), currency),),
    )

    def calculate(key):
        return calculate_sku_pricing(
            identity_id=key,
            rule=rule,
            product_gross_weight_g=Decimal(500),
            dimensions_cm=(Decimal(10), Decimal(10), Decimal(10)),
            purchase_cost_cny=Decimal(3),
            first_leg_cost=Decimal(1),
            first_leg_currency="CNY",
            image_count=2,
        )

    assert calculate(identity).wfs_fulfillment_fee_usd == Decimal("5.45")
    assert calculate(uuid4()).wfs_fee_source == "excel_formula"
