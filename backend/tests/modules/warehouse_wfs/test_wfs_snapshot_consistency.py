"""A conflict on one order cannot change the bill by changing the input order."""

from collections import Counter
from contextlib import nullcontext
from datetime import date
from decimal import Decimal as D
from itertools import permutations
from types import SimpleNamespace

import pytest

from app.modules.warehouse_wfs import billing_mode as bm
from app.modules.warehouse_wfs import settled_basis as cost


def row(n="po", day="2026-12-03", fee="4.95", **kw):
    result = dict(
        item="i",
        sku="m",
        sale_date=day,
        value=fee,
        standard="3.45",
        evidence="ev" + n,
        low_price_applicable=True,
        _order=n,
        _qty="1",
        _amount=fee,
        _extra="0",
        _settled="2026-12-11",
        _account="a",
        _store="s",
        _origin="c",
    )
    return dict(result, **kw)


def choose(rows, groups=None):
    links = {bm.identity(r): ((groups or {}).get(r["_order"], "P"), D(1)) for r in rows}
    return bm.DailyRows(bm.decide(rows, links, "a", "s"), links, rows)


@pytest.mark.parametrize(
    "other",
    [
        dict(standard="4.95"),
        dict(low_price_applicable=False),
        dict(low_price_applicable=None),
        dict(standard="NaN"),
        dict(standard=None),
    ],
)
def test_disputed_po_is_not_a_vote_and_does_not_hide_valid_peer(other):
    x = row()
    y = row(evidence="other", _origin="second", **other)
    peer = row("good", "2026-12-04", "3.11")
    for pair in permutations([x, y]):
        assert not choose(pair)
    for order in permutations([x, y, peer]):
        result = choose(order)
        assert [(r["value"], r["sale_date"]) for r in result] == [("3.11", "2026-12-04")]
        assert not cost.period_adjustment(D(result[0]["value"]), D(result[0]["standard"]))
        assert result.decisions["i", "m", "P"][1] == 1


def test_same_basis_in_two_collections_cannot_break_a_tie():
    x = row()
    duplicate = row(standard="3.4500", evidence="ev2", _origin="second")
    assert len(choose([x, duplicate])) == 1
    assert not choose([x, duplicate, row("other", fee="5.10")])
    assert len(choose([x, row(_store="other", standard="5.10")])) == 1


@pytest.mark.parametrize(
    "already,expected",
    [
        ("6.52", ["05"]),
        ("4.95", ["04", "05"]),
        (None, ["03", "04", "05"]),
    ],
)
def test_preview_applies_same_period_and_duplicate_guard(monkeypatch, already, expected):
    from app.modules.base_data_linkage import plan
    from app.modules.warehouse_wfs import history_archive, operating_rates

    rows = [row(), row("other", "2026-12-04"), row("next", "2026-12-05", "3.11")]
    reference = choose(rows, {"next": "Q"})

    def read_only(statement, params):
        q = str(statement).strip()
        assert q.startswith("SELECT")
        if "ops_wfs_fee_detection_evidence" in q:
            return []
        assert "ops_wfs_operating_rates" in q
        assert (params["a"], params["s"]) == ("a", "s")
        return [] if already is None else [("i", "m", date(2026, 12, 3), D(already))]

    session = SimpleNamespace(execute=read_only)

    def restore(*args, _bill_sink):
        _bill_sink.extend(rows)
        return 0, 0

    def forbidden(*args, **kwargs):
        pytest.fail("Preview must not lock or write")

    idx = SimpleNamespace(coverage=Counter(), review_ok=set())
    monkeypatch.setattr(history_archive, "history_prices", lambda *a: nullcontext(idx))
    monkeypatch.setattr(plan, "restore_collection", restore)
    monkeypatch.setattr(bm, "load_bill_inputs", lambda *a: (reference.links, []))
    for name in ("index_lines", "books", "read"):
        monkeypatch.setattr(cost, name, lambda *a: {})
    monkeypatch.setattr(cost, "store_proof", forbidden)
    monkeypatch.setattr(operating_rates, "save_batch", forbidden)
    monkeypatch.setattr(operating_rates, "lock_sem_mart", forbidden, raising=False)
    result, _ = cost.archive_run(
        session, "a", ["c"], [("s", "i", "m")], date(2026, 12, 20), write=False
    )
    assert [r["sale_date"][-2:] for r in result["s"]] == expected
    assert result["s"] == list(bm.protected_days(session, "a", "s", reference))
