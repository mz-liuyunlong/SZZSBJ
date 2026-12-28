from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.modules.product_management.calculations import calculate_sku_pricing
from app.modules.product_management.service import ProductManagementService


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        (datetime(2026, 11, 1, 6, tzinfo=UTC), Decimal("6.6")),
        (datetime(2026, 11, 1, 8, tzinfo=UTC), Decimal("7.2")),
        (datetime(2026, 12, 14, tzinfo=UTC), None),
    ],
)
def test_runtime_fx_uses_la_business_month(monkeypatch, instant, expected):
    monkeypatch.setattr(
        "app.modules.product_management.service.load_usd_cny_rates",
        lambda session: {"2026-10": Decimal("6.6"), "2026-11": Decimal("7.2")},
    )
    service = ProductManagementService(MagicMock(spec=Session))
    assert service._monthly_fx(instant) == expected
    rule = service._runtime_sku_rule(None, instant)
    assert rule.usd_cny_rate == (expected if expected is not None else Decimal(0))


@pytest.mark.parametrize("rate", [Decimal("0"), Decimal("-1"), Decimal("NaN")])
def test_invalid_fx_is_unavailable(monkeypatch, rate):
    monkeypatch.setattr(
        "app.modules.product_management.service.load_usd_cny_rates",
        lambda session: {"2026-12": rate},
    )
    service = ProductManagementService(MagicMock(spec=Session))
    assert service._monthly_fx(datetime(2026, 12, 14, tzinfo=UTC)) is None


def test_all_accounts_use_one_monthly_read_including_no_rule(monkeypatch):
    reader = MagicMock(return_value={"2026-12": Decimal("7.25")})
    monkeypatch.setattr("app.modules.product_management.service.load_usd_cny_rates", reader)
    service = ProductManagementService(MagicMock(spec=Session))
    rules = service._runtime_sku_rules(
        {}, frozenset({"a", "b"}), datetime(2026, 12, 14, tzinfo=UTC)
    )
    assert set(rules) == {"a", "b"}
    assert all(rule.usd_cny_rate == Decimal("7.25") for rule in rules.values())
    reader.assert_called_once()


def test_no_fx_does_not_publish_zero_price_or_erase_cny_first_leg(monkeypatch):
    monkeypatch.setattr(
        "app.modules.product_management.service.load_usd_cny_rates", lambda session: {}
    )
    service = ProductManagementService(MagicMock(spec=Session))
    rule = service._runtime_sku_rule(None, datetime(2026, 12, 14, tzinfo=UTC))
    result = calculate_sku_pricing(
        purchase_cost_cny=Decimal("20"),
        product_gross_weight_g=Decimal("500"),
        dimensions_cm=(Decimal("20"), Decimal("10"), Decimal("8")),
        image_count=2,
        rule=rule,
        first_leg_cost=Decimal("5"),
        first_leg_currency="CNY",
    )
    assert result.first_leg_fee_cny == Decimal("5")
    assert result.suggested_price_usd is None
    assert not result.pricing_available


def test_naive_time_rejected():
    service = ProductManagementService(MagicMock(spec=Session))
    with pytest.raises(ValueError, match="PRICING_FX_TIMEZONE_REQUIRED"):
        service._monthly_fx(datetime(2026, 12, 14))
