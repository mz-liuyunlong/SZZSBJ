from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as N

import pytest

from app.modules.warehouse_wfs import billing_mode as b
from app.modules.warehouse_wfs.anomaly_detection import WfsAnomalyCandidate

DAY = date(2026, 12, 3)


def vote(n, fee, *, qty=1, price="10.00", day=DAY, standard=True, **changes):
    order = str(n)
    x = N(
        unit_fee=D(fee),
        platform_order_no=order,
        settlement_date=DAY,
        sales_units=D(qty),
        retail_unit_price_usd=D(price) if price else None,
    )
    actual = N(
        source_account_ref="a",
        store_id="s",
        msku="m",
        fee_scope_status="verified_wfs",
        order_samples=[x],
    )
    o = N(qty=D(qty), day=day, actual_fee_amount=D(fee) * D(qty), settlement_date=DAY)
    vars(o).update(changes)
    return b.ballots(actual, "i", D("3.45"), standard, "ev", {("i", "m", order): o}, DAY)


def run(rows, periods=None):
    periods = periods or {}
    links = {b.identity(r): (periods.get(r["_order"], "A"), D(r["_qty"])) for r in rows}
    d = b.decide(rows, links, "a", "s")
    return d, b.observations(d, links, rows)


@pytest.mark.parametrize(
    "fees,expected",
    [
        (["4.91"] * 95 + ["9.82"] * 3 + ["6.55"] * 2, "4.91"),
        (["7.70"] * 4 + ["8.06"], "7.70"),
        (["5.88"] * 4 + ["6.61"] * 2, "5.88"),
        (["4.36"] * 5 + ["4.91"] * 3, "4.36"),
        (["6.52"] * 5 + ["7.34"] * 5, None),
        (["4.91", "4.91", "4.36", "4.36", "9.82"], None),
        (["4.91", "4.91", "4.36", "5.55", "9.82"], "4.91"),
        (["3.45"] * 3 + ["9.82"], "3.45"),
        (["139.50"] * 12, "139.50"),
    ],
)
def test_plurality(fees, expected):
    rows = [vote(i, f)[0] for i, f in enumerate(fees)]
    _, out = run(rows)
    assert [x["value"] for x in out] == ([expected] if expected else [])


def test_order_count_not_units_or_snapshots():
    rows = vote(1, "3.11") + vote(2, "3.11") + vote(3, "4.14", qty=9) * 25
    result, out = run(rows)
    assert result["i", "m", "A"][:2] == (D("3.11"), 2)
    assert [x["value"] for x in out] == ["3.11"]


def test_period_spans_sale_days_and_tie_survives():
    rows = [
        vote(n, f, day=date(2026, 11, n))[0]
        for n, f in enumerate(["7", "6", "6", "4", "5", "3.45", "3.45"], 1)
    ]
    _, out = run(rows, {"4": "B", "5": "B", "6": "C", "7": "C"})
    assert [r["value"] for r in out] == ["6", "6", "6", "3.45", "3.45"]
    assert out[3]["sale_date"] == "2026-11-06"


def test_different_periods_same_sale_day():
    assert not run(vote(1, "5") + vote(2, "8"), {"2": "B"})[1]


def test_dupes_conflicting_and_foreign():
    x = vote(1, "8")[0]
    rows = [x, dict(x, value="7"), dict(x, _account="other"), dict(x, _store="other")]
    assert not run(rows)[1]
    assert run(rows + vote(2, "4"))[1][0]["value"] == "4"


@pytest.mark.parametrize(
    "price,kind,base",
    [
        ("8.99", True, "3.45"),
        ("9.99", True, "3.45"),
        ("9.9999", True, "3.45"),
        ("10", True, "4.45"),
        ("10.01", True, "4.45"),
        ("9", False, "4.45"),
        ("9", None, None),
        (None, True, None),
        ("0", True, None),
    ],
)
def test_exact_unit_price(price, kind, base):
    rows = vote(1, "4.45", price=price, standard=kind)
    assert [r["value"] for r in rows] == ([base] if base else [])


def test_mixed_prices_and_no_duplicate_surcharge():
    rows = vote("a", "4.45", price="9.99") + vote("b", "3.45") + vote("c", "9.82")
    decisions, out = run(rows)
    assert decisions["i", "m", "A"][:2] == (D("3.45"), 2)
    assert D(out[0]["value"]) * 3 + 1 == D("11.35")
    assert b.case_for_period(None, N(unit_fee=D("3.45")), decisions, "i", "m") is None


def test_display_keeps_sales():
    candidate = WfsAnomalyCandidate(
        "a",
        "s",
        "m",
        D("9.82"),
        D("3.45"),
        D("6.37"),
        D(3),
        3,
        D("10"),
        "s",
        "v",
        historical_units=42,
        sales_coverage_status="complete",
    )
    decisions, _ = run(vote(1, "5.45", price="8.99") + vote(2, "4.45") + vote(3, "9.82"))
    new = b.case_for_period(candidate, N(unit_fee=D("3.45")), decisions, "i", "m")
    assert new.historical_units == 42 and new.unit_overcharge == 1 and new.mode_count == 2
    assert new.legacy_estimated_overcharge == 42 and candidate.actual_unit_fee == D("9.82")


def test_invalid_order_does_not_block_peers():
    assert not vote(1, "6", actual_fee_amount=D(4))
    assert not vote(2, "6", day=date(2026, 12, 4))
    assert run(vote(3, "6"))[1][0]["value"] == "6"


def test_missing_or_conflicting_period():
    rows = vote(1, "6")
    for links in ({}, {("i", "m", "1"): ("", 1)}, {("i", "m", "1"): ("p", 2)}):
        assert not b.decide(rows, links, "a", "s")


def test_split_batches(monkeypatch):
    class Db:
        def execute(self, *a):
            return [("i", "m", str(i), "statement", 1) for i in range(4)]

    rows = vote(0, "9") + vote(1, "6")
    monkeypatch.setattr(b, "_siblings", lambda *a: vote(0, "9") * 10 + vote(2, "6"))
    d, links = b.resolve(Db(), "a", "s", rows, "origin")
    assert [r["value"] for r in b.observations(d, links, rows)] == ["6"]


def test_reviewed_orders_keep_valid_mixed_rates_for_period_only():
    from app.modules.warehouse_wfs.history_fee_basis import reviewed_orders

    e = N(item_id="i", msku="m", standard_unit_fee=D("3.45"))
    samples = [
        N(
            platform_order_no=str(n),
            retail_unit_price_usd=D("10.00"),
            unit_fee=D(fee),
            sales_units=D(1),
        )
        for n, fee in enumerate(["3.45", "3.45", "9.82"])
    ]
    actual = N(order_samples=samples)
    orders = {("i", "m", str(n)): N(day=DAY, qty=D(1)) for n in range(3)}
    booked = {("i", "m", DAY): (D("3.45"), D(3), D(0), D(30))}
    assert reviewed_orders(e, actual, orders, booked, bill_vote=True)[0] == orders
    booked["i", "m", DAY] = (D("3.45"), D(3), D(0), D(31))
    assert not reviewed_orders(e, actual, orders, booked, bill_vote=True)[0]


def test_prior_protected_rate_is_never_overwritten():
    class DB:
        def execute(self, *a):
            return [("i", "m", DAY, D("5.88"))]

    d, _ = run(vote(1, "9.82"))
    b.check_existing(DB(), "a", "s", d)
    assert d["i", "m", "A"][0] is None


@pytest.mark.parametrize(
    "last,shared,expected",
    [
        ("5.88", False, ["5.88"]),
        ("6.61", False, ["5.88", "6.61"]),
        ("5.88", True, ["5.88", "5.88"]),
        ("6.61", True, ["6.61", "6.61"]),
    ],
)
def test_save_batch_counts_sale_days(monkeypatch, last, shared, expected):
    from app.modules.base_data_linkage import release_policy
    from app.modules.warehouse_wfs import operating_rates as rates

    rows = (
        vote(1, "5.88", day=date(2026, 11, 21))
        + vote(2, "6.61", day=date(2026, 11, 22))
        + vote(3, last, day=date(2026, 11, 22))
    )
    links = {b.identity(r): ("A" if shared or r["_order"] == "1" else "B", D(1)) for r in rows}
    monkeypatch.setattr(b, "load_bill_inputs", lambda *args: (links, []))
    monkeypatch.setattr(release_policy, "allow_wfs_period_write", lambda: True)
    captured = []

    def capture(session, account, store, observations):
        captured.extend(observations)
        return len(observations)

    monkeypatch.setattr(rates, "_write_daily", capture)
    assert rates.save_batch(None, "a", "s", rows) == len(expected)
    assert [r["value"] for r in captured] == expected
    assert len(set(r["sale_date"] for r in captured)) == len(expected)
    assert not any("_order" in r for r in captured)


@pytest.mark.parametrize("amount", ["4.95", "7.34"])
def test_live_with_statement_fixture(monkeypatch, amount):
    from unittest.mock import Mock

    db = Mock()
    sample = N(
        platform_order_no="o",
        settlement_date=DAY,
        unit_fee=D(amount),
        sales_units=D(1),
        retail_unit_price_usd=D("10"),
    )
    actual = N(
        msku="m",
        unit_fee=D(amount),
        order_samples=[sample],
        store_id="s",
        source_account_ref="a",
        fee_scope_status="verified_wfs",
    )
    order = N(day=DAY, settlement_date=DAY, qty=D(1), actual_fee_amount=D(amount))
    std = N(unit_fee=D("4.95"), calculation_status="ok", low_price_surcharge_applicable=True)
    monkeypatch.setattr(
        b, "load_bill_inputs", lambda *args: ({("i", "m", "o"): ("statement", D(1))}, [])
    )
    decisions = b.prepare_live(
        db,
        N(id="batch"),
        "a",
        "s",
        [actual],
        {"m": ["i"]},
        {("a", "s", "i", "m"): std},
        {("i", "m", "o"): order},
        DAY,
    )
    assert decisions["i", "m", "statement"][:2] == (D(amount), 1)
    db.execute.assert_not_called()


def test_recovery_and_recurrence_inside_one_bill():
    rows = (
        vote(1, "3.11", day=date(2026, 11, 20))
        + vote(2, "7", day=date(2026, 11, 21))
        + vote(3, "7", day=date(2026, 11, 21))
        + vote(4, "3.45", day=date(2026, 11, 22))
        + vote(5, "7", day=date(2026, 11, 23))
    )
    decisions, out = run(rows)
    assert [D(x["value"]) for x in out] == [D("3.45"), 7, D("3.45"), 7]
    db = N(execute=lambda *args: [("i", "m", date(2026, 11, 22), D("3.45"), D("3.45"), True)])
    b.check_existing(db, "a", "s", decisions)
    assert decisions["i", "m", "A"][0] == 7


def test_all_high_day_cannot_close_a_prior_period_on_normal_bill():
    rows = vote(1, "7", day=date(2026, 11, 20)) + vote(2, "3.45") + vote(3, "3.45")
    _, out = run(rows)
    assert [(x["sale_date"], x["value"]) for x in out] == [(str(DAY), "3.45")]
