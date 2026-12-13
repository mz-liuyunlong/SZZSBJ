"""订单审核：成本数据同步之后，算出真正受影响的 (店铺, 账期)，只重算这些期（#377 终审）。

同步处理器只记"计算读的列真的变了"的行（新行、计算列变了、被删掉的行；重算修复 P0-01，
列清单见 calc_inputs），一律按 (店铺, 平台订单号) 记键（重算修复 P0-02）：
- 成本计价流水：变了的出库方向行的订单号；
- 发货单明细 / 抬头：当前流水里成本来源 = 这张发货单（明细还要 MSKU 对上）的订单号；
  没有流水用到它，就没有订单行用到它，不用重算（add_shipment_orders）；
- 出库单：新旧两份的平台订单号（自发货订单行按订单号找出库单）。
(店铺, MSKU) 键仍保留给页面 / 人工用，同步不再按 MSKU 记。
店铺为空（成本计价流水没认出店铺）= 任何店铺。MSKU 比较一律 lower(btrim())，
和 Listing 匹配口径一致。两种键都拿不到的行记进 unresolved：不投递、不退回全量，
由执行层记日志和运行事件，财务在页面「重算」补。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import SettlementOrderLine
from app.modules.walmart_bills.models import WalmartBillLine
from app.modules.warehouse_wfs.inventory_flow_models import WfsCostValuationFlowOds

CHUNK = 500
SHIPMENT_PREFIX = "shipment:"  # 同 rules.SHIPMENT_PREFIX：流水成本来源里的发货单
# 同 rules.SHIPMENT_PREFIXES：领星 12-12 起写「发货单:单号」，两种都认
SHIPMENT_PREFIXES: tuple[str, ...] = (SHIPMENT_PREFIX, "发货单:", "发货单：")


def norm_msku(value: object) -> str | None:
    """MSKU 归一：去首尾空格、转小写（数据库侧用 lower(btrim())，同一口径）。"""
    if not isinstance(value, str):
        return None
    text = value.strip(" ").lower()
    return text or None


def norm_order(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip(" ")
    return text or None


@dataclass(slots=True)
class AffectedKeys:
    """一次同步里内容真的变了的行，换算成订单行能对上的键。"""

    mskus: set[tuple[str | None, str]] = field(default_factory=set)
    orders: set[tuple[str | None, str]] = field(default_factory=set)
    unresolved: int = 0

    def add(
        self,
        store_id: str | None,
        *,
        mskus: Iterable[object] = (),
        orders: Iterable[object] = (),
    ) -> None:
        """记一行；这一行 MSKU 和订单号都拿不到就算 unresolved。"""
        store = store_id or None
        found = False
        for raw in mskus:
            msku = norm_msku(raw)
            if msku is not None:
                self.mskus.add((store, msku))
                found = True
        for raw in orders:
            order = norm_order(raw)
            if order is not None:
                self.orders.add((store, order))
                found = True
        if not found:
            self.unresolved += 1

    def merge(self, other: AffectedKeys) -> None:
        self.mskus |= other.mskus
        self.orders |= other.orders
        self.unresolved += other.unresolved

    def clear(self) -> None:
        self.mskus.clear()
        self.orders.clear()
        self.unresolved = 0

    def is_empty(self) -> bool:
        return not self.mskus and not self.orders and not self.unresolved

    def summary(self) -> dict[str, object]:
        """只给条数，不带 MSKU / 订单号原文（运行事件和日志用）。"""
        return {
            "msku_keys": len(self.mskus),
            "order_keys": len(self.orders),
            "unresolved_rows": self.unresolved,
        }


def _chunks(values: Sequence[Any]) -> Iterable[Sequence[Any]]:
    for start in range(0, len(values), CHUNK):
        yield values[start : start + CHUNK]


def add_shipment_orders(
    session: Session,
    *,
    source_account_ref: str,
    changed: Iterable[tuple[str, str | None]],
    keys: AffectedKeys,
) -> None:
    """发货单明细 / 抬头变了 → 记当前流水里用到它的订单（重算修复 P0-02）。

    changed：(发货单号, MSKU)；MSKU 为 None 表示整张单（抬头变了，所有 MSKU 都算）。
    计算只经流水「成本来源 = shipment:发货单号」读发货单，所以只看现行的出库方向、带订单号的流水；
    明细还要 MSKU 对上（忽略大小写和首尾空格）。没有流水用到的发货单不记任何键。
    """
    wanted: dict[str, set[str] | None] = {}
    for code, msku in changed:
        if not code:
            continue
        if msku is None:
            wanted[code] = None
        elif code not in wanted:
            wanted[code] = {m for m in [norm_msku(msku)] if m}
        elif wanted[code] is not None:
            normalized = norm_msku(msku)
            if normalized:
                wanted[code].add(normalized)  # type: ignore[union-attr]
    if not wanted:
        return
    flow = WfsCostValuationFlowOds
    source = func.btrim(flow.cost_source)
    for part in _chunks(sorted(wanted)):
        rows = session.execute(
            select(flow.store_id, flow.order_number, flow.msku, source).where(
                flow.source_account_ref == source_account_ref,
                flow.is_current.is_(True),
                flow.quantity < 0,
                flow.order_number.is_not(None),
                source.in_([prefix + code for code in part for prefix in SHIPMENT_PREFIXES]),
            )
        ).all()
        for store_id, order_number, msku, cost_source in rows:
            prefix = next((p for p in SHIPMENT_PREFIXES if cost_source.startswith(p)), "")
            code = cost_source[len(prefix) :]
            if not prefix or code not in wanted:
                continue
            mskus = wanted[code]
            if mskus is None or norm_msku(msku) in mskus:
                keys.add(store_id, orders=[order_number])


def _customer_orders_of_po(
    session: Session,
    *,
    source_account_ref: str,
    store_orders: Sequence[tuple[str, str]],
    any_orders: Sequence[str],
) -> set[tuple[str, str]]:
    """账单里采购单号对得上这些号、客户订单号不同的行 → (店铺, 客户订单号)。"""
    bill = WalmartBillLine
    po = func.btrim(bill.purchase_order_no)
    customer = func.btrim(bill.customer_order_no)
    base = (
        select(bill.store_id, customer)
        .where(
            bill.source_account_ref == source_account_ref,
            bill.customer_order_no.is_not(None),
            customer != po,
        )
        .distinct()
    )
    out: set[tuple[str, str]] = set()

    def collect(condition: Any) -> None:
        for store_id, order_no in session.execute(base.where(condition)).all():
            if order_no:
                out.add((store_id, order_no))

    for part in _chunks(list(store_orders)):
        collect(tuple_(bill.store_id, po).in_(list(part)))
    for part in _chunks(list(any_orders)):
        collect(po.in_(list(part)))
    return out


def affected_periods(
    session: Session, *, source_account_ref: str, keys: AffectedKeys
) -> list[tuple[str, str]]:
    """当前版本订单行里对得上这些键的 (店铺, 账期)；没对上的键不产生任何重算。"""
    line = SettlementOrderLine
    msku = func.lower(func.btrim(line.msku))
    order = func.btrim(line.platform_order_no)
    base = (
        select(line.store_id, line.period_key)
        .where(line.source_account_ref == source_account_ref, line.is_current.is_(True))
        .distinct()
    )
    found: set[tuple[str, str]] = set()

    def collect(condition: Any) -> None:
        for store_id, period_key in session.execute(base.where(condition)).all():
            found.add((store_id, period_key))

    store_mskus = sorted((s, m) for s, m in keys.mskus if s is not None)
    any_mskus = sorted({m for s, m in keys.mskus if s is None})
    store_orders = sorted((s, o) for s, o in keys.orders if s is not None)
    any_orders = sorted({o for s, o in keys.orders if s is None})
    # 领星出库单的平台单号常是沃尔玛采购单号（PO），订单行存的是客户订单号：
    # 按账单行把 PO 换成同店的客户订单号，再一起对（Rocky 2026-12-03）
    extra = _customer_orders_of_po(
        session,
        source_account_ref=source_account_ref,
        store_orders=store_orders,
        any_orders=any_orders,
    )
    store_orders = sorted(set(store_orders) | extra)
    for part in _chunks(store_mskus):
        collect(tuple_(line.store_id, msku).in_(list(part)))
    for part in _chunks(any_mskus):
        collect(msku.in_(list(part)))
    for part in _chunks(store_orders):
        collect(tuple_(line.store_id, order).in_(list(part)))
    for part in _chunks(any_orders):
        collect(order.in_(list(part)))
    return sorted(found)
