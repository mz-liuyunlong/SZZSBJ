"""结算利润层一（纯计算，不连库）：方案 v0.8 §7 SP-1 测试清单里不涉及数据库的各条。合成数据。"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest

from app.modules.settlement_profit.order_review.rules import BillRow
from app.modules.settlement_profit.store_month import bill_types
from app.modules.settlement_profit.store_month.allocate import (
    PriceFormula,
    Snapshot,
    largest_remainder,
    monthly_new_reviews,
    review_accelerator_weights,
)
from app.modules.settlement_profit.store_month.compute import (
    GAP_LAYER2,
    GAP_NON_USD,
    OrderLineIn,
    PeriodIn,
    StoreMonthInputs,
    WfsLineIn,
    compute,
)
from app.modules.settlement_profit.store_month.reserves import RELEASED, WITHHELD, reserve_amounts

STORE = "990000000000000001"
MONTH = date(2026, 10, 1)
P1 = PeriodIn("2026-10-21", date(2026, 10, 21), date(2026, 10, 6), date(2026, 10, 19), D("7.10"))
P2 = PeriodIn("2026-11-04", date(2026, 11, 4), date(2026, 10, 20), date(2026, 11, 2), D("7.20"))


def bill(
    desc: str,
    amount: str,
    *,
    period: PeriodIn = P1,
    ttype: str = "Adjustment",
    atype: str = "Fee/Reimbursement",
    order: str | None = None,
    gtin: str | None = None,
) -> BillRow:
    return BillRow(
        transaction_type=ttype,
        transaction_description=desc,
        amount_type=atype,
        amount=D(amount),
        currency_code="USD",
        ship_qty=None,
        customer_order_no=order,
        customer_order_line_no="1" if order else None,
        purchase_order_no=None,
        purchase_order_line_no=None,
        partner_gtin=gtin,
        partner_item_id=None,
        fulfillment_type=None,
        posted_date=period.report_date,
        report_key=period.key,
        report_date=period.report_date,
    )


def sale(order: str, price: str, commission: str, *, period: PeriodIn = P1) -> list[BillRow]:
    return [
        bill("Purchase", price, period=period, ttype="Sale", atype="Product Price", order=order),
        bill(
            "Purchase",
            commission,
            period=period,
            ttype="Sale",
            atype="Commission on Product",
            order=order,
        ),
    ]


def line(
    item: str | None,
    sales: str,
    commission: str,
    *,
    period: PeriodIn = P1,
    cost_usd: str | None = "3",
    cost_cny: str | None = "21",
    msku: str | None = "SYN-A",
    qty: str = "1",
) -> OrderLineIn:
    amounts = {"sales_usd": D(sales), "commission_usd": D(commission)}
    return OrderLineIn(
        period_key=period.key,
        item_id=item,
        msku=msku,
        sku="SKU-" + (item or "X"),
        owner_id="owner-1",
        line_kind="sale",
        quantity=D(qty),
        amounts=amounts,
        settlement_amount_usd=D(sales) + D(commission),
        purchase_cny=None if cost_cny is None else D(cost_cny),
        head_cny=None,
        last_leg_cny=None,
        cost_total_cny=None if cost_cny is None else D(cost_cny),
        cost_total_usd=None if cost_usd is None else D(cost_usd),
    )


def inputs(**changes) -> StoreMonthInputs:
    base = dict(
        store_id=STORE,
        bill_month=MONTH,
        periods=[P1],
        order_lines=[],
        bill_rows={P1.key: []},
        settlement_wfs=[],
        storage_wfs={},
        inbound_wfs=[],
        sem=[],
        ads=None,
        snapshots=[],
    )
    base.update(changes)
    return StoreMonthInputs(**base)


def by_item(out):
    return {(i.item_id, i.msku if i.item_id is None else None): i.values for i in out.items}


# --------------------------------------------------------------------------- 分摊


def test_largest_remainder_sums_to_the_cent_and_is_stable():
    for total in (D("-10.00"), D("100.01"), D("0.07"), D("12.3456")):
        shares = largest_remainder(total, {"a": D(1), "b": D(1), "c": D(1)})
        assert sum(shares.values()) == total
        assert shares == largest_remainder(total, {"c": D(1), "b": D(1), "a": D(1)})
    assert largest_remainder(D("5"), {"a": D(0)}) == {}


# --------------------------------------------------------------------------- 订单行汇总


def test_order_lines_sum_per_column_and_missing_cost_is_not_zero():
    out = compute(
        inputs(
            order_lines=[
                line("111", "20", "-3"),
                line("111", "10", "-1.5", cost_usd=None, cost_cny=None),
                line("222", "5", "-0.75", qty="2"),
            ],
            bill_rows={
                P1.key: sale("O1", "20", "-3") + sale("O2", "10", "-1.5") + sale("O3", "5", "-0.75")
            },
        )
    )
    rows = by_item(out)
    a = rows[("111", None)]
    assert a["sales_usd"] == D("30") and a["commission_usd"] == D("-4.5")
    assert a["cost_total_usd"] == D("3") and a["cost_incomplete_lines"] == 1  # 空货本不当 0、计数
    assert "cost_incomplete" in a["flags"]
    assert a["settlement_profit_usd"] == D("30") - D("4.5") - D("3")
    assert rows[("222", None)]["quantity"] == D("2")
    assert out.reconcile[0].values["status"] == "ok"


def test_line_without_item_id_lands_once_by_msku():
    out = compute(
        inputs(
            order_lines=[line(None, "10", "-1", msku="SYN-X"), line(None, "4", "-1", msku="SYN-X")],
            bill_rows={P1.key: sale("O1", "10", "-1") + sale("O2", "4", "-1")},
        )
    )
    rows = by_item(out)
    assert list(rows) == [(None, "SYN-X")]
    assert rows[(None, "SYN-X")]["sales_usd"] == D("14")
    assert "unmatched_item" in rows[(None, "SYN-X")]["flags"]


def test_two_periods_with_different_rates_are_mixed_and_cny_adds_up_per_period():
    out = compute(
        inputs(
            periods=[P1, P2],
            order_lines=[
                line("111", "10", "0", cost_cny="7"),
                replace(line("111", "10", "0", period=P2, cost_cny="7"), sku="SECOND"),
            ],
            bill_rows={P1.key: sale("O1", "10", "0"), P2.key: sale("O2", "10", "0", period=P2)},
        )
    )
    row = by_item(out)[("111", None)]
    [a, b] = [rec.values["detail"]["period_items_v1"][0] for rec in out.reconcile]
    assert b["sku"] == "SECOND" and a["sku"] != "SECOND"
    assert (
        D(a["settlement_profit_cny"]) + D(b["settlement_profit_cny"])
        == row["settlement_profit_cny"]
    )
    assert row["fx_status"] == "mixed" and row["fx_rate"] is None
    # 各期按自己的汇率折：收入 10 × 7.10 − 货本 7 元 + 10 × 7.20 − 7 元（不拿一个月汇率重折）
    assert row["settlement_profit_cny"] == D("10") * D("7.10") - 7 + D("10") * D("7.20") - 7
    assert row["cost_total_cny"] == D("14") and row["cost_total_usd"] == D("6")


def test_layer_one_leaves_company_cost_and_net_profit_empty():
    out = compute(
        inputs(order_lines=[line("111", "10", "-1")], bill_rows={P1.key: sale("O1", "10", "-1")})
    )
    row = by_item(out)[("111", None)]
    assert row["company_cost_cny"] is None and row["net_profit_cny"] is None
    assert GAP_LAYER2 in row["data_gaps"] and "ad_sp" in row["data_gaps"]
    assert row["packing_fee_usd"] is None


# --------------------------------------------------------------------------- 店铺级行与对平


def test_non_usd_bill_rows_are_held_out_flagged_and_never_reconciled():
    """终审 P2-03：非美元账单行不换算、拦下——金额里没有它，data_gaps 记一项，这期不能算平。"""
    rows = sale("O1", "50", "-7.5") + [
        bill("WFS DiscountAdjustment", "2.50"),
        replace(bill("WFS DiscountAdjustment", "9.00"), currency_code="EUR"),
        replace(bill("WFS StorageFee", "-6.00"), currency_code="EUR"),
    ]
    out = compute(inputs(order_lines=[line("111", "50", "-7.5")], bill_rows={P1.key: rows}))
    rec = out.reconcile[0].values
    assert rec["bill_total_usd"] == D("50") - D("7.5") + D("2.5")  # 不含两条 EUR
    assert rec["store_columns_usd"] == D("2.5") and rec["pending_usd"] == 0
    assert abs(rec["diff_usd"]) <= D("0.01")  # 金额本身平，也不能显示已对平
    assert rec["status"] == "reconcile_failed" and rec["detail"]["non_usd_rows"] == 2
    assert all(GAP_NON_USD in item.values["data_gaps"] for item in out.items)
    discount = [s for s in out.store_items if s.source_kind == "discount_back"]
    assert [s.amount_usd for s in discount] == [D("2.5")]
    assert not [s for s in out.store_items if "StorageFee" in (s.transaction_type or "")]
    assert any(w.startswith("non_usd_bill_rows:") for w in out.warnings)


def test_every_bill_row_lands_once_and_reconciles_within_a_cent():
    rows = sale("O1", "50", "-7.5") + [
        bill("WFS StorageFee", "-6.00"),
        bill("WFS DiscountAdjustment", "2.50"),
        bill("WFS LostInventory", "4.00"),
        bill("SEM Marketing", "-9.00", ttype="Campaigns"),
        bill("Misc Invoices", "1.00"),
        bill("WFS InboundTransportationFee", "-3.00"),
    ]
    storage = {
        P1.key: [
            WfsLineIn("s1", None, P1.key, "StorageFee", "111", None, D("-1")),
            WfsLineIn("s2", None, P1.key, "StorageFee", "222", None, D("-2")),
        ]
    }
    out = compute(
        inputs(
            order_lines=[line("111", "50", "-7.5")], bill_rows={P1.key: rows}, storage_wfs=storage
        )
    )
    rec = out.reconcile[0].values
    # 广告、入库运输、杂项发票不计入对平总额
    assert rec["bill_total_usd"] == D("50") - D("7.5") - 6 + D("2.5") + 4
    assert rec["item_allocated_usd"] == D("-6") and rec["store_columns_usd"] == D("6.5")
    assert abs(rec["diff_usd"]) <= D("0.01") and rec["status"] == "ok"
    assert rec["company_income_usd"] == D("1") and rec["ad_vs_bill_usd"] == D("-9")
    items = by_item(out)
    assert items[("111", None)]["storage_fee_usd"] == D("-2")
    assert items[("222", None)]["storage_fee_usd"] == D("-4")
    kinds = {s.source_kind for s in out.store_items}
    assert "discount_back" in kinds  # 返还单列、不分摊
    assert not any(v.get("other_wfs_service_usd") for v in items.values())


def test_unknown_bill_type_goes_to_pending_and_warns():
    out = compute(inputs(bill_rows={P1.key: [bill("Something New", "-1.23")]}))
    pending = [s for s in out.store_items if s.source_kind == "unassigned_bill"]
    assert len(pending) == 1 and pending[0].assign_status == "pending"
    assert out.reconcile[0].values["status"] == "unassigned_pending"
    assert any(w.startswith("unknown_bill_types") for w in out.warnings)


def test_storage_without_any_report_is_pending_and_transfer_falls_back_to_sales_qty():
    out = compute(
        inputs(
            order_lines=[line("111", "10", "0", qty="3"), line("222", "10", "0", qty="1")],
            bill_rows={
                P1.key: sale("O1", "10", "0")
                + sale("O2", "10", "0")
                + [bill("WFS StorageFee", "-5"), bill("WFS InventoryTransferFee", "-4")]
            },
        )
    )
    transfer = next(s for s in out.store_items if s.source_kind == "transfer_fee")
    assert transfer.notes == ["by_sales_qty"] and transfer.allocation == {
        "111": "-3.00",
        "222": "-1.00",
    }
    pending = next(s for s in out.store_items if s.source_kind == "unassigned_bill")
    assert pending.amount_usd == D("-5") and "no_storage_report" in pending.notes


def test_same_disposal_fee_shows_once_in_each_book():
    """同一笔弃置费：对平只在 WFS 服务费（结算单口径），利润只在弃置损耗。

    移除费只在其他 WFS 服务费。
    """
    rows = [bill("WFS InventoryDisposalOrder", "-2.00"), bill("WFS InventoryRemovalOrder", "-1.00")]
    detail = [
        WfsLineIn("d1", None, P1.key, "InventoryDisposalOrder", "111", D("1"), D("-2.00")),
        WfsLineIn("r1", None, P1.key, "InventoryRemovalOrder", "111", D("1"), D("-1.00")),
    ]
    out = compute(inputs(bill_rows={P1.key: rows}, settlement_wfs=detail))
    item = by_item(out)[("111", None)]
    assert item["disposal_loss_usd"] == D("-2") and item["other_wfs_service_usd"] == D("-1")
    rec = out.reconcile[0].values
    assert rec["store_columns_usd"] == D("-3") and rec["item_allocated_usd"] == 0
    assert rec["wfs_detail_vs_bill_usd"] == 0


def test_split_wfs_detail_uses_children_and_unmatched_goes_to_store_column():
    detail = [
        WfsLineIn("p", None, P1.key, "PrepServiceFee", "", None, D("-3")),
        WfsLineIn("c1", "p", P1.key, "PrepServiceFee", "111", None, D("-2")),
        WfsLineIn("c2", "p", P1.key, "PrepServiceFee", "222", None, D("-1")),
        WfsLineIn("x", None, P1.key, "Charge", "", None, D("-0.5")),
    ]
    out = compute(inputs(settlement_wfs=detail))
    items = by_item(out)
    assert items[("111", None)]["other_wfs_service_usd"] == D("-2")
    assert items[("222", None)]["other_wfs_service_usd"] == D("-1")
    store = next(s for s in out.store_items if s.source_kind == "other_wfs_service")
    assert store.amount_usd == D("-0.5") and store.assign_status == "not_applicable"


def test_sem_lands_in_its_period_and_days_outside_are_flagged():
    out = compute(
        inputs(sem=[(date(2026, 10, 10), "111", D("4")), (date(2026, 10, 25), "111", D("1"))])
    )
    row = by_item(out)[("111", None)]
    assert row["sem_usd"] == D("4") and row["settlement_profit_usd"] == D("-4")
    assert "sem_outside_periods" in row["data_gaps"]


def test_period_ad_spend_does_not_cross_over_to_other_period():
    out = compute(
        inputs(
            periods=[P1, P2],
            order_lines=[line("111", "10", "0"), line("111", "10", "0", period=P2)],
            sem=[(date(2026, 10, 10), "111", D("4"))],
            ads=[(date(2026, 10, 25), "111", "sp", D("3"))],
        )
    )
    first, second = [r.values["detail"]["period_items_v1"][0] for r in out.reconcile]
    assert (D(first["sem_usd"]), D(first["ad_sp_usd"])) == (4, 0)
    assert (D(second["sem_usd"]), D(second["ad_sp_usd"])) == (0, 3)
    assert "sem" in second["data_gaps"] and "ad_sp" in first["data_gaps"]
    assert (
        D(first["settlement_profit_usd"]) + D(second["settlement_profit_usd"])
        == out.items[0].values["settlement_profit_usd"]
    )


def test_bill_types_table_covers_every_store_description():
    for desc in (
        "WFS StorageFee",
        "WFS InventoryTransferFee",
        "Review Accelerator",
        "WFS DiscountAdjustment",
        "SEM Marketing",
        "Walmart Product Advertising",
        "WFS InboundTransportationFee",
        "Misc Invoices",
        "Walmart Product Advertising Credits",
        "WFS Return Processing Fee",
        "WFS Returned Item Disposal Fee",
        "Walmart Fault Return Restocked",
    ):
        assert bill_types.known(desc), desc
    assert bill_types.destination("never seen") == "unassigned"


# ------------------------------------------------------------ 评价加速器（导师回复 39）


def test_review_weeks_count_by_snapshot_date_once_per_week():
    snaps = [
        Snapshot("111", date(2026, 10, 17), 3),  # 周六
        Snapshot("111", date(2026, 10, 15), 9),  # 同一 ISO 周（周四）的旧快照，不算
        Snapshot("111", date(2026, 11, 3), 5),  # 下一期（11-03 > 11-02）不在本月
        Snapshot("222", date(2026, 10, 7), 2),
    ]
    assert monthly_new_reviews(
        snaps, [(date(2026, 10, 6), date(2026, 10, 19)), (date(2026, 10, 20), date(2026, 11, 2))]
    ) == {"111": 3, "222": 2}


def test_review_weights_need_prices_and_fall_back_to_sales_when_all_zero():
    formula = PriceFormula()
    day = date(2026, 10, 10)
    missing = review_accelerator_weights([Snapshot("111", day, 2, None)], {}, formula)
    assert missing.price_missing == ["111"] and missing.weights == {}
    priced = review_accelerator_weights(
        [Snapshot("111", day, 2, D("40")), Snapshot("222", day, 0, None)], {}, formula
    )
    assert priced.weights == {"111": D("2") * D("15")}
    zero = review_accelerator_weights(
        [Snapshot("111", day, 0, None)], {"111": D("30"), "222": D("10")}, formula
    )
    assert zero.basis == "sales" and zero.weights == {"111": D("30"), "222": D("10")}


def test_review_weights_use_each_snapshots_own_price():
    """终审 P1-02：同一商品同月两份快照（调价前后各一份）各用各的价，权重相加。"""
    formula = PriceFormula()  # 系数 = clamp(5 + 0.25 × 价, 10, 30)
    chosen = [
        Snapshot("111", date(2026, 10, 5), 2, D("40")),  # 系数 15
        Snapshot("111", date(2026, 10, 12), 1, D("80")),  # 调价后，系数 25
        Snapshot("222", date(2026, 10, 20), 3, D("20")),  # 系数 10
    ]
    out = review_accelerator_weights(chosen, {}, formula)
    assert out.weights == {"111": D("2") * 15 + D("1") * 25, "222": D("3") * 10}
    # 其中一份快照取不到价 → 整笔待指定，不按 0
    gap = review_accelerator_weights(chosen + [Snapshot("333", date(2026, 10, 7), 1)], {}, formula)
    assert gap.price_missing == ["333"] and gap.weights == {}


def test_review_accelerator_with_missing_price_is_pending_whole():
    out = compute(
        inputs(
            bill_rows={P1.key: [bill("Review Accelerator", "-7.00", ttype="Service Fee")]},
            snapshots=[Snapshot("111", date(2026, 10, 10), 4, None)],
        )
    )
    pending = next(s for s in out.store_items if s.source_kind == "unassigned_bill")
    assert pending.amount_usd == D("-7") and pending.reasons == ["price_missing"]


@pytest.mark.parametrize("run", [1, 2])
def test_recompute_is_identical(run):
    data = inputs(
        order_lines=[line("111", "10", "-1")],
        bill_rows={P1.key: sale("O1", "10", "-1") + [bill("WFS StorageFee", "-1")]},
    )
    first, second = compute(data), compute(data)
    assert [i.values for i in first.items] == [i.values for i in second.items]
    assert [s.allocation for s in first.store_items] == [s.allocation for s in second.store_items]
    del run


def test_store_paid_once_even_when_storage_is_pending_and_ads_change():
    rows = sale("O1", "30", "-3") + [
        bill("WFS StorageFee", "-5"),
        bill("Walmart Product Advertising", "-4", ttype="Service Fee"),
        bill("SEM Marketing", "-2", ttype="Campaigns", atype="SEM Marketing Fee"),
        bill("SEM Marketing", "1", ttype="Campaigns", atype="SEM Marketing Fee"),
        bill("WFS InboundTransportationFee", "-3"),
    ]
    data = inputs(
        periods=[replace(P1, walmart_payable=D("14"), line_count=len(rows))],
        order_lines=[line("111", "30", "-3")],
        bill_rows={P1.key: rows},
    )
    rec = compute(data).reconcile[0].values
    assert rec["status"] == "unassigned_pending"
    paid = rec["detail"]["store_profit"]
    assert D(paid["ads_charged_usd"]) == 6
    assert D(paid["profit_usd"]) == 13
    assert D(paid["profit_cny"]) == D("92.6")
    data.storage_wfs = {
        P1.key: [WfsLineIn("row", None, P1.key, "StorageFee", "111", None, D("-5"))]
    }
    data.sem = [(date(2026, 10, 8), "111", D("7"))]
    after = compute(data).reconcile[0].values
    assert after["status"] == "ok"
    assert after["detail"]["store_profit"] == paid
    assert after["ad_vs_bill_usd"] != rec["ad_vs_bill_usd"]
    data.offsite = {
        P1.key: {
            "items": {
                "m:promoted": {
                    "item_id": None,
                    "msku": "promoted",
                    "sku": None,
                    "parts": {"customPromotionFee": "-20.90"},
                }
            }
        }
    }
    charged = compute(data).reconcile[0].values
    actual = charged["detail"]["store_profit"]
    assert actual["net_usd"] == paid["net_usd"]
    assert charged["diff_usd"] == after["diff_usd"]
    assert D(actual["profit_usd"]) == D("-7.90")
    assert D(actual["profit_cny"]) == D("92.6") - D("20.90") * P1.rate


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"line_count": 1}, "bill_lines"),
        ({"walmart_payable": None}, "payable"),
        ({"walmart_payable": D("13.01")}, "payable"),
        ({"rate": None}, "fx"),
        ({}, "cost"),
    ],
)
def test_store_profit_blocks_incomplete_evidence(change, reason):
    period = replace(P1, line_count=2, walmart_payable=D("13"))
    result = compute(
        inputs(
            periods=[replace(period, **change)],
            order_lines=[line("111", "15", "-2", cost_usd=None)],
            bill_rows={P1.key: sale("A", "15", "-2")},
        )
    )
    snap = result.reconcile[0].values["detail"]["store_profit"]
    assert snap["blocked"] == reason
    assert "profit_usd" not in snap


def test_missing_orders_cannot_hide_behind_offsetting_bill_rows():
    rows = sale("A", "5", "0") + sale("B", "-5", "0")
    data = inputs(
        periods=[replace(P1, line_count=4, walmart_payable=D("0"))], bill_rows={P1.key: rows}
    )
    assert compute(data).reconcile[0].values["detail"]["store_profit"]["blocked"] == "orders"


def test_rc_and_inbound_only_reconcile_keep_ordinary_disposal():
    rows = sale("O1", "30", "-3") + [
        bill("WFS RC_InventoryDisposalFee", "-5"),
        bill("WFS Returned Item Disposal Fee", "1"),
        bill("WFS InboundTransportationFee", "-3"),
        bill("WFS InventoryDisposalOrder", "-2"),
    ]
    data = inputs(
        periods=[replace(P1, walmart_payable=D("18"), line_count=len(rows))],
        order_lines=[line("111", "30", "-3")],
        bill_rows={P1.key: rows},
        settlement_wfs=[
            WfsLineIn("rc", None, P1.key, "RC_InventoryDisposalFee", None, None, D("-4")),
            WfsLineIn("child", "rc", P1.key, "RC_InventoryDisposalFee", "222", None, D("-4")),
            WfsLineIn("in", None, P1.key, "InboundTransportationFee", "111", None, D("-3")),
            WfsLineIn("keep", None, P1.key, "InventoryDisposalOrder", "111", None, D("-2")),
        ],
    )
    out = compute(data)
    [item] = out.items
    rec = out.reconcile[0].values
    assert item.values["disposal_loss_usd"] == -2
    assert rec["wfs_detail_vs_bill_usd"] == rec["diff_usd"] == 0
    paid = rec["detail"]["store_profit"]
    assert D(paid["excluded_rc_disposal_usd"]) == -4
    assert D(paid["profit_usd"]) == item.values["settlement_profit_usd"] == 22
    assert D(paid["profit_cny"]) == item.values["settlement_profit_cny"]


@pytest.mark.parametrize(
    ("kind", "description"),
    [
        ("PaymentSummary", "Deposited in PAYONEER account"),
        ("PaymentSummary", "Deposited in PINGPONG account"),
        ("PaymentSummary", "Debited from Credit Card account"),
        ("Reserve", "Funds withheld to cover future refunds"),
        ("Release Reserve", "Reserve credited back"),
    ],
)
def test_account_rows_are_not_product_fees(kind, description):
    # 模拟领星未来也返回账户流水，核查不会生成商品利润或可用的店铺利润。
    period = replace(P1, line_count=1, walmart_payable=D("1"))
    out = compute(
        inputs(periods=[period], bill_rows={P1.key: [bill(description, "1", ttype=kind)]})
    )
    assert not out.items and not out.store_items
    assert out.reconcile[0].values["bill_total_usd"] == 0
    assert "profit_usd" not in out.reconcile[0].values["detail"]["store_profit"]


def _reserve(amount):
    return {
        "Transaction Type": "Reserve" if D(amount) < 0 else "Release Reserve",
        "Transaction Description": WITHHELD if D(amount) < 0 else RELEASED,
        "Amount": amount,
    }


def _with_reserve(rows, payable, *, extra=(), complete=True):
    bills = sale("A", "15", "-2") + list(extra)
    period = replace(
        P1,
        line_count=len(bills),
        walmart_payable=D(payable),
        reserves=reserve_amounts(rows, complete=complete, currency="USD"),
    )
    return compute(
        inputs(periods=[period], bill_rows={P1.key: bills}, order_lines=[line("111", "15", "-2")])
    )


@pytest.mark.parametrize("amount", ["-4.20", "2.30"])
def test_reserve_changes_only_payment_check(amount):
    before = _with_reserve([], "13")
    out = _with_reserve([_reserve(amount)], D("13") + D(amount))
    rec = out.reconcile[0].values
    paid = rec["detail"]["store_profit"]
    assert paid["profit_usd"] == before.reconcile[0].values["detail"]["store_profit"]["profit_usd"]
    assert D(paid["profit_usd"]) == 10
    assert D(paid["reserve_delta_usd"]) == D(amount)
    assert by_item(out) == by_item(before)
    assert rec["bill_total_usd"] == 13 and rec["pending_usd"] == 0
    assert not out.store_items


def test_same_period_withholding_and_release_not_counted_twice():
    extra = [bill(WITHHELD, "-5", ttype="Reserve"), bill(RELEASED, "2", ttype="Release Reserve")]
    out = _with_reserve([_reserve("-5"), _reserve("2")], "10", extra=extra)
    assert D(out.reconcile[0].values["detail"]["store_profit"]["profit_usd"]) == 10
    assert not out.store_items


@pytest.mark.parametrize(
    ("rows", "payable", "complete"),
    [
        ([_reserve("-4")], "9.01", True),
        ([_reserve("-4")], "9", False),
        ([_reserve("-2"), _reserve("-2")], "9", True),
        ([_reserve("-4") | {"Amount": "4"}], "17", True),
        ([_reserve("-4") | {"Amount": "NaN"}], "13", True),
        ([_reserve("-4") | {"Transaction Type": "Adjustment"}], "9", True),
        ([_reserve("-4") | {"Transaction Description": "Other"}], "9", True),
        (
            [
                _reserve("-4") | {"Transaction Key": "same"},
                _reserve("2") | {"Transaction Key": "same"},
            ],
            "11",
            True,
        ),
    ],
)
def test_reserve_does_not_mask_unexplained_difference(rows, payable, complete):
    result = _with_reserve(rows, payable, complete=complete)
    assert result.reconcile[0].values["detail"]["store_profit"]["blocked"] == "payable"


def test_reserve_cannot_move_between_periods():
    data = inputs(
        periods=[
            replace(P1, reserves=(D("-5"),), walmart_payable=D("13"), line_count=2),
            replace(P2, walmart_payable=D("8"), line_count=2),
        ],
        bill_rows={p.key: sale(p.key, "15", "-2", period=p) for p in (P1, P2)},
        order_lines=[line("111", "15", "-2", period=p) for p in (P1, P2)],
    )
    assert [r.values["detail"]["store_profit"]["blocked"] for r in compute(data).reconcile] == [
        "payable",
        "payable",
    ]
