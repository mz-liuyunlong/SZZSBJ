"""SP-2 计算接上调整（纯函数，导师回复 44）：

- 指定商品：分不出的店铺级费用（待指定，来自账单）指定 ItemID 后整笔进那个商品，
  对平从「待指定未清」变「平」；
- 评价加速器缺售价、财务确认「改按销售额分」：这笔按报名商品当月销售额分；
- 没有订单号的多渠道配送费单独一项（店铺合计单列、计入对平）；
- 哪些店铺级项目要人审。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from app.modules.settlement_profit.store_month.allocate import Snapshot
from app.modules.settlement_profit.store_month.compute import (
    AUTO_AVAILABLE,
    SALES_WEIGHT_ACTION,
    AdjustmentIn,
    WfsLineIn,
    compute,
    store_line_key,
)
from app.modules.settlement_profit.store_month.review_rules import initial_review_status
from tests.modules.settlement_profit.test_store_month_compute import (
    MONTH,
    P1,
    STORE,
    bill,
    inputs,
    line,
    sale,
)


def pending_key(kind: str) -> str:
    return store_line_key(STORE, MONTH, "unassigned_bill", f"{P1.key}:{kind}")


def storage_month(*adjustments: AdjustmentIn):
    # 有仓储费账单、没有仓储费报表 → 分不出 → 待指定（来自账单）
    rows = sale("O1", "50", "-7.5") + [bill("WFS StorageFee", "-6.00")]
    return compute(
        inputs(
            order_lines=[line("111", "50", "-7.5")],
            bill_rows={P1.key: rows},
            adjustments=list(adjustments),
        )
    )


def test_without_assignment_storage_fee_waits_as_pending():
    out = storage_month()
    pending = [s for s in out.store_items if s.source_kind == "unassigned_bill"]
    assert [(p.amount_usd, p.assign_status) for p in pending] == [(D("-6.00"), "pending")]
    assert out.reconcile[0].values["status"] == "unassigned_pending"


def test_assign_item_moves_the_whole_amount_onto_that_item_and_reconciles():
    adj = AdjustmentIn("a-1", pending_key("storage_fee"), "assign_item", target_item_id="222")
    out = storage_month(adj)
    item = {i.item_id: i.values for i in out.items}
    assert item["222"]["storage_fee_usd"] == D("-6.00")
    assert item["111"]["storage_fee_usd"] == 0
    store = [s for s in out.store_items if s.source_kind == "unassigned_bill"][0]
    assert store.assign_status == "assigned" and store.allocation == {"222": "-6.00"}
    assert "adjustment:a-1" in store.notes and store.allocation_method == "assigned_item"
    rec = out.reconcile[0].values
    assert rec["status"] == "ok" and rec["pending_usd"] == 0
    assert rec["item_allocated_usd"] == D("-6.00")


def test_an_assignment_for_another_line_does_nothing():
    other = AdjustmentIn("a-2", pending_key("transfer_fee"), "assign_item", target_item_id="222")
    assert storage_month(other).reconcile[0].values["status"] == "unassigned_pending"


def ra_month(*adjustments: AdjustmentIn):
    # 评价加速器：有新增评论但快照取不到售价 → 整笔待指定
    rows = sale("O1", "30", "-4.5") + sale("O2", "10", "-1.5") + [bill("Review Accelerator", "-8")]
    return compute(
        inputs(
            order_lines=[line("111", "30", "-4.5"), line("222", "10", "-1.5")],
            bill_rows={P1.key: rows},
            snapshots=[
                Snapshot("111", date(2026, 10, 10), 3, None),
                Snapshot("222", date(2026, 10, 10), 1, D("20")),
            ],
            adjustments=list(adjustments),
        )
    )


def test_price_missing_waits_then_by_sales_note_splits_by_enrolled_sales():
    before = ra_month()
    assert before.reconcile[0].values["status"] == "unassigned_pending"
    note = AdjustmentIn(
        "n-1", pending_key("review_accelerator"), "note", action=SALES_WEIGHT_ACTION
    )
    after = ra_month(note)
    item = {i.item_id: i.values for i in after.items}
    # 按当月销售额 30 : 10 分 -8
    assert item["111"]["review_accelerator_usd"] == D("-6.00")
    assert item["222"]["review_accelerator_usd"] == D("-2.00")
    # 终审第 4 轮 P1-01：行的身份不变——仍是这一笔待指定（同一个 line_key），只是分出来了
    [ra] = [s for s in after.store_items if s.source_ref.endswith(":review_accelerator")]
    assert ra.source_kind == "unassigned_bill" and ra.assign_status == "assigned"
    assert ra.allocation_method == "review_sales_confirmed" and "adjustment:n-1" in ra.notes
    assert {k: D(v) for k, v in ra.allocation.items()} == {"111": D("-6.00"), "222": D("-2.00")}
    assert not [s for s in after.store_items if s.source_kind == "review_accelerator"]
    assert after.reconcile[0].values["status"] == "ok"
    # 普通备注（没有动作标记）不影响分法——计算只认结构化字段，不看正文（方案审核 P2-3）
    plain = AdjustmentIn("n-2", pending_key("review_accelerator"), "note", action=None)
    assert ra_month(plain).reconcile[0].values["status"] == "unassigned_pending"


def test_by_sales_with_no_sales_still_waits_without_error():
    """方案 §3：报名商品当月销售额全为 0 时「改按销售额分」仍是待指定，不报错。"""
    rows = [bill("Review Accelerator", "-8")]
    out = compute(
        inputs(
            bill_rows={P1.key: rows},
            snapshots=[Snapshot("111", date(2026, 10, 10), 3, None)],
            adjustments=[
                AdjustmentIn(
                    "n-3", pending_key("review_accelerator"), "note", action=SALES_WEIGHT_ACTION
                )
            ],
        )
    )
    assert out.reconcile[0].values["status"] == "unassigned_pending"
    # 终审第 4 轮 P1-01：仍是同一笔待指定、调整照样挂着，标 sales_weight_no_sales
    [ra] = [s for s in out.store_items if s.source_ref.endswith(":review_accelerator")]
    assert ra.source_kind == "unassigned_bill" and ra.assign_status == "pending"
    assert "adjustment:n-3" in ra.notes and "sales_weight_no_sales" in ra.notes


def test_store_level_mcf_is_its_own_item_in_store_columns():
    rows = sale("O1", "50", "-7.5") + [bill("WFS MultiChannelFulfillmentFee", "-4.00")]
    out = compute(inputs(order_lines=[line("111", "50", "-7.5")], bill_rows={P1.key: rows}))
    mcf = [s for s in out.store_items if s.source_kind == "mcf"]
    assert [(m.amount_usd, m.assign_status) for m in mcf] == [(D("-4.00"), "not_applicable")]
    rec = out.reconcile[0].values
    assert rec["store_columns_usd"] == D("-4.00") and rec["status"] == "ok"


def test_mcf_with_an_order_number_stays_on_the_order_line():
    """反例（方案审核 P3-3）：带订单号的多渠道配送费跟订单行走，不产生 mcf 项目。"""
    rows = sale("O1", "50", "-7.5") + [
        bill("WFS MultiChannelFulfillmentFee", "-4.00", ttype="Sale", order="O1")
    ]
    out = compute(inputs(order_lines=[line("111", "50", "-7.5")], bill_rows={P1.key: rows}))
    assert not [s for s in out.store_items if s.source_kind == "mcf"]


def test_which_store_items_need_review():
    """导师回复 44：评价加速器、返还、调拨费、无订单号多渠道配送费待审；
    仓储费、其他 WFS 服务费、待指定不审。"""
    assert {
        k: initial_review_status(k)
        for k in (
            "review_accelerator",
            "discount_back",
            "transfer_fee",
            "mcf",
            "storage_fee",
            "other_wfs_service",
            "unassigned_bill",
            "unassigned_wfs",
        )
    } == {
        "review_accelerator": "pending",
        "discount_back": "pending",
        "transfer_fee": "pending",
        "mcf": "pending",
        "storage_fee": "auto",
        "other_wfs_service": "auto",
        "unassigned_bill": "auto",
        "unassigned_wfs": "auto",
    }


# FU-13（业务负责人 2026-12-17 定 A：以人工为准）：财务指定过的一笔，后来数据到齐、系统自己能分了，
# 仍按指定算、行身份不变、调整不失效，只加提示 auto_available。


def test_an_assignment_still_wins_after_the_storage_report_arrives():
    adj = AdjustmentIn("a-1", pending_key("storage_fee"), "assign_item", target_item_id="222")
    rows = sale("O1", "50", "-7.5") + [bill("WFS StorageFee", "-6.00")]
    report = {P1.key: [WfsLineIn("s1", None, P1.key, "StorageFee", "111", None, D("-1"))]}
    out = compute(
        inputs(
            order_lines=[line("111", "50", "-7.5")],
            bill_rows={P1.key: rows},
            storage_wfs=report,
            adjustments=[adj],
        )
    )
    item = {i.item_id: i.values for i in out.items}
    assert item["222"]["storage_fee_usd"] == D("-6.00")
    assert item["111"]["storage_fee_usd"] == 0
    [store] = [s for s in out.store_items if s.transaction_type == "storage_fee"]
    assert store.source_kind == "unassigned_bill" and store.source_ref == f"{P1.key}:storage_fee"
    assert store.allocation_method == "assigned_item" and store.allocation == {"222": "-6.00"}
    assert AUTO_AVAILABLE in store.reasons and "adjustment:a-1" in store.notes
    assert not [s for s in out.store_items if s.source_kind == "storage_fee"]
    assert out.reconcile[0].values["status"] == "ok"


def test_an_assignment_without_the_report_has_no_hint():
    adj = AdjustmentIn("a-1", pending_key("storage_fee"), "assign_item", target_item_id="222")
    [store] = [s for s in storage_month(adj).store_items if s.source_kind == "unassigned_bill"]
    assert AUTO_AVAILABLE not in store.reasons


def test_a_sales_split_still_wins_after_the_price_is_filled_in():
    note = AdjustmentIn(
        "n-1", pending_key("review_accelerator"), "note", action=SALES_WEIGHT_ACTION
    )
    rows = sale("O1", "30", "-4.5") + sale("O2", "10", "-1.5") + [bill("Review Accelerator", "-8")]
    out = compute(
        inputs(
            order_lines=[line("111", "30", "-4.5"), line("222", "10", "-1.5")],
            bill_rows={P1.key: rows},
            # 售价补上了：按评论数 × 系数本来能分，但财务确认过按销售额分
            snapshots=[
                Snapshot("111", date(2026, 10, 10), 3, D("20")),
                Snapshot("222", date(2026, 10, 10), 1, D("20")),
            ],
            adjustments=[note],
        )
    )
    [ra] = [s for s in out.store_items if s.source_ref.endswith(":review_accelerator")]
    assert ra.source_kind == "unassigned_bill" and ra.assign_status == "assigned"
    assert ra.allocation_method == "review_sales_confirmed" and "adjustment:n-1" in ra.notes
    assert {k: D(v) for k, v in ra.allocation.items()} == {"111": D("-6.00"), "222": D("-2.00")}
    assert AUTO_AVAILABLE in ra.reasons and "price_missing" not in ra.reasons
    assert not [s for s in out.store_items if s.source_kind == "review_accelerator"]


def test_a_sales_split_while_the_price_is_still_missing_has_no_hint():
    note = AdjustmentIn(
        "n-1", pending_key("review_accelerator"), "note", action=SALES_WEIGHT_ACTION
    )
    [ra] = [s for s in ra_month(note).store_items if s.source_ref.endswith(":review_accelerator")]
    assert AUTO_AVAILABLE not in ra.reasons and "price_missing" in ra.reasons
