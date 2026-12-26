"""Legacy evidence must pass both the original and the sale-day checks."""

from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as N
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.modules.base_data_linkage import plan, release_policy
from app.modules.warehouse_wfs import operating_rates as rates
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.history_fee_basis import reviewed_orders
from app.modules.warehouse_wfs.settlement_repository import WfsSettlementRepository


@pytest.mark.parametrize(
    "actual,base,price,extra,expected",
    [
        ("139.50", "4.95", "16.00", 0, "139.50"),
        ("5.54", "4.95", "10.00", 0, "5.54"),
        ("4.45", "3.45", "9.99", 1, "3.45"),
        ("4.90", "3.45", "9.99", 1, "3.90"),
        ("4.45", "3.45", "10.00", 0, "4.45"),
        ("4.45", "3.45", "10.00", 1, None),
        ("4.45", "3.45", "9.99", 0, None),
        ("4.45", "3.45", None, 1, None),
    ],
)
def test_legacy_scope(monkeypatch, actual, base, price, extra, expected):
    amount = D(actual)
    basis = D(base)
    price = D(price) if price is not None else None
    saved, result = _run(monkeypatch, amount, basis, price, D(extra))
    if expected is None:
        assert result == (0, 1) and not saved
        return
    assert result == (1, 0)
    (row,) = saved
    assert D(row["standard"]) == basis
    assert D(row["value"]) == D(expected)
    assert D(row["value"]) + extra == amount


@pytest.mark.parametrize(
    "case",
    [
        "source",
        "version",
        "backtest",
        "scope",
        "day_basis",
        "sample_count",
        "sample_amount",
        "missing_day",
        "quantity",
        "future",
        "other_status",
        "net",
        "wrong_item",
        "wrong_sku",
        "wrong_order_amount",
        "wrong_sales_amount",
    ],
)
def test_review_rejects_unproven(monkeypatch, case):
    saved, result = _run(monkeypatch, D("5.54"), D("4.95"), D(11), D(0), case)
    assert not saved and result == (0, 1)


def _run(monkeypatch, amount, basis, price, extra, case=None):
    day = date(2026, 11, 1)
    c = N(
        id=uuid4(),
        source_account_ref="a",
        store_id="s",
        window_start=day,
        window_end=day,
        finished_at=day,
        collection_status="verified",
        wfs_scope_status="verified_wfs",
    )
    qty = D(12)
    e = N(
        id=uuid4(),
        collection_id=c.id,
        source_account_ref="a",
        store_id="s",
        item_id="i",
        msku="m",
        fee_scope_status="verified_wfs",
        is_backtest=False,
        evidence_status="REVIEW_REQUIRED",
        actual_unit_fee=amount,
        standard_unit_fee=basis,
        sample_units=qty,
        sample_orders=1,
        mode_count=1,
        unit_fee_diff=amount - basis,
        theoretical_overcharge=qty * (amount - basis),
        net_sample_difference=qty * (amount - basis),
        latest_settlement_date=day,
        business_as_of_date=day,
        standard_fee_source="product_management_default_unconfirmed",
        rule_version="sku-pricing-defaults-v1",
    )
    updates = {
        "source": dict(standard_fee_source="unrelated"),
        "version": dict(rule_version="unknown"),
        "backtest": dict(is_backtest=True),
        "scope": dict(fee_scope_status="unverified"),
        "sample_count": dict(sample_orders=2),
        "sample_amount": dict(theoretical_overcharge=D(0)),
        "future": dict(business_as_of_date=date(2026, 10, 30)),
        "other_status": dict(evidence_status="FUTURE_EVIDENCE"),
        "net": dict(net_sample_difference=D(0)),
        "wrong_item": dict(item_id="other"),
        "wrong_sku": dict(msku="other"),
    }
    e.__dict__.update(updates.get(case, {}))
    before = vars(e).copy()
    db = Mock()
    db.scalar.return_value = c
    db.scalars.return_value = [e]
    sales = (price or D(11)) * qty + int(case == "wrong_sales_amount")
    db.execute.return_value = (
        []
        if case == "missing_day"
        else [("i", "m", day, basis + int(case == "day_basis"), qty, qty * extra, sales)]
    )
    row = SettlementFeeRow(
        "a", "s", "m", "n", qty, D(0), amount * qty, day.isoformat(), "line", "verified_wfs", price
    )
    order = N(
        day=day,
        qty=qty + int(case == "quantity"),
        settlement_date=day,
        actual_fee_amount=amount * qty + int(case == "wrong_order_amount"),
    )
    monkeypatch.setattr(release_policy, "allow_wfs_period_write", lambda: True)
    monkeypatch.setattr(WfsSettlementRepository, "list_rows", lambda *a, **kw: [row])
    monkeypatch.setattr(rates, "matched_orders", lambda *a: {("i", "m", "n"): order})
    saved = []
    monkeypatch.setattr(rates, "save_batch", lambda *a: saved.extend(a[-1]) or len(saved))
    result = plan.restore_collection(db, "a", c.id)
    assert vars(e) == before
    return saved, result


def test_same_day_mixed_prices_and_missing_order():
    day = date(2026, 11, 1)
    e = N(item_id="i", msku="m", standard_unit_fee=D("3.45"))

    def sample(n, price, amount):
        return N(
            platform_order_no=n,
            retail_unit_price_usd=D(price),
            unit_fee=D(amount),
            sales_units=D(1),
        )

    samples = [sample("a", "9.99", "4.45"), sample("b", "10", "3.45"), sample("missing", "12", "8")]
    orders = {("i", "m", n): N(qty=D(1), day=day) for n in ("a", "b")}
    booked = {("i", "m", day): (D("3.45"), D(2), D(1), D("19.99"))}
    r = N(order_samples=samples)
    assert reviewed_orders(e, r, orders, booked) == (orders, True)
    samples[1].unit_fee = D("4.45")
    assert reviewed_orders(e, r, orders, booked)[0] == {}


@pytest.mark.parametrize(
    "unit,qty,subtotal,extra,total,expected",
    [
        ("4.45", 1, "3.45", 1, "4.45", "3.45"),
        ("4.45", 282, "972.90", 282, "1254.90", "3.45"),
        ("3.45", 2, "6.90", 2, "8.90", "3.45"),
        ("3.45", 2, "6.90", 0, "6.90", "3.45"),
        ("3.95", 2, "6.90", 1, "7.90", "3.45"),
        ("4.45", 2, "6.90", 2, "10.90", None),
        ("4.45", 2, "7.90", 2, "8.90", None),
        ("4.25", 2, "6.90", 2, "8.90", None),
        ("4.45", 2, "5.90", 3, "8.90", None),
        ("4.45", 0, "0", 0, "0", None),
    ],
)
def test_booked_base_expression(unit, qty, subtotal, extra, total, expected):
    import sqlite3
    from contextlib import closing

    from app.modules.warehouse_wfs.history_fee_basis import BASE_UNIT_SQL

    with closing(sqlite3.connect(":memory:")) as db:
        db.create_function("trunc", 1, int)
        value = db.execute(
            f"""
            SELECT {BASE_UNIT_SQL} FROM (
                SELECT ? AS wfs_fee_expected_unit_amount, ? AS cost_quantity,
                       ? AS wfs_fee_expected_total_amount, ? AS wfs_low_price_surcharge_amount,
                       ? AS wfs_fee_total_amount, NULL AS wfs_fee_actual_total_amount,
                       'product_management' AS wfs_fee_source
            ) d
        """,
            (float(unit), qty, float(subtotal), extra, float(total)),
        ).fetchone()[0]
    if expected is None:
        assert value is None
    else:
        assert D(str(value)) == D(expected)
