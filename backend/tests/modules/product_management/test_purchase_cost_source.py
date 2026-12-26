from decimal import Decimal

import pytest

from app.modules.product_management.calculations import SkuPricingRule
from app.modules.product_management.service import ProductManagementService
from app.modules.sku_detail.models import (
    LingxingSkuProductInfoCurrent,
    SkuBaseProfileCurrent,
)


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        ("20.25", "CNY", "20.25"),
        ("0", "CNY", "0"),
        (None, None, None),
        ("20.25", "USD", None),
    ],
)
def test_purchase_cost_uses_current_provider_source(
    amount: str | None,
    currency: str | None,
    expected: str | None,
) -> None:
    current = LingxingSkuProductInfoCurrent(
        purchase_cost_cny=Decimal(amount) if amount is not None else None,
        purchase_cost_currency_code=currency,
    )

    profile = SkuBaseProfileCurrent(
        purchase_cost_cny=Decimal("999"),
        purchase_cost_currency_code="CNY",
    )

    expected_cost = Decimal(expected) if expected is not None else None

    cost, source = ProductManagementService._purchase_cost_cny(current)
    assert cost == expected_cost
    assert source == ("lingxing_detail" if expected is not None else "missing")

    result = ProductManagementService._sku_pricing_calculation(
        current,
        profile,
        0,
        SkuPricingRule(),
    )
    assert result.purchase_cost_cny == expected_cost


def test_missing_provider_purchase_cost_never_uses_stale_profile() -> None:
    profile = SkuBaseProfileCurrent(
        purchase_cost_cny=Decimal("999"),
        purchase_cost_currency_code="CNY",
    )

    result = ProductManagementService._sku_pricing_calculation(
        None,
        profile,
        0,
        SkuPricingRule(),
    )
    assert result.purchase_cost_cny is None
    assert "missing_purchase_cost" in result.root_missing_codes
