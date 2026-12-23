"""同店同账期费用归属；只用合成账单、报表和快照。"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import pytest

from app.modules.settlement_profit.store_month.allocate import Snapshot
from app.modules.settlement_profit.store_month.compute import (
    AUTO_AVAILABLE,
    AdjustmentIn,
    WfsLineIn,
    compute,
    store_line_key,
)
from tests.modules.settlement_profit.test_store_month_compute import (
    MONTH,
    P1,
    P2,
    STORE,
    bill,
    inputs,
    line,
)


def storage(amount, details, **changes):
    return compute(
        inputs(
            bill_rows={P1.key: [bill("WFS StorageFee", amount)]},
            storage_wfs={
                P1.key: [
                    WfsLineIn(str(i), None, P1.key, "StorageFee", item, None, D(value))
                    for i, (item, value) in enumerate(details)
                ]
            },
            **changes,
        )
    )


@pytest.mark.parametrize("sign", [1, -1])
def test_storage_nets_same_item_reversals_without_sales_and_conserves_cents(sign):
    details = [("A", "-90"), ("B", "-70"), ("A", "60")]
    total = sign * D("100.01")
    out = storage(str(total), details)
    amounts = {i.item_id: i.values["storage_fee_usd"] for i in out.items}
    assert amounts == {"A": sign * D("30.00"), "B": sign * D("70.01")}
    assert sum(amounts.values()) == total
    assert out.reconcile[0].values["status"] == "ok"
    assert storage(str(total), reversed(details)) == out


@pytest.mark.parametrize(
    ("details", "note"),
    [
        ([("A", "-9"), ("A", "9")], "storage_zero_basis"),
        ([("A", "-90"), ("", "-10")], "storage_item_missing"),
        ([("A", "9"), ("B", "-6")], "storage_mixed_sign_basis"),
    ],
)
def test_unusable_storage_basis_keeps_amount_and_pending_identity(details, note):
    out = storage("-12", details)
    (row,) = out.store_items
    assert (row.assign_status, row.source_ref) == ("pending", f"{P1.key}:storage_fee")
    assert note in row.notes
    assert out.items == []
    assert out.reconcile[0].values["pending_usd"] == D("-12")
    assert out.reconcile[0].values["diff_usd"] == 0


def test_existing_manual_assignment_is_scoped_to_store_and_period():
    assignment = AdjustmentIn(
        "user-choice",
        store_line_key(STORE, MONTH, "unassigned_bill", f"{P1.key}:storage_fee"),
        "assign_item",
        target_item_id="M",
    )
    details = [("A", "-2")]
    mine = storage("-12", details, adjustments=[assignment]).store_items[0]
    assert mine.allocation == {"M": "-12"} and AUTO_AVAILABLE in mine.reasons
    for changes in (
        {"store_id": "other", "adjustments": [assignment]},
        {
            "adjustments": [
                replace(assignment, line_key=assignment.line_key.replace(P1.key, P2.key))
            ]
        },
    ):
        assert storage("-12", details, **changes).store_items[0].allocation == {"A": "-12.00"}


@pytest.mark.parametrize("has_current", [True, False])
def test_storage_uses_only_current_period_storage_fees(has_current):
    current = WfsLineIn("1", None, P1.key, "StorageFee", "A", None, D("-9"))
    earlier = replace(current, id="2", period_key="earlier", item_id="B")
    noise = replace(current, id="3", item_id="C", fee_type="InventoryTransferFee")
    rows = [earlier, noise]
    if has_current:
        rows.append(current)
    out = compute(
        inputs(
            bill_rows={P1.key: [bill("WFS StorageFee", "-7")]},
            storage_wfs={P1.key: rows},
        )
    )
    (row,) = out.store_items
    if has_current:
        assert row.allocation == {"A": "-7.00"}
    else:
        assert row.assign_status == "pending" and row.amount_usd == D("-7")
        assert not row.allocation and "no_storage_report" in row.notes
        assert out.reconcile[0].values["status"] == "unassigned_pending"


def test_transfer_keeps_detail_quantity_over_fee_amount_and_other_periods():
    a = WfsLineIn("a", None, P1.key, "InventoryTransferFee", "A", D(1), D("-90"))
    b = replace(a, id="b", item_id="B", quantity=D(3), amount_usd=D("-10"))
    out = compute(
        inputs(
            bill_rows={P1.key: [bill("WFS InventoryTransferFee", "-4")]},
            settlement_wfs=[a, b, replace(a, id="c", period_key=P2.key, quantity=D(20))],
        )
    )
    assert out.store_items[0].allocation == {"A": "-1.00", "B": "-3.00"}


def test_review_sales_fallback_excludes_enrollment_in_gap_between_billing_windows():
    later = replace(P2, start=P2.start + timedelta(days=3))
    out = compute(
        inputs(
            periods=[P1, later],
            bill_rows={P1.key: [bill("Review Accelerator", "-6")]},
            order_lines=[line("A", "2", "0"), line("B", "8", "0")],
            snapshots=[Snapshot("A", P1.end, 0), Snapshot("B", P2.start, 0)],
        )
    )
    assert out.store_items[0].allocation == {"A": "-6.00"}


@pytest.mark.parametrize("child_amount", ["-3", "-2"])
def test_storage_parent_and_wfs_split_are_counted_once_or_wait_for_correction(child_amount):
    parent = WfsLineIn("p", None, P1.key, "StorageFee", "", None, D("-4"))
    rows = [
        parent,
        replace(parent, id="a", parent_id="p", item_id="A", amount_usd=D("-1")),
        replace(parent, id="b", parent_id="p", item_id="B", amount_usd=D(child_amount)),
    ]
    out = compute(
        inputs(bill_rows={P1.key: [bill("WFS StorageFee", "-8")]}, storage_wfs={P1.key: rows})
    )
    (row,) = out.store_items
    if child_amount == "-3":
        assert row.allocation == {"A": "-2.00", "B": "-6.00"}
    else:
        assert row.assign_status == "pending" and "storage_split_incomplete" in row.notes


def test_transfer_missing_detail_and_no_sales_preserves_fee_as_pending():
    out = compute(inputs(bill_rows={P1.key: [bill("WFS InventoryTransferFee", "2.75")]}))
    (row,) = out.store_items
    assert row.assign_status == "pending" and row.amount_usd == D("2.75")
    assert out.reconcile[0].values["pending_usd"] == D("2.75")


def test_two_stores_with_same_period_and_item_ids_use_each_stores_own_fees():
    first = storage("-10", [("A", "-1"), ("B", "-4")], store_id="store-1")
    second = storage("-10", [("A", "-4"), ("B", "-1")], store_id="store-2")
    assert first.store_items[0].allocation == {"A": "-2.00", "B": "-8.00"}
    assert second.store_items[0].allocation == {"A": "-8.00", "B": "-2.00"}
