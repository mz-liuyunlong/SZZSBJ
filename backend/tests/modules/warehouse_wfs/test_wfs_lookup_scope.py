from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.modules.warehouse_wfs import settled_basis as basis


@pytest.mark.parametrize("price,observed", [("3.01", False), ("3.45", True), ("5.02", True)])
def test_no_detail_lookup_for_carry_or_no_discount(monkeypatch, price, observed):
    books = Mock(side_effect=AssertionError("unexpected sales query"))
    debit = Mock(side_effect=AssertionError("unexpected bill query"))
    monkeypatch.setattr(basis, "books", books)
    monkeypatch.setattr(basis, "read", debit)
    row = SimpleNamespace(
        store_id="s",
        item_id="i",
        msku="m",
        observed_today=observed,
        charged_base=Decimal(price),
        standard_base=Decimal("3.45"),
    )
    rates = {("s", "i", "m"): row.charged_base}
    result = basis.refine_amounts(None, "a", date(2026, 12, 4), rates, [row])
    assert result[("s", "i", "m")] == Decimal(price)
    books.assert_not_called()
    debit.assert_not_called()


def test_only_observed_lower_fee_reads_bill(monkeypatch):
    day = date(2026, 12, 3)
    keys = [("s", "i", sku) for sku in ("current", "carry", "high", "invalid")]
    rows = [
        SimpleNamespace(
            store_id=s,
            item_id=i,
            msku=m,
            observed_today=m != "carry",
            charged_base=Decimal("4.00" if m == "high" else "3.01"),
            standard_base=Decimal("3.45"),
        )
        for s, i, m in keys
    ]
    rates = {k: r.charged_base for k, r in zip(keys, rows, strict=True)}
    wanted = ("a", *keys[0])
    invalid = ("a", *keys[3])
    daily = {(*wanted, str(day)): {"valid": True}, (*invalid, str(day)): {"valid": False}}
    books = Mock(return_value=daily)
    debit = Mock(return_value={})
    monkeypatch.setattr(basis, "books", books)
    monkeypatch.setattr(basis, "read", debit)
    monkeypatch.setattr(basis, "valid_cost_day", lambda row: row["valid"])
    daily[(*wanted, str(day))].update(
        cost_quantity=1,
        wfs_low_price_surcharge_amount=0,
        sales_amount=10,
    )
    expected = dict(rates)
    assert basis.refine_amounts(None, "a", day, rates, rows) == expected
    books.assert_called_once_with(None, [wanted, invalid], day, day, observed=True)
    debit.assert_called_once_with(None, [wanted], day, day)
