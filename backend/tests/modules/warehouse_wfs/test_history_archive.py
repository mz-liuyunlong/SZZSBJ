from collections import defaultdict
from datetime import UTC
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from app.modules.warehouse_wfs import history_archive as a

DAY = "2026-12-03"
KEY = ("s", "order", "line")
PO = ("account", "s", "i", "sku", "po")
VERSION = ("po", "sku", DAY, 1, D(1796328000), "local", "", D("9.99"))


def fact(**kw):
    return dict(
        dict(
            ac="account",
            st="s",
            it="i",
            sk="sku",
            pn="po",
            oid="order",
            lid="line",
            clean=True,
            os="9",
            qty=1,
            cur=True,
            day=DAY,
            epoch="1796328000000",
            ls="local",
            mode="listing_local_sku_unique",
            provider="",
            price=None,
            ref_id=None,
            customer="customer",
        ),
        **kw,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"clean": False},
        {"os": "7"},
        {"os": "cancelled"},
        {"qty": 2},
        {"it": ""},
        {"day": ""},
        {"provider": "other"},
        {"ls": "other"},
        {"mode": "unverified"},
        {"epoch": None},
        {"qty": D("1.1")},
        {"epoch": "1"},
        {"price": "10.00"},
        {"pn": "wrong"},
        {"sk": "wrong"},
    ],
)
def test_wrong_identity(changes):
    assert a.verified_price(fact(**changes), {VERSION}, set(), {"account"}) is None


def test_no_cross_account_or_conflicting_versions():
    for versions, owners, stores in [
        ({VERSION}, {"other"}, {"account"}),
        ({VERSION}, set(), {"account", "other"}),
        ({VERSION, VERSION[:-1] + (10,)}, set(), {"account"}),
        (set(), set(), {"account"}),
    ]:
        assert a.verified_price(fact(), versions, owners, stores) is None


@pytest.mark.parametrize("amount", ["9.99", "10.00", "10.01", "8.990001"])
def test_amount_is_not_revenue(amount):
    data = [
        dict(
            store_id="s",
            global_order_no="order",
            global_purchase_time=1796328000,
            amount_currency="USD",
            item_info=[
                dict(
                    msku="sku",
                    order_item_no="line",
                    unit_price_amount=amount,
                    quantity=1,
                    local_sku="local",
                    platform_order_no="po",
                    sales_revenue_amount="15.90",
                )
            ],
        )
    ]
    v, seen = defaultdict(set), defaultdict(set)
    a.add_page(data + data, [], {KEY}, v, seen)
    assert len(v[KEY]) == 1
    assert a.verified_price(fact(), v[KEY], seen[KEY], {"account"}) == D(amount)


def get_archive(rows, totals=(1, D("9.99"), 1), **changes):
    proof = dict(
        dict(
            customer="customer",
            qty=1,
            period="bill",
            sd="2026-12-04",
            batches=["batch"],
            fee=D("4.01"),
        ),
        **changes,
    )
    return a.reconcile(
        rows,
        {PO: proof},
        {PO[:4] + (DAY,): totals},
        {"s": {"account"}},
        {KEY: {VERSION}},
        defaultdict(set),
    )


def test_current_priority():
    idx = get_archive([fact()])
    assert idx.price("account", fact()) == D("9.99")
    assert idx.price("account", fact(ref_id="other")) is None
    assert idx.price("other", fact()) is None
    assert idx.price("account", fact(price=D("10"))) == 10
    assert not idx.past
    assert not get_archive([fact(), fact()]).prices


def test_exact_retired_line_only_once():
    idx = get_archive([fact(cur=False)] * 3)
    assert len(idx.past[PO][0]) == 1
    out = {}
    idx.append_matches(out, "account", "s", "wrong")
    assert not out
    idx.append_matches(out, "account", "s", "batch")
    assert out[PO[2:]].qty == 1
    assert out[PO[2:]].actual_fee_amount == D("4.01")


@pytest.mark.parametrize("changes", [{"customer": "other"}, {"qty": 2}, {"sd": "2026-12-01"}])
def test_wrong_charge(changes):
    assert not get_archive([fact(cur=False)], **changes).past


@pytest.mark.parametrize("totals", [(2, D("9.99"), 1), (1, D("9.99"), 0), (1, D(11), 1)])
def test_no_partial_retired_day(totals):
    assert not get_archive([fact(cur=False)], totals).past


def test_txn_scoping():
    obj = SimpleNamespace(info={}, get_transaction=lambda: 1)
    assert a.active(obj) is None
    obj.info["_wfs_archive"] = (2, a.Archive())
    with pytest.raises(RuntimeError):
        a.active(obj)


def test_archive_writer_obeys_release(monkeypatch):
    from app.modules.base_data_linkage import plan, release_policy

    monkeypatch.setattr(release_policy, "allow_wfs_period_write", lambda: False)
    with pytest.raises(RuntimeError, match="WFS_PERIOD_PAUSED"):
        plan.restore_archived_collections(None, "account", [], [], DAY)


def test_historical_price_can_confirm_booked_extra_but_cannot_vote():
    idx = a.reconcile(
        [fact(cur=False)],
        {},
        {PO[:4] + (DAY,): [1, D("9.99"), 1]},
        {"s": {"account"}},
        {KEY: {VERSION}},
        defaultdict(set),
    )
    assert idx.daily[PO][0]["price"] == D("9.99") and not idx.past
    out = {}
    idx.append_matches(out, "account", "s", "batch")
    assert not out


@pytest.mark.parametrize(
    "reason",
    [
        "ok",
        "active",
        "dirty",
        "conflict",
        "account",
        "item",
        "epoch",
        "order",
        "cutoff",
        "sample",
        "price",
        "two_lines",
        "customer",
        "qty",
        "currency",
        "day",
        "old_ambiguous",
        "source",
    ],
)
def test_retired_native_alias(reason):
    r = fact(cur=False, can_relink=True, lid="old")
    if reason == "active":
        r["cur"] = True
    if reason == "dirty":
        r["can_relink"] = False
    if reason == "sample":
        r["clean"] = False
    if reason == "item":
        r["provider"] = "else"
    if reason == "epoch":
        r["epoch"] = "1796328001"
    if reason == "order":
        r["pn"] = "else"
    if reason == "qty":
        r["qty"] = 2
    if reason == "source":
        r["ref_id"] = "bad"
    if reason == "day":
        r["day"] = "2026-11-30"
    if reason == "price":
        r["price"] = D("9.99")
    owners = frozenset(["other" if reason == "account" else "account"])
    customer = "bad" if reason == "customer" else "customer"
    v = VERSION if reason != "currency" else VERSION[:-1] + (None,)
    alt = {("new", v, customer, owners)}
    if reason == "two_lines":
        alt.add(("other", v, customer, owners))
    if reason == "conflict":
        alt.add(("new", v[:-1] + (D("10"),), customer, owners))
    until = "2026-12-02" if reason == "cutoff" else DAY
    versions, seen = defaultdict(set), defaultdict(set)
    rows = [r] + ([dict(r, lid="more")] if reason == "old_ambiguous" else [])
    seq, _ = a.relink_retired(rows, {KEY[:2]: alt}, versions, seen, {"s": {"account"}}, until)
    assert ("archive_lid" in seq[0]) == (reason == "ok")
    assert "archive_lid" not in r
    assert bool(versions) == (reason == "ok")


def test_retired_timestamp_recovery_and_day_proof():
    from datetime import datetime

    ts = int(datetime(2026, 12, 4, 3, tzinfo=UTC).timestamp())
    r = fact(cur=False, can_relink=True, lid="old", epoch=ts, day="2026-12-04")
    value = VERSION[:4] + (ts,) + VERSION[5:]
    versions, seen = defaultdict(set), defaultdict(set)
    stores = {"s": {"account"}}
    out, _ = a.relink_retired(
        [r],
        {KEY[:2]: {("new", value, "customer", frozenset())}},
        versions,
        seen,
        stores,
        "2026-12-05",
    )
    assert out[0]["day"] == DAY and r["day"] == "2026-12-04"
    proof = {PO: dict(customer="customer", sd="2026-12-07", qty=1)}
    for h in (1, 2):
        days = {PO[:4] + (DAY,): (h, D("9.99"), 1)}
        result = a.reconcile(out, proof, days, stores, versions, seen)
        assert bool(result.past) == (h == 1)
        assert bool(result.daily) == (h == 1)


def test_archive_no_phantom_hits():
    src = defaultdict(set)
    out = a.reconcile([fact(cur=False)], {}, {}, {"s": {"account"}}, src, defaultdict(set))
    assert not src and not out.past and out.reasons["缺原始行"] == 1
