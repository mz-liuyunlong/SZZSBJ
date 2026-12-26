from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as N
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.modules.base_data_linkage import plan, release_policy
from app.modules.base_data_linkage.replay_guard import check_wfs
from app.modules.warehouse_wfs import operating_rates as rates
from app.modules.warehouse_wfs import order_surcharge as lp
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.settlement_repository import WfsSettlementRepository


def daily(qty, amount):
    return dict(
        sales_qty=D(qty),
        sales_amount=D(amount),
        sample_qty=D(0),
        cost_quantity=D(qty),
        sales_currency_code="USD",
        platform_code="10008",
    )


@pytest.mark.parametrize(
    "lines,expected",
    [
        ([(1, "9.99"), (1, "10")], 1),
        ([(1, "8"), (1, "12")], 1),
        ([(1, "9.99999"), (1, "11.01")], 1),
        ([(2, "9.99"), (1, "10.01")], 2),
        ([(1, "10")], 0),
        ([(1, "10.01")], 0),
        ([(3, "9")], 3),
        ([(201, "8.99")], 201),
    ],
)
def test_order_totals(lines, expected):
    prices = [(D(q), D(p)) for q, p in lines]
    qty = sum(q for q, p in prices)
    row = daily(qty, sum(q * p for q, p in prices))
    for order in (prices, list(reversed(prices))):
        extra, proof = lp.decide(row, (order, len(prices)), True)
        assert extra == expected and proof["state"] == "complete"
        assert lp.checked_extra(dict(row, source_lineage_json={lp.PROOF: proof})) == extra
        assert lp.decide(row, (order, len(prices)), False)[0] == 0
    assert lp.decide(daily(0, 0), ([], 0), True)[0] == 0


def test_missing_keeps_only_same_day_booking_once():
    row = daily(2, 18)
    old = dict(
        row,
        wfs_fee_source="product_management",
        wfs_fee_currency_code="USD",
        wfs_low_price_surcharge_amount=D(2),
        wfs_fee_expected_total_amount=D("6.90"),
        wfs_fee_total_amount=D("8.90"),
    )
    one = ([(D(1), D(9))], 2)
    for _ in range(2):
        fee, proof = lp.decide(row, one, True, old)
        assert fee == 2 and proof["state"] == "retained"
        old["source_lineage_json"] = {lp.PROOF: proof}
    assert lp.decide(row, ([(D(1), D(8)), (D(1), D(10))], 2), True, old)[0] == 1
    assert lp.decide(row, one, True)[0] == 1
    assert lp.decide(row, one, True, dict(old, sales_amount=D(20)))[0] == 1
    assert lp.decide(row, one, True, dict(old, wfs_fee_total_amount=D(99)))[0] == 1
    assert lp.decide(row, one, None)[1]["state"] == "partial"
    assert lp.decide(row, one, True, disputed=True)[0] == 0
    assert lp.decide(row, ([(D(2), D(8))], 1), True)[1]["state"] == "partial"
    assert (
        lp.decide(
            row,
            ([(D(1), D(9))], 2),
            True,
            dict(
                old,
                wfs_low_price_surcharge_amount=D(1),
                wfs_fee_total_amount=D("7.90"),
                source_lineage_json={lp.PROOF: {"state": "partial"}},
            ),
        )[1]["state"]
        == "partial"
    )


def test_duplicate_snapshot_is_not_an_extra_order():
    d = date(2026, 12, 1)
    a, b = (1, "a", D(2), d), (2, "b", D(2), d)
    for bad in [[a, a], [a, None], [], [b]]:
        assert lp.consolidate({"n": bad}, {"a": D(9)}) == ([], 1)
    assert lp.consolidate({"n": [a, b]}, {"a": D(9), "b": D(9)}) == ([(D(2), D(9))], 1)
    assert lp.consolidate({"n": [a, b], "other": [a]}, {"a": D(9), "b": D(10)}) == (
        [(D(2), D(9))],
        2,
    )


def test_period_replay_mixed_and_double_charge():
    row = dict(
        daily(2, 18),
        source_account_ref="a",
        business_date_la="2026-12-01",
        store_id="s",
        item_id="i",
        msku="m",
        wfs_fee_source="wfs_anomaly_period",
        wfs_fee_currency_code="USD",
        wfs_fee_total_amount=D(11),
        wfs_fee_unit_amount=D("5.5"),
        wfs_low_price_surcharge_amount=D(1),
    )
    _, proof = lp.decide(row, ([(D(1), D(8)), (D(1), D(10))], 2), True)
    row.update(source_lineage_json={lp.PROOF: proof})
    rates = {("s", "i", "m"): D(5)}
    check_wfs([row], [row], rates)
    with pytest.raises(ValueError):
        check_wfs(
            [row],
            [
                dict(
                    row,
                    wfs_low_price_surcharge_amount=D(2),
                    wfs_fee_unit_amount=D(6),
                    wfs_fee_total_amount=D(12),
                )
            ],
            rates,
        )


@pytest.mark.parametrize("status", ["STALE", "current"])
@pytest.mark.parametrize(
    "fee,valid",
    [
        ("4.45", True),
        ("4.01", True),
        ("5.45", True),
        ("4.45", False),
        ("5.45", False),
    ],
)
def test_surcharge_once(monkeypatch, status, fee, valid):
    day = date(2026, 12, 1)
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
    actual = D(fee)
    diff = actual - D("4.45")
    if status == "current":
        status = "OVERCHARGE_CANDIDATE" if diff > 0 else "NO_OVERCHARGE"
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
        actual_unit_fee=actual,
        standard_unit_fee=D("4.45"),
        sample_units=D(2),
        sample_orders=1,
        mode_count=1,
        unit_fee_diff=max(diff, 0),
        theoretical_overcharge=2 * max(diff, 0),
        net_sample_difference=2 * diff,
        standard_fee_source="product_management_rule",
        latest_settlement_date=day,
        rule_version="walmart_wfs_low_price_v1:v1",
        business_as_of_date=day,
    )
    db = Mock()
    db.scalar.return_value = c
    db.scalars.return_value = [e]
    db.execute.return_value = [("i", "m", day, D("3.45"))] if valid else []
    row = SettlementFeeRow(
        "a",
        "s",
        "m",
        "n",
        D(2),
        D(0),
        actual * 2,
        day.isoformat(),
        "line",
        "verified_wfs",
        D("9.99"),
    )
    order = N(day=day, qty=D(2), settlement_date=day, actual_fee_amount=actual * 2)
    monkeypatch.setattr(release_policy, "allow_wfs_period_write", lambda: True)
    monkeypatch.setattr(WfsSettlementRepository, "list_rows", lambda *a, **kw: [row])
    monkeypatch.setattr(rates, "matched_orders", lambda *a: {("i", "m", "n"): order})
    saved = []
    monkeypatch.setattr(rates, "save_batch", lambda *a: saved.extend(a[-1]) or len(saved))
    assert plan.restore_collection(db, "a", c.id) == (int(valid), int(not valid))
    if valid:
        (r,) = saved
        assert D(r["standard"]) == D("3.45")
        assert D(r["value"]) == actual - 1
        assert (D(r["value"]) > D(r["standard"])) == (diff > 0)
        base = max(D(r["value"]), D(r["standard"]))
        assert rates.protected_cost(base, D(2), D(2))[1] == max(actual, D("4.45")) * 2


@pytest.mark.parametrize(
    "amt,parts",
    [
        ("10", [(1, "10")]),
        ("20", [(2, "10")]),
        ("30", [(1, "10"), (2, "10")]),
        ("20.01", [(1, "10.01"), (1, "10")]),
    ],
)
def test_10_is_never_low_even_if_previously_surcharged(amt, parts):
    qty = sum(x[0] for x in parts)
    row = daily(qty, amt)
    old = dict(
        row,
        wfs_fee_source="product_management",
        wfs_fee_currency_code="USD",
        wfs_fee_expected_total_amount=D("3.45") * qty,
        wfs_fee_total_amount=D("4.45") * qty,
        wfs_low_price_surcharge_amount=D(qty),
    )
    evidence = ([(D(n), D(p)) for n, p in parts], len(parts))
    fee, proof = lp.decide(row, evidence, True, old)
    assert fee == 0 and proof["state"] == "complete"


def test_pending_second_sync_same_proof():
    row = daily(3, 29)
    evidence = ([(D(1), D(9))], 3)
    first = lp.decide(row, evidence, True)
    old = dict(
        row,
        wfs_fee_source="product_management",
        wfs_fee_currency_code="USD",
        wfs_fee_expected_total_amount=D("10.35"),
        wfs_fee_total_amount=D("11.35"),
        wfs_low_price_surcharge_amount=D(1),
        source_lineage_json={lp.PROOF: first[1]},
    )
    assert lp.decide(row, evidence, True, old) == first
    assert lp.decide(row, ([(D(1), D(9)), (D(1), D(8)), (D(1), D(12))], 3), True, old)[0] == 2
