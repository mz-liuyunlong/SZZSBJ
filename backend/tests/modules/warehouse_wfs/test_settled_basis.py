from collections import defaultdict
from decimal import Decimal as D
from types import SimpleNamespace as N

import pytest

from app.modules.warehouse_wfs import history_archive as archive
from app.modules.warehouse_wfs import settled_basis as fees
from app.modules.warehouse_wfs.billing_mode import case_for_period, decide, observations
from app.modules.warehouse_wfs.operating_rates import PeriodRates, protected_cost


@pytest.mark.parametrize(
    "actual,expected",
    [
        ("4.01", "4.01"),
        ("3.01", "3.01"),
        ("3.45", None),
        ("0", None),
        ("-1", None),
        ("3.4501", None),
        ("3.4499", None),
        ("3.4498", "3.4498"),
        ("139.50", "139.50"),
    ],
)
def test_period(actual, expected):
    r = N(
        store_id="s",
        item_id="i",
        msku="sku",
        charged_base=D(actual),
        standard_base=D("3.45"),
        low_price_applicable=True,
    )
    res = PeriodRates([r])
    assert res["s", "i", "sku"] == (D(expected) if expected else None)


def proof(n="po", h=1, u="8.99", w="4.01"):
    return dict(
        ac="a",
        st="s",
        it="i",
        sk="sku",
        pn=n,
        customer="cust" + n,
        dt="2026-12-03",
        qty=D(h),
        debit=D(w),
        gross=D(h) * D(u),
        period="bill",
        sd="2026-12-11",
        bids=["b", "z"],
        net=0,
    )


def price(r):
    return dict(qty=r["qty"], day=r["dt"], customer=r["customer"], price=D("8.99"))


def test_example_sku_december_three():
    charges = [proof(str(n)) for n in range(8)] + [
        proof("ten", 10, w="40.05"),
        proof("seven", 7, w="28.04"),
    ]
    parts = {x["pn"]: x for x in charges}
    prices = {n: [price(x)] for n, x in parts.items()}
    prices["orphan"] = [price(proof("orphan"))]
    checked = fees.matched_daily_prices(parts, prices, 25, D("224.75"))
    assert len(checked) == 10 and sum(q for q, p in checked if p < 10) == 25
    r = fees.exact_base(D("3.01"), parts, 25, 25, D("224.75"))
    assert r == D("3.0068") and protected_cost(r, D(25), D(25))[1] == D("100.17")
    assert D("111.25") - r * 25 - 25 == D("11.08")
    assert fees.exact_base(D("3.01"), parts, 26, 25, D("224.75")) is None
    assert fees.exact_base(D("3.01"), parts, 25, 24, D("224.75")) is None
    assert fees.exact_base(D("3.45"), parts, 25, 25, D("224.75")) is None
    parts["ten"]["debit"] = D("45.05")
    assert fees.exact_base(D("3.01"), parts, 25, 25, D("224.75")) is None


def dataset(u="8.99"):
    r = proof(u=u)
    p = dict(price(r), price=D(u))
    d = dict(
        sales_qty=1,
        cost_quantity=1,
        sales_amount=D(u),
        wfs_low_price_surcharge_amount=int(D(u) < 10),
        basis=D("3.45"),
        sales_currency_code="USD",
        wfs_fee_currency_code="USD",
        wfs_fee_source="product_management",
        sample_qty=0,
    )
    return [{"po": [p]}, {"po": r}, d, {("i", "sku", "po"): ("bill", 1)}, {}, {"b"}, set()]


@pytest.mark.parametrize(
    "u,value", [("8.99", "3.01"), ("9.9999", "3.01"), ("10", "4.01"), ("10.01", "4.01")]
)
def test_no_alert_for_lower_or_double_deduction(u, value):
    args = dataset(u)
    rows = list(fees.supplement(*args))
    assert len(rows) == 1 and D(rows[0]["value"]) == D(value)
    _, candidate = fees.audit_candidate(rows)
    assert candidate.evidence_status == ("NO_OVERCHARGE" if D(u) < 10 else "OVERCHARGE_CANDIDATE")
    if D(u) < 10:
        decisions = decide(rows, args[3], "a", "s")
        assert case_for_period(candidate, N(unit_fee=D("3.45")), decisions, "i", "sku") is None


@pytest.mark.parametrize(
    "reason",
    [
        "owner",
        "qty",
        "wrong_day",
        "denied",
        "duplicate",
        "currency",
        "booked",
        "actual",
        "net",
        "wrong_fee",
        "customer",
        "period",
        "sample",
        "split",
        "lineage",
        "bad_price",
        "missing",
        "blocked",
    ],
)
def test_reject_conflicts(reason):
    args = dataset()
    prices, proofs, d, links, known, allowed, taken = args
    x = prices["po"][0]
    key = ("i", "sku", "po")
    if reason == "owner":
        x["customer"] = "another"
    if reason == "qty":
        x["qty"] = 2
    if reason == "wrong_day":
        x["day"] = "2026-12-02"
    if reason == "denied":
        known["b", "i", "sku"] = "blocked"
    if reason == "duplicate":
        prices["po"].append(x)
    if reason == "currency":
        d["sales_currency_code"] = "EUR"
    if reason == "booked":
        d["wfs_fee_source"] = "wfs_anomaly_period"
    if reason == "actual":
        d["wfs_fee_actual_total_amount"] = 2
    if reason == "net":
        d["sales_amount"] = D("10.00")
    if reason == "wrong_fee":
        d["wfs_low_price_surcharge_amount"] = 0
    if reason == "customer":
        proofs["po"]["customer"] = "another"
    if reason == "period":
        links[key] = ("other", 1)
    if reason == "sample":
        d["sample_qty"] = 1
    if reason == "split":
        taken.add(key)
    if reason == "lineage":
        d["source_lineage_json"] = {"wfs_order_surcharge_v1": {"state": "partial"}}
    if reason == "bad_price":
        x["price"] = D("10")
    if reason == "missing":
        prices.clear()
    if reason == "blocked":
        allowed.clear()
    assert not list(fees.supplement(*args))


def test_one_sample_is_not_a_voter():
    args = dataset("14.99")
    prices, proofs, d, links, known, allowed, taken = args
    known["b", "i", "sku"] = "recheck"
    d.update(
        sample_qty=1,
        gross_sales_qty=5,
        cost_quantity=5,
        sales_qty=4,
        sales_amount=D("59.96"),
        sample_amount=D("14.99"),
        gross_sales_amount=D("74.95"),
    )
    for n in "abc":
        prices[n] = [dict(prices["po"][0], customer="cust" + n)]
    rows = list(fees.supplement(*args))
    assert len(rows) == 1 and rows[0]["_order"] == "po" and rows[0]["_reason"] == "recheck"
    d["sample_amount"] = D("14.00")
    assert not list(fees.supplement(*args))


def test_unique_order_plurality_does_not_use_shipped_quantity():
    args = dataset()
    row = dict(next(fees.supplement(*args)), evidence="e")
    rows = [
        row,
        dict(row),
        dict(row, _order="second"),
        dict(row, _order="third", value="6.00", _amount="700", _qty="100"),
    ]
    links = {("i", "sku", r["_order"]): ("bill", D(r["_qty"])) for r in rows}
    decisions = decide(rows, links, "a", "s")
    assert D(observations(decisions, links, rows)[0]["value"]) == D("3.01")
    tied = [rows[0], rows[-1]]
    assert not observations(decide(tied, links, "a", "s"), links, tied)


@pytest.mark.parametrize(
    "issue",
    ["ok", "account", "timestamp", "item", "sku", "sample", "day", "currency", "two", "local"],
)
def test_relink_without_current_listing(issue):
    r = dict(
        ac="a",
        st="s",
        it="i",
        sk="sku",
        stored_item="i",
        pn="po",
        oid="oid",
        lid="old",
        clean=issue != "sample",
        os="9",
        qty=1,
        cur=False,
        day="2026-12-03",
        epoch="1796328000",
        ls="local",
        mode=None,
        provider=None,
        price=None,
        ref_id=None,
        customer="cust",
        can_relink=True,
        unique_scope=True,
    )
    v = ("po", "sku", "2026-12-03", 1, D(1796328000), "", "", D("9.99"))
    if issue == "timestamp":
        r["epoch"] = "1796328001"
    if issue == "item":
        r["provider"] = "bad"
    if issue == "sku":
        r["sk"] = "other"
    if issue == "local":
        r["ls"] = "not_this_sku"
    if issue == "day":
        r["day"] = "2026-11-29"
    if issue == "currency":
        v = v[:-1] + (None,)
    owners = frozenset(["other" if issue == "account" else "a"])
    alts = {("new", v, "cust", owners)}
    if issue == "two":
        alts.add(("another", v, "cust", owners))
    seq, _ = archive.relink_retired(
        [r],
        {("s", "oid"): alts},
        defaultdict(set),
        defaultdict(set),
        {"s": {"a"}},
        "2026-12-21",
        {("a", "s", "i", "sku", "2026-12-03"): (1, D("9.99"), 1, "local")},
        {},
    )
    assert bool(seq[0].get("archive_checked")) == (issue == "ok")


def test_pause_blocks_both_writer_entries(monkeypatch):
    from app.modules.base_data_linkage import release_policy

    monkeypatch.setattr(release_policy, "allow_wfs_period_write", lambda: False)
    with pytest.raises(RuntimeError, match="WFS_PERIOD_PAUSED"):
        fees.archive_run(None, "a", [], [], "2026-12-20", write=True)
    with pytest.raises(RuntimeError, match="WFS_PERIOD_PAUSED"):
        fees.store_proof(None, [])


def test_preview_reconciles_no_alert_and_preserves_scope(monkeypatch):
    from contextlib import contextmanager

    from app.modules.base_data_linkage import plan
    from app.modules.warehouse_wfs import billing_mode, operating_rates
    from app.modules.warehouse_wfs.split_bills import BillMap

    args = dataset()
    idx = archive.Archive()
    key = ("a", "s", "i", "sku")
    idx.checked_prices[(*key, "po")] = args[0]["po"]
    seen = []

    @contextmanager
    def source(session, keys, until):
        assert keys == [key] and until == "2026-12-20"
        yield idx

    def read_collection(session, account, cid, *, _bill_sink):
        seen.append(cid)
        assert not _bill_sink
        return 0, 0

    def forbidden(*args, **kw):
        pytest.fail("no writes in a preview")

    lk = BillMap()
    lk.update(args[3])
    db = N(execute=lambda *a, **k: [])
    monkeypatch.setattr(archive, "history_prices", source)
    monkeypatch.setattr(plan, "restore_collection", read_collection)
    monkeypatch.setattr(fees, "books", lambda *a: {(*key, "2026-12-03"): args[2]})
    monkeypatch.setattr(fees, "read", lambda *a: {(*key, "2026-12-03"): args[1]})
    monkeypatch.setattr(billing_mode, "load_bill_inputs", lambda *a: (lk, []))
    monkeypatch.setattr(fees, "store_proof", forbidden)
    monkeypatch.setattr(operating_rates, "save_batch", forbidden)
    rows, summary = plan.preview_archived_collections(db, "a", ["b", "b"], [key[1:]], "2026-12-20")
    assert seen == ["b"] and len(rows["s"]) == 1
    assert rows["s"][0]["value"] == "3.01" and summary["独立复核_missing"] == 1


def test_each_retired_po_once():
    idx = archive.Archive()
    key = ("a", "s", "i", "sku", "po")
    idx.past[key] = ([price(proof())], proof())
    assert len(fees.retired_sales(idx)) == 1
    assert fees.index_lines(idx)[(*key[:-1], "2026-12-03")]["po"][0]["price"] == D("8.99")
    idx.checked_prices[key] = [price(proof())]
    with pytest.raises(ValueError, match="DUPLICATE_HISTORICAL"):
        fees.index_lines(idx)
