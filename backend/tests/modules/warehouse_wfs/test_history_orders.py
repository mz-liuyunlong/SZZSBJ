from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace as N
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.modules.base_data_linkage import plan, release_policy
from app.modules.warehouse_wfs import operating_rates as rates
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.settlement_repository import WfsSettlementRepository


@pytest.mark.parametrize("status", ["STALE", "OVERCHARGE_CANDIDATE"])
@pytest.mark.parametrize("case,keep", [
    ("missing", "ac"),
    ("two_missing", "c"),
    ("no_recovery", "ab"),
    ("normal", "ac"),
    ("none", ""),
    ("other_item", "ac"),
    ("wrong_qty", "ac"),
    ("wrong_fee", "ac"),
    ("conflict", "a"),
    ("same_price", "ac"),
    ("bad_day", "c"),
    ("wrong_base", "ac"),
    ("bad_snapshot", ""),
])
def test_history_orders(monkeypatch, status, case, keep):
    # Synthetic statement membership for this isolated test only.
    # These fixture days belong to separate bills. Cross-day voting under a
    # single real period key has a separate regression in test_billing_mode.
    from decimal import Decimal as BillDecimal
    from app.modules.warehouse_wfs import billing_mode as bill_logic

    def _fixture_ledger(db, account, store, seeds, origin):
        dates = sorted({r["sale_date"] for r in seeds})
        periods = {d: f"fixture-bill-{i}" for i, d in enumerate(dates)}
        return {
            bill_logic.identity(r): (periods[r["sale_date"]], BillDecimal(r["_qty"]))
            for r in seeds
        }, []

    monkeypatch.setattr(bill_logic, "load_bill_inputs", _fixture_ledger)
    if status != "STALE" and case == "wrong_base":
        keep = "abc"

    if status != "STALE" and case == "bad_snapshot":
        status = "REVIEW_REQUIRED"

    start = date(2026, 10, 20)
    end = start + timedelta(days=5)

    c = N(
        id=uuid4(),
        source_account_ref="a",
        store_id="s",
        window_start=start,
        window_end=end,
        finished_at=end,
        collection_status="verified",
        wfs_scope_status="verified_wfs",
    )

    base, high = D("4.95"), D("7.34")

    if case == "normal":
        high = base
        if status != "STALE":
            status = "NO_OVERCHARGE"

    e = N(
        id=uuid4(),
        collection_id=c.id,
        source_account_ref="a",
        store_id="s",
        item_id="i",
        msku="m",
        fee_scope_status="verified_wfs",
        is_backtest=False,
        evidence_status=status,
        actual_unit_fee=high,
        standard_unit_fee=base,
        sample_units=D(3),
        sample_orders=3,
        mode_count=3 if high == base else 2,
        unit_fee_diff=high-base,
        theoretical_overcharge=2*(high-base),
        net_sample_difference=2*(high-base),
        standard_fee_source="product_management_default_unconfirmed",
        latest_settlement_date=end,
        rule_version="walmart_wfs_low_price_v1:v1",
        business_as_of_date=end+timedelta(
            days=60 if status == "STALE" else 1
        ),
    )

    days = {
        n: start+timedelta(days=i)
        for i, n in enumerate("abc")
    }

    fees = {"a": high, "b": high, "c": base}

    rows = [
        SettlementFeeRow(
            "a", "s", "m", n,
            D(1), D(0), fee,
            end.isoformat(), n,
            "verified_wfs", D(15)
        )
        for n, fee in fees.items()
    ]

    orders = {
        ("i", "m", n): N(
            day=days[n],
            qty=D(1),
            settlement_date=end,
            actual_fee_amount=fee
        )
        for n, fee in fees.items()
    }

    b = orders["i", "m", "b"]

    for n in {
        "normal": "b",
        "missing": "b",
        "two_missing": "ab",
        "no_recovery": "c",
        "none": "abc",
        "bad_snapshot": "b"
    }.get(case, ""):
        del orders["i", "m", n]

    if case == "other_item":
        orders["other", "m", "b"] = orders.pop(
            ("i", "m", "b")
        )

    if case == "wrong_qty":
        b.qty = D(2)

    if case in ("wrong_fee", "bad_day"):
        b.actual_fee_amount = D(99)

    if case in ("same_price", "bad_day"):
        b.day = days["a"]

    if case == "conflict":
        b.day = days["c"]

    if case == "bad_snapshot":
        e.net_sample_difference = D(0)

    db = Mock()
    db.scalar.return_value = c
    db.scalars.return_value = [e]

    db.execute.return_value = [
        ("i", "m", day, base)
        for n, day in days.items()
        if case != "wrong_base" or n != "b"
    ]

    saved = []

    monkeypatch.setattr(
        release_policy,
        "allow_wfs_period_write",
        lambda: True
    )

    monkeypatch.setattr(
        WfsSettlementRepository,
        "list_rows",
        lambda *a, **kw: rows
    )

    monkeypatch.setattr(
        rates,
        "matched_orders",
        lambda *a: orders
    )

    monkeypatch.setattr(
        rates,
        "_write_daily",
        lambda *a: saved.extend(a[-1]) or len(saved)
    )

    assert plan.restore_collection(
        db, "a", c.id
    ) == (len(keep), int(not keep))

    assert [
        (x["sale_date"], D(x["value"]))
        for x in saved
    ] == [
        (days[n].isoformat(), fees[n])
        for n in keep
    ]
