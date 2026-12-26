from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.modules.warehouse_wfs import lingxing_order_price as price
from app.modules.warehouse_wfs import order_surcharge as lp

DAY = date(2026, 12, 3)
K = ("test-store", "item", "TEST-SKU-A")


def line(po, qty=1, unit="8.99", **kwargs):
    row = dict(
        st=K[0],
        it=K[1],
        sk=K[2],
        pn=po,
        oid=po,
        lid="line",
        day=DAY,
        qty=D(qty),
        price=D(unit) if unit is not None else None,
    )
    row.update(kwargs)
    return row


def db_for(rows):
    db = MagicMock()
    db.execute.return_value.mappings.return_value = rows
    return db


def charge(rows, qty, old=None, *, standard=True, disputed=False):
    data = lp.load_day(
        db_for(rows), "ac", DAY, [dict(store_id=K[0], item_id=K[1], msku=K[2], sales_qty=D(qty))]
    )
    return lp.decide(daily(qty), data.get(K), standard, old, disputed)


def daily(qty):
    return dict(
        sales_qty=D(qty),
        cost_quantity=D(qty),
        sales_amount=D("8.99") * qty,
        sample_qty=D(0),
        platform_code="10008",
        sales_currency_code="USD",
    )


@pytest.mark.parametrize(
    "unit,income,qty,expected",
    [
        ("9.99", "10.69", 1, 1),
        ("9.99", "15.60", 1, 1),
        ("8.99", "10.02", 1, 1),
        ("8.99", "95.85", 10, 10),
        ("9.999999", "12.00", 1, 1),
        ("10.000000", "9.50", 1, 0),
        ("10.01", "8.99", 1, 0),
        ("12.00", "6.00", 2, 0),
    ],
)
def test_uses_original_provider_price(unit, income, qty, expected):
    x = price.from_order(
        {"amount_currency": "USD", "status": 9},
        {
            "unit_price_amount": unit,
            "sales_revenue_amount": income,
            "quantity": qty,
            "item_price_amount": "1",
        },
    )
    assert x == D(unit)
    fee, proof = charge([line("a", qty, x)], qty)
    assert fee == expected and proof["state"] == "complete"
    assert lp.checked_extra(dict(daily(qty), source_lineage_json={lp.PROOF: proof})) == fee


@pytest.mark.parametrize("bad", [None, "", 0, -1, "NaN", "inf", "null", "USD 9.99", False])
def test_no_revenue_fallback(bad):
    assert (
        price.from_order(
            {"amount_currency": "USD"},
            {"unit_price_amount": bad, "sales_revenue_amount": 9, "item_price_amount": 9},
        )
        is None
    )


@pytest.mark.parametrize(
    "row",
    [
        {},
        {"amount_currency": "CNY"},
        {"amount_currency": "USD", "status": 7},
        {"amount_currency": "USD", "platform_code": "10001"},
        {"amount_currency": "USD", "platform_info": {"cancel_time": 123}},
    ],
)
def test_invalid_context(row):
    assert price.from_order(row, {"unit_price_amount": "9.99"}) is None


def test_example_sku_day_reconciliation():
    rows = [line(str(i)) for i in range(8)] + [line("a", 7), line("b", 10)]
    fee, proof = charge(rows, 25)
    assert fee == 25 and proof["state"] == "complete"
    old = dict(
        daily(25),
        wfs_fee_currency_code="USD",
        wfs_fee_source="product_management",
        wfs_fee_expected_unit_amount=D("4.45"),
        wfs_fee_expected_total_amount=D("86.25"),
        wfs_low_price_surcharge_amount=D(25),
        wfs_fee_total_amount=D("111.25"),
    )
    for _ in range(2):
        fee, proof = charge(rows + [line("extra")], 25, old)
        assert proof["state"] == "retained" and proof["hold"] == "order_quantity_exceeds_sales"
        assert D("86.25") + fee == D("111.25")
        old["source_lineage_json"] = {lp.PROOF: proof}
    assert charge(rows + [line("extra")], 25)[1]["state"] == "partial"


def test_mixed_same_order_and_exemption():
    rows = [line("a", 2, "9.99"), line("a", 3, "10", lid="other")]
    assert charge(rows, 5)[0] == 2
    assert charge(rows, 5, standard=False)[0] == 0
    assert charge(rows, 5, disputed=True)[0] == 0
    assert charge([line("a"), line("a")], 2)[1]["state"] == "partial"


def resolve(rows):
    fact = SimpleNamespace(
        id="uuid",
        collection_id="c",
        store_id=K[0],
        source_account_ref="ac",
        source_type="lingxing_profit_order_v2",
        currency_code="USD",
        settlement_date=DAY,
        msku=K[2],
        platform_order_no="a",
        sales_num=D(2),
        item_id=K[1],
    )
    return price.settlement_prices(
        db_for(rows), facts=[fact], collection_id="c", source_account_ref="ac", store_id=K[0]
    )


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [line("a")],
        [line("a", 2, None)],
        [line("a", 2, it="other")],
        [line("a", 2, day=date(2026, 12, 4))],
        [line("a"), line("a")],
        [line("a"), line("a", lid="other", unit="10")],
        [line("a"), line("a", lid="other", oid="other")],
    ],
)
def test_no_false_comparison(rows):
    assert resolve(rows) == {}


def test_ordinary_445_is_not_overcharge():
    from app.modules.product_management.calculations import wfs_low_price_surcharge_usd

    unit = resolve([line("a", 2)])["uuid"]
    extra = wfs_low_price_surcharge_usd(unit, standard_item=True)
    assert D("4.45") - extra == D("3.45")
    assert D("4.01") - extra < D("3.45")
    assert charge([line("a", 2)], 2)[0] == 2


def test_legacy_linked_order_price():
    import json

    row = dict(
        store_id=K[0],
        global_order_no="a",
        platform_order_no="a",
        global_purchase_time=1796342400,
        amount_currency="USD",
        item_info=[
            dict(
                order_item_no="line",
                item_id="item",
                msku=K[2],
                quantity=1,
                unit_price_amount="8.99",
                sales_revenue_amount="10.02",
            )
        ],
    )
    fact = line("a", 1, None, ref_id="r")

    def run(raw):
        db = MagicMock()
        db.execute.side_effect = [
            db_for([fact]).execute.return_value,
            [("r", json.dumps({"data": raw}))],
        ]
        return price.day_prices(db, "ac", DAY, {K})[K][0]

    assert run([row]) == [(D(1), D("8.99"))]
    assert not run([dict(row, store_id="other")])
    assert not run([dict(row, global_purchase_time=1796000000)])
    assert not run([row, dict(row, item_info=[dict(row["item_info"][0], unit_price_amount="10")])])


@pytest.mark.parametrize(
    "raw,charged,abnormal,unknown",
    [
        ("8.99", "4.01", False, False),
        ("9.99", "4.45", False, False),
        ("10.00", "4.45", True, False),
        ("9.99", "4.90", True, False),
        (None, "4.45", False, True),
    ],
)
def test_settlement_detection_uses_order_price(raw, charged, abnormal, unknown):
    from app.modules.warehouse_wfs.anomaly_detection import WfsStandardFee, detect_wfs_anomalies
    from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow, resolve_wfs_fees

    unit = resolve([line("a", 2, raw)]).get("uuid")
    row = SettlementFeeRow(
        "ac",
        K[0],
        K[2],
        "a",
        D(2),
        D(0),
        D(charged) * 2,
        DAY.isoformat(),
        "line",
        "verified_wfs",
        unit,
    )
    standard = WfsStandardFee(
        "ac",
        K[0],
        K[2],
        D("3.45"),
        "product_management_rule",
        "v1",
        low_price_surcharge_applicable=True,
    )
    result = detect_wfs_anomalies(
        resolve_wfs_fees([row], min_sample_units=1), [standard], as_of=DAY, min_sample_units=1
    )
    assert bool(result.candidates) == abnormal
    assert bool(result.unresolved_price) == unknown
    if unknown:
        assert not result.normal_evidence
    if abnormal:
        assert result.candidates[0].unit_overcharge == D(charged) - (
            D("3.45") if raw == "10.00" else D("4.45")
        )
