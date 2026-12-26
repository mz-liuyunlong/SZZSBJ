from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

from sqlalchemy.orm import Session

from app.modules.product_management.daily_sales_costs import (
    load_daily_sales_costs,
    unique_sku_alias_owners,
)
from app.modules.product_management.repository import (
    ProductManagementRepository,
)


def _row(identity, **changes):
    row = {
        "identity_id": identity,
        "mapping_status": "confirmed",
        "product_sku": "LOCAL-A",
        "identity_sku": "PROVIDER-A",
        "current_sku": "CURRENT-A",
        "owner_ref": "owner-a",
        "purchase_cost_cny": Decimal("20"),
        "us_first_leg_cost": Decimal("5"),
        "us_first_leg_currency": "CNY",
        "product_gross_weight_g": Decimal("500"),
        "package_length_cm": Decimal("20"),
        "package_width_cm": Decimal("10"),
        "package_height_cm": Decimal("8"),
        "image_count": 2,
    }
    row.update(changes)
    return row


def test_unique_identity_supports_multiple_aliases():
    result = unique_sku_alias_owners([_row("identity-a")])

    assert result == {
        "local-a": "identity-a",
        "provider-a": "identity-a",
        "current-a": "identity-a",
    }


def test_duplicate_observation_of_same_identity_is_valid():
    row = _row("identity-a")

    assert unique_sku_alias_owners([row, row]) == {
        "local-a": "identity-a",
        "provider-a": "identity-a",
        "current-a": "identity-a",
    }


def test_ambiguous_alias_is_not_assigned_by_sort_order():
    first = _row("identity-a")

    second = _row(
        "identity-b",
        product_sku=" local-a ",
        identity_sku="PROVIDER-B",
        current_sku="CURRENT-B",
    )

    for rows in ([first, second], [second, first]):
        result = unique_sku_alias_owners(rows)

        assert "local-a" not in result
        assert result["provider-a"] == "identity-a"
        assert result["provider-b"] == "identity-b"


def test_confirmed_identity_does_not_hide_conflict():
    first = _row("identity-a")
    second = _row("identity-b", mapping_status="unmapped")

    assert unique_sku_alias_owners([first, second]) == {}


def test_empty_aliases_are_not_resolved():
    row = _row(
        "identity-a",
        product_sku=" ",
        identity_sku=None,
        current_sku="",
    )

    assert unique_sku_alias_owners([row]) == {}


def test_daily_cost_reader_rejects_ambiguous_sku(monkeypatch):
    monkeypatch.setattr(
        ProductManagementRepository,
        "get_effective_rule",
        lambda *args, **kwargs: None,
    )

    monkeypatch.setattr(
        "app.modules.product_management.daily_sales_costs.load_usd_cny_rates",
        lambda session: {"2026-11": Decimal("7")},
    )

    session = MagicMock(spec=Session)

    first = _row("identity-a")

    second = _row(
        "identity-b",
        product_sku="LOCAL-A",
        identity_sku="PROVIDER-B",
        current_sku="CURRENT-B",
        owner_ref="owner-b",
        purchase_cost_cny=Decimal("99"),
    )

    session.execute.return_value.mappings.return_value.all.return_value = [
        first,
        second,
    ]

    result = load_daily_sales_costs(
        session,
        source_account_ref="synthetic-account",
        business_date=date(2026, 11, 15),
    )

    assert "local-a" not in result

    assert result["provider-a"].purchase_cost_unit_cny == Decimal("20")
    assert result["provider-a"].owner_ref == "owner-a"

    assert result["provider-b"].purchase_cost_unit_cny == Decimal("99")
    assert result["provider-b"].owner_ref == "owner-b"
