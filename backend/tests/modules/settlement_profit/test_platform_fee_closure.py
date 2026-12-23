"""结算利润平台费用：使用归档的类型和合成金额，不连库。"""

import csv
from collections import Counter
from dataclasses import replace
from decimal import Decimal as D

import pytest

from app.modules.settlement_profit.order_review.rules import group_order_rows
from app.modules.settlement_profit.store_month import bill_types
from app.modules.settlement_profit.store_month.compute import WfsLineIn, compute
from app.modules.settlement_profit.transaction_types import describe
from tests.modules.settlement_profit.test_order_review_rules import (
    FIXTURE,
    DictLookups,
    row,
)
from tests.modules.settlement_profit.test_order_review_rules import (
    compute as compute_order,
)
from tests.modules.settlement_profit.test_store_month_compute import P1, P2, bill, inputs


def test_archived_types_have_platform_destinations():
    with FIXTURE.open(encoding="utf-8") as stream:
        archived = list(csv.DictReader(stream))
    assert len(archived) == len({tuple(item.values()) for item in archived}) == 97
    counts = Counter()
    for item in archived:
        kind, desc, amount = (
            item[k] for k in ("transaction_type", "transaction_description", "amount_type")
        )
        info = describe(kind, desc, amount)
        assert info is not None and info.name_zh
        counts[info.category] += 1
        if amount == "Commission on Product":
            assert info.category == "commission"
        if amount in {"Product tax", "Product tax withheld", "Other tax (Fees)"}:
            assert info.category == "tax_withheld"
        if desc in {
            "Walmart Return Shipping Charge",
            "Walmart Failed Return Delivery Processing Charge",
        }:
            assert info.category == "return_fee"
        if info.category in {"store", "excluded"}:
            assert bill_types.destination(desc) != "unassigned"
    assert counts == {
        "commission": 13,
        "tax_withheld": 31,
        "return_fee": 2,
        "excluded": 2,
        "sales": 2,
        "refund": 16,
        "promotion": 11,
        "store": 18,
        "wfs_fulfillment_fee": 1,
        "mcf_fee": 1,
    }


def test_signed_platform_amounts_in_an_order():
    rows = [
        row("Sale", "Purchase", "Commission on Product", "-3"),
        row("Refund", "Return Refund", "Commission on Product", "1.5"),
        row("Refund", "Return Refund", "Product tax", "-0.70"),
        row("Refund", "Return Refund", "Product tax withheld", "0.70"),
        row("Refund", "Return Refund", "Other tax (Fees)", "-0.05"),
        row(
            "Adjustment",
            "Walmart Failed Return Delivery Processing Charge",
            "Fee/Reimbursement",
            "-2",
        ),
        row("Service Fee", "Walmart Return Shipping Charge", "Item Fees", "-1"),
        row("Dispute Settlement", "Customer Return Reversal", "Fee/Reimbursement", "4"),
    ]
    line = compute_order(rows, DictLookups())
    assert (line.commission_usd, line.tax_withheld_usd, line.return_fee_usd, line.refund_usd) == (
        D("-1.5"),
        D("-0.05"),
        D("-3"),
        D("4"),
    )
    assert line.settlement_amount_usd == D("-0.55")


@pytest.mark.parametrize(
    "desc,fee",
    [
        ("WFS Return Processing Fee", "ReturnProcessingFee"),
        ("Walmart Fault Return Restocked", "WFSWalmartFaultReturnRestockedFee"),
    ],
)
def test_return_service_cash_and_profit_each_count_once(desc, fee):
    billed = bill(desc, "-6", order="order-1")
    assert not group_order_rows([billed])
    parent = WfsLineIn("root", None, P1.key, fee, "", None, D("-6"))
    child = replace(parent, id="part", parent_id="root", item_id="item")
    out = compute(inputs(bill_rows={P1.key: [billed]}, settlement_wfs=[parent, child]))
    values = out.reconcile[0].values
    assert values["status"] == "ok"
    assert values["order_lines_usd"] == values["wfs_detail_vs_bill_usd"] == 0
    assert values["bill_total_usd"] == values["store_columns_usd"] == D("-6")
    assert len(out.items) == 1
    assert out.items[0].values["return_fee_usd"] == 0
    assert out.items[0].values["other_wfs_service_usd"] == D("-6")
    assert out.items[0].values["settlement_profit_usd"] == D("-6")


@pytest.mark.parametrize("amounts", [("-6", "6"), ("0",), ("-3", "-3", "6")])
def test_unknown_rows_remain_pending_even_if_their_signed_total_is_zero(amounts):
    rows = [bill("Unmapped fee", amount) for amount in amounts]

    def calculate(rows):
        return compute(inputs(periods=[P1, P2], bill_rows={P1.key: rows, P2.key: []}))

    out = calculate(rows)
    assert out == calculate(list(reversed(rows)))
    period, empty = [r.values for r in out.reconcile]
    assert period["status"] == "unassigned_pending"
    assert period["detail"]["pending_count"] == len(rows)
    assert period["pending_usd"] == period["diff_usd"] == 0
    assert empty["status"] == "ok" and empty["detail"]["pending_count"] == 0
    pending = out.store_items[0]
    assert pending.source_ref == P1.key + ":unknown"
    assert pending.assign_status == "pending"
    assert len(pending.notes) == len(rows)
    assert Counter(note.split()[-2] for note in pending.notes) == Counter(amounts)


def test_unknown_and_unallocated_fee_can_offset_and_currency_failure_takes_priority():
    rows = [bill("Unmapped fee", "6"), bill("WFS StorageFee", "-6")]
    values = compute(inputs(bill_rows={P1.key: rows})).reconcile[0].values
    assert (values["pending_usd"], values["detail"]["pending_count"], values["status"]) == (
        0,
        2,
        "unassigned_pending",
    )
    rows.append(replace(bill("Unmapped fee", "1"), currency_code="CAD"))
    values = compute(inputs(bill_rows={P1.key: rows})).reconcile[0].values
    assert values["status"] == "reconcile_failed"
    assert values["detail"]["pending_count"] == 2


def test_return_without_item_stays_in_store_profit_and_difference_is_informational():
    billed = bill("WFS Return Processing Fee", "-5", order="order-2")
    fee = WfsLineIn("fee", None, P1.key, "ReturnProcessingFee", "", None, D("-4"))
    out = compute(inputs(bill_rows={P1.key: [billed]}, settlement_wfs=[fee]))
    assert out.items == []
    [item] = out.store_items
    assert (item.source_kind, item.amount_usd, item.assign_status) == (
        "other_wfs_service",
        D("-4"),
        "not_applicable",
    )
    values = out.reconcile[0].values
    assert values["store_columns_usd"] == D("-5")
    assert values["wfs_detail_vs_bill_usd"] == D("1")
    assert values["detail"]["pending_count"] == 0
    assert values["status"] == "ok"


def test_unknown_types_clear_only_after_last_unmapped_row_is_resolved():
    rows = [bill("New A", "-6"), bill("New B", "6")]

    def reconcile(rows):
        return compute(inputs(bill_rows={P1.key: rows})).reconcile[0].values

    before = reconcile(rows)
    assert before["detail"]["unknown_types"] == ["New A", "New B"]
    assert before["status"] == "unassigned_pending"
    rows[0] = replace(rows[0], transaction_description="WFS Return Processing Fee")
    middle = reconcile(rows)
    assert middle["detail"]["pending_count"] == 1
    assert middle["pending_usd"] == D("6")
    assert middle["status"] == "unassigned_pending"
    rows[1] = replace(rows[1], transaction_description="WFS Return Processing Fee")
    after = reconcile(rows)
    assert after["detail"]["pending_count"] == 0
    assert after["status"] == "ok"
