"""重算修复 P0-02：发货单变了 → 按当前流水换成订单号（不连库，假 session 只回放查询结果）。"""

from __future__ import annotations

from typing import Any

from app.modules.settlement_profit.order_review.recalc_scope import (
    AffectedKeys,
    add_shipment_orders,
)


class FakeSession:
    """execute 一律返回同一批流水行：(店铺, 订单号, MSKU, 成本来源)。SQL 过滤由真库用例兜底，
    这里只验证 MSKU 对得上才记、整张单（MSKU 为 None）全记、空范围不查。"""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.calls = 0

    def execute(self, _statement: Any) -> FakeSession:
        self.calls += 1
        return self

    def all(self) -> list[tuple[Any, ...]]:
        return self.rows


FLOWS = [
    ("9001", "SYN-O1", " SYN-001 ", "shipment:SP1"),
    ("9001", "SYN-O2", "SYN-002", "shipment:SP1"),
    (None, "SYN-O3", "SYN-001", "shipment:SP2"),
    # 领星 12-12 起的新写法
    ("9001", "SYN-O4", "SYN-001", "发货单:SP3"),
]


def keys_for(changed: list[tuple[str, str | None]]) -> AffectedKeys:
    keys = AffectedKeys()
    session = FakeSession(FLOWS)
    add_shipment_orders(
        session,  # type: ignore[arg-type]
        source_account_ref="primary",
        changed=changed,
        keys=keys,
    )
    return keys


def test_detail_change_only_marks_orders_of_that_msku() -> None:
    keys = keys_for([("SP1", "syn-001")])
    assert keys.orders == {("9001", "SYN-O1")}
    assert keys.mskus == set() and keys.unresolved == 0


def test_header_change_marks_every_order_of_the_shipment() -> None:
    keys = keys_for([("SP1", None), ("SP1", "SYN-002")])
    assert keys.orders == {("9001", "SYN-O1"), ("9001", "SYN-O2")}


def test_flow_without_store_matches_any_store_and_empty_scope_skips_the_query() -> None:
    assert keys_for([("SP2", "SYN-001")]).orders == {(None, "SYN-O3")}
    session = FakeSession(FLOWS)
    keys = AffectedKeys()
    add_shipment_orders(
        session,  # type: ignore[arg-type]
        source_account_ref="primary",
        changed=[("", "SYN-001")],
        keys=keys,
    )
    assert session.calls == 0 and keys.is_empty()


def test_new_lingxing_wording_of_shipment_source_is_matched_too() -> None:
    """领星 12-12 起成本来源写「发货单:单号」：发货单明细变了照样能找回用到它的订单。"""
    assert keys_for([("SP3", "SYN-001")]).orders == {("9001", "SYN-O4")}
