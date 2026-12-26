from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.modules.product_management.calculations import (
    calculate_sku_pricing,
    calculate_storage,
)
from app.modules.product_management.daily_sales_costs import load_daily_sales_costs
from app.modules.product_management.models import ProductPricingRuleVersion
from app.modules.product_management.repository import ProductManagementRepository
from app.modules.product_management.service import ProductManagementService


def _rate(key, amount, start, end):
    return {
        "rate_key": key,
        "monthly_rate_usd_per_cuft": amount,
        "month_start": start,
        "month_end": end,
    }


def _rule(rates):
    return ProductPricingRuleVersion(
        version="synthetic-storage-v1",
        usd_cny_rate=Decimal("7"),
        first_leg_cost_per_kg_cny=Decimal("12"),
        platform_commission_rate=Decimal("0.15"),
        suggested_gross_margin_rate=Decimal("0.20"),
        minimum_gross_margin_rate=Decimal("0.10"),
        storage_month_basis_days=31,
        pricing_storage_days=15,
        wfs_storage_rates_json=rates,
    )


@pytest.mark.parametrize("month, amount", [(1, "0.75"), (10, "2.50"), (12, "2.50")])
def test_dynamic_storage_matches_manual_rule(month, amount):
    rule = _rule([_rate("regular", "0.75", 1, 9), _rate("peak", "2.50", 10, 12)])
    dynamic = ProductManagementService._sku_pricing_rule(rule, business_month=month)
    assert dynamic.monthly_storage_rate_usd_per_cuft == Decimal(amount)
    assert dynamic.storage_month_basis_days == 31
    assert dynamic.pricing_storage_days == 15
    dims = (Decimal("20"), Decimal("10"), Decimal("8"))
    manual = calculate_storage(
        dimensions_cm=dims,
        monthly_rate_usd_per_cuft=ProductManagementService._storage_rate(rule, month),
        storage_month_basis_days=rule.storage_month_basis_days,
        pricing_storage_days=rule.pricing_storage_days,
    )
    calculated = calculate_sku_pricing(
        purchase_cost_cny=Decimal("20"),
        product_gross_weight_g=Decimal("500"),
        dimensions_cm=dims,
        image_count=2,
        rule=dynamic,
        first_leg_cost=Decimal("5"),
        first_leg_currency="CNY",
    )
    # Compare to the existing manual path (same units and rounding).
    assert calculated.daily_storage_fee_per_unit_usd == manual.daily_fee_usd
    assert calculated.storage_fee_usd == manual.estimated_fee_usd


@pytest.mark.parametrize(
    "rates", [[], [_rate("a", "1", 1, 6)], [_rate("a", "1", 1, 12), _rate("b", "2", 10, 12)]]
)
def test_missing_or_overlapping_configured_month_is_unavailable(rates):
    rule = ProductManagementService._sku_pricing_rule(_rule(rates), business_month=12)
    assert rule.monthly_storage_rate_usd_per_cuft is None


def test_zero_configured_storage_fee_is_valid():
    rule = ProductManagementService._sku_pricing_rule(
        _rule([_rate("zero", "0", 1, 12)]), business_month=11
    )
    assert rule.monthly_storage_rate_usd_per_cuft == Decimal("0")


def test_no_configured_rule_preserves_default():
    rule = ProductManagementService._sku_pricing_rule(None, business_month=12)
    assert rule.monthly_storage_rate_usd_per_cuft == Decimal("0.75")


def test_daily_sales_uses_sales_month_storage_schedule(monkeypatch):
    rule = _rule([_rate("regular", "0.75", 1, 9), _rate("peak", "2.50", 10, 12)])
    monkeypatch.setattr(ProductManagementRepository, "get_effective_rule", lambda *a: rule)
    monkeypatch.setattr(
        "app.modules.product_management.daily_sales_costs.load_usd_cny_rates",
        lambda session: {"2026-09": Decimal("7"), "2026-10": Decimal("7")},
    )
    session = MagicMock(spec=Session)
    session.execute.return_value.mappings.return_value.all.return_value = [
        {
            "identity_id": "synthetic-id",
            "product_sku": "LOCAL-A",
            "identity_sku": "PROVIDER-A",
            "current_sku": "CURRENT-A",
            "owner_ref": "synthetic-owner",
            "purchase_cost_cny": Decimal("20"),
            "us_first_leg_cost": Decimal("5"),
            "us_first_leg_currency": "CNY",
            "product_gross_weight_g": Decimal("500"),
            "package_length_cm": Decimal("40"),
            "package_width_cm": Decimal("30"),
            "package_height_cm": Decimal("20"),
            "image_count": 2,
        }
    ]

    def read(day):
        return load_daily_sales_costs(
            session,
            source_account_ref="synthetic-account",
            at=datetime(2026, 12, 14, tzinfo=UTC),
            business_date=day,
        )["local-a"].storage_fee_unit_usd

    september = read(date(2026, 9, 15))
    october = read(date(2026, 10, 15))
    assert september is not None and october is not None
    assert october > september > 0
