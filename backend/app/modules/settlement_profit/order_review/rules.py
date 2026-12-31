"""订单审核的纯计算规则（PRP §8.1～§8.4）：不碰数据库，输入都是普通数据结构。

一期一店：账单明细 → 订单行（订单号 × 订单行号 × GTIN）→ 收入 / 费用列 → 货本（按成本计价流水的段）
→ 待审原因 / 自动通过。金额全程 Decimal；分段加权用件数，合计按列精度（4 位）规范化。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from app.modules.settlement_profit.transaction_types import categorize, type_code

MONEY_Q = Decimal("0.0001")
QTY_Q = Decimal("0.0001")
ZERO = Decimal("0")

SHIPMENT_PREFIX = "shipment:"
# 领星成本计价流水的「成本来源」写发货单的写法：12-11 及以前是「shipment:单号」，12-12 起领星改成
# 「发货单:单号」（生产 12-12 03:58 那次拉取全部是新写法）。两种都认，单号相同；全角冒号一并认。
SHIPMENT_PREFIXES: tuple[str, ...] = (SHIPMENT_PREFIX, "发货单:", "发货单：")


def shipment_code(source: str) -> str | None:
    """成本来源是发货单时返回发货单号（去掉前缀和首尾空格），否则 None。"""
    for prefix in SHIPMENT_PREFIXES:
        if source.startswith(prefix):
            return source[len(prefix) :].strip() or None
    return None


# 录入范围 MSKU × 平台订单号（自发货订单、流水没覆盖的差额段）；
# 迁移 0101 的 scope_ref_matches 第三种
ORDER_SCOPE_PREFIX = "order:"
FIXED_VALUE_SOURCE = "无源单配置-固定值"
LAST_RECEIVED_SOURCE = "无源单配置-最近签收成本"

# 退货入库的退款描述（件数回仓才冲货本，§8.3 第 5 条）；免退货 / 卖家主动退款 / 拒付不回仓。
RETURNED_REFUND_DESCRIPTIONS = frozenset({"Return Refund", "Seller Initiated Returns"})

CostSourceKind = Literal["shipment", "fixed_value", "last_received", "missing", "outbound", "entry"]


# --------------------------------------------------------------------------- 输入


@dataclass(frozen=True, slots=True)
class BillRow:
    transaction_type: str | None
    transaction_description: str | None
    amount_type: str | None
    amount: Decimal
    currency_code: str
    ship_qty: int | None
    customer_order_no: str | None
    customer_order_line_no: str | None
    purchase_order_no: str | None
    purchase_order_line_no: str | None
    partner_gtin: str | None
    partner_item_id: str | None
    fulfillment_type: str | None
    posted_date: date | None
    report_key: str
    report_date: date


@dataclass(frozen=True, slots=True)
class FlowSegment:
    """成本计价流水一段（订单发货）：件数取绝对值。"""

    cost_source: str | None
    msku: str | None
    gtin: str | None
    quantity: Decimal
    business_number: str | None
    purchase_total: Decimal | None
    logistics_total: Decimal | None
    other_total: Decimal | None
    currency_code: str | None
    row_hash: str
    # 领星 businessType 原值，只记录不判定（订单发货的编码待首次探测后再收紧）
    business_type: str | None = None
    unmapped_store: bool = False


@dataclass(frozen=True, slots=True)
class ShipmentDetail:
    shipping_list_code: str
    msku: str
    purchase_price: Decimal | None
    head_stock_price: Decimal | None
    per_firstlet_cost: Decimal | None
    per_tax: Decimal | None
    wfs_stock_price: Decimal | None
    currency_code: str | None
    logistics_way: str | None


@dataclass(frozen=True, slots=True)
class ShipmentHeader:
    shipping_list_code: str
    logistics_provider_id: str | None
    logistics_provider_name: str | None


@dataclass(frozen=True, slots=True)
class OutboundItem:
    """销售出库单 items 一行（#370 同步保留的键）。

    seller_sku = MSKU，apportion_freight = 该行分摊运费。
    """

    msku: str | None
    count: Decimal | None
    apportion_freight: Decimal | None
    currency_code: str | None
    purchase_cny: Decimal | None = None
    head_cny: Decimal | None = None
    statement_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OutboundOrder:
    outbound_order_no: str
    logistics_fee: Decimal | None
    currency_code: str | None
    items: tuple[OutboundItem, ...] = ()
    # 出库单状态原值（#370 同步存 status_name，没有时存 status 编码）
    order_status: str | None = None


# 出库单状态（刘云龙 11-27 终审拍板）：已截单 / 已作废不计运费；只有确认已发出的才计；
# 其余（空、编码、没见过的名称）一律"待核实"，尾程留空不自动算。
# 枚举值按领星页面上的状态名先列，首次探测拿到真实取值后再在决策文件里确认、补全。
OUTBOUND_SHIPPED_STATUSES = frozenset({"已出库", "已发货"})
OUTBOUND_EXCLUDED_STATUSES = frozenset({"已截单", "已作废", "已取消"})


@dataclass(frozen=True, slots=True)
class CostEntry:
    id: str
    msku: str
    scope_ref: str
    purchase_cny: Decimal | None
    head_cny: Decimal | None
    last_leg_cny: Decimal | None
    entry_kind: str
    status: str


@dataclass(frozen=True, slots=True)
class ReviewSettings:
    # PR-B（Rocky 2026-12-10）：自动通过不再看 WFS 承运商清单，设置项 wfs_carrier_provider_ids
    # 不再读取（设置表里那条旧行保留不动）
    bill_month_cutoff_day: int = 5


@dataclass(frozen=True, slots=True)
class OriginalLine:
    """退款行要冲回的原订单行：货本单价（¥ / 件）与审核结论。"""

    quantity: Decimal
    purchase_cny: Decimal | None
    head_cny: Decimal | None
    last_leg_cny: Decimal | None
    auto_passed: bool
    msku: str | None


class Lookups:
    """计算需要的查表；由 calc 层用数据库实现，测试用字典实现。"""

    def flow_segments(self, order_nos: Iterable[str], gtin: str | None) -> list[FlowSegment]:
        raise NotImplementedError

    def shipment_detail(self, code: str, msku: str) -> ShipmentDetail | None:
        raise NotImplementedError

    def shipment_header(self, code: str) -> ShipmentHeader | None:
        raise NotImplementedError

    def outbound_orders(self, platform_order_no: str) -> list[OutboundOrder]:
        """该平台订单号下的全部销售出库单（一单可能拆多个包裹）。"""
        raise NotImplementedError

    def cost_entry(self, msku: str, scope_ref: str) -> CostEntry | None:
        raise NotImplementedError

    # 下面四个查表的参数都是账单的 Partner Item Id：它是店铺 SKU（MSKU），不是沃尔玛 ItemID。
    def owner_for_item(self, item_id: str | None) -> str | None:
        raise NotImplementedError

    def msku_for_item(self, item_id: str | None) -> str | None:
        raise NotImplementedError

    def listing_item_id(self, item_id: str | None) -> str | None:
        """店铺 SKU 对应 Listing 的沃尔玛 ItemID；查不到返回 None。"""
        return None

    def local_sku_for_item(self, item_id: str | None) -> str | None:
        """店铺 SKU 对应 Listing 的本地 SKU；查不到返回 None。"""
        return None

    def fx_rate(self, month: date) -> Decimal | None:
        raise NotImplementedError

    def original_line(
        self, platform_order_no: str, order_line_no: str, gtin: str | None
    ) -> OriginalLine | None:
        raise NotImplementedError


# --------------------------------------------------------------------------- 输出


@dataclass(slots=True)
class ComputedLine:
    line_key: str
    line_kind: str
    fulfillment_type: str
    platform_order_no: str
    order_line_no: str
    gtin: str | None
    item_id: str | None
    sku: str | None
    msku: str | None
    owner_id: str | None
    posted_date: date | None
    period_key: str
    report_date: date
    bill_month: date
    quantity: Decimal
    transaction_types: list[str]
    sales_usd: Decimal = ZERO
    refund_usd: Decimal = ZERO
    promotion_usd: Decimal = ZERO
    commission_usd: Decimal = ZERO
    return_fee_usd: Decimal = ZERO
    tax_withheld_usd: Decimal = ZERO
    wfs_fulfillment_fee_usd: Decimal = ZERO
    mcf_fee_usd: Decimal = ZERO
    settlement_amount_usd: Decimal = ZERO
    purchase_cny: Decimal | None = None
    head_cny: Decimal | None = None
    last_leg_cny: Decimal | None = None
    cost_total_cny: Decimal | None = None
    cost_total_usd: Decimal | None = None
    # 采购订单号（PO 号）只是展示 / 搜索用，不进内容摘要：有没有它不算「内容变了」
    purchase_order_no: str | None = None
    fx_rate: Decimal | None = None
    fx_month: date | None = None
    fx_status: str = "missing"
    cost_sources: list[dict[str, Any]] = field(default_factory=list)
    cost_entry_ids: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    auto_passed: bool = False
    content_hash: str = ""


# --------------------------------------------------------------------------- 工具


def money(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(MONEY_Q, rounding=ROUND_HALF_UP)


def qty(value: Decimal | int | None) -> Decimal:
    return (Decimal(value or 0)).quantize(QTY_Q, rounding=ROUND_HALF_UP)


def bill_month_of(report_date: date, cutoff_day: int) -> date:
    """账单日 ≤ 次月 cutoff 号算上月（§8.2，默认 5 号）。"""
    if report_date.day <= cutoff_day:
        year, month = (report_date.year, report_date.month - 1)
        if month == 0:
            year, month = year - 1, 12
        return date(year, month, 1)
    return date(report_date.year, report_date.month, 1)


def fulfillment_of(value: str | None) -> str:
    text = (value or "").strip().lower()
    return "wfs" if "wfs" in text or "walmart-fulfilled" in text else "seller"


def line_key_of(
    store_id: str, report_key: str, order_no: str, line_no: str, gtin: str | None
) -> str:
    return f"{store_id}|{report_key}|{order_no}|{line_no}|{gtin or ''}"


def _text(value: str | None) -> str:
    return (value or "").strip()


# --------------------------------------------------------------------------- 分组


@dataclass(slots=True)
class OrderGroup:
    order_no: str
    line_no: str
    gtin: str | None
    purchase_order_no: str | None
    rows: list[BillRow]
    seller_quantity: Decimal | None = None
    sale_pos: dict[str, int] = field(default_factory=dict)
    ambiguous_po: bool = False

    def lookup_numbers(self) -> list[str]:
        numbers = [self.order_no, self.purchase_order_no, *self.sale_pos]
        return list(dict.fromkeys(n for n in numbers if n))


def group_order_rows(rows: Iterable[BillRow]) -> list[OrderGroup]:
    """账单行按 订单号 × 订单行号 × GTIN 归组；没有订单号或不属于订单级的行丢掉（店铺级另算）。"""
    groups: dict[tuple[str, str, str], OrderGroup] = {}
    owners: dict[tuple[str, str], OrderGroup] = {}
    for row in rows:
        category = categorize(row.transaction_type, row.transaction_description, row.amount_type)
        if category in {"store", "excluded"}:
            continue
        order_no = _text(row.customer_order_no) or _text(row.purchase_order_no)
        if not order_no:
            continue
        line_no = _text(row.customer_order_line_no) or _text(row.purchase_order_line_no) or "1"
        gtin = _text(row.partner_gtin) or None
        key = (order_no, line_no, gtin or "")
        group = groups.get(key)
        if group is None:
            group = OrderGroup(
                order_no=order_no,
                line_no=line_no,
                gtin=gtin,
                purchase_order_no=_text(row.purchase_order_no) or None,
                rows=[],
            )
            groups[key] = group
        elif group.purchase_order_no is None:
            # 同一账单行的不同费用明细可能只有其中一笔带 PO。
            group.purchase_order_no = _text(row.purchase_order_no) or None
        group.rows.append(row)
        po = _text(row.purchase_order_no)
        if category == "sales" and po:
            group.sale_pos[po] = group.sale_pos.get(po, 0) + (row.ship_qty or 0)
            owner = owners.setdefault((po, gtin or ""), group)
            if owner is not group:
                owner.ambiguous_po = group.ambiguous_po = True
    return list(groups.values())


# --------------------------------------------------------------------------- 一行


def _amounts(group: OrderGroup) -> tuple[dict[str, Decimal], list[str], Decimal, str]:
    totals: dict[str, Decimal] = {}
    types: list[str] = []
    quantity = ZERO
    kinds: set[str] = set()
    for row in group.rows:
        category = categorize(row.transaction_type, row.transaction_description, row.amount_type)
        totals[category] = totals.get(category, ZERO) + row.amount
        code = type_code(row.transaction_type, row.transaction_description, row.amount_type)
        if code not in types:
            types.append(code)
        if category == "sales":
            kinds.add("sale")
            quantity += Decimal(row.ship_qty or 0)
        elif category == "refund" and _text(row.amount_type) == "Product Price":
            kinds.add("refund")
            quantity -= Decimal(row.ship_qty or 0)
        elif category == "mcf_fee":
            kinds.add("mcf")
    if "sale" in kinds:
        kind = "sale"
    elif "refund" in kinds:
        kind = "refund"
    elif "mcf" in kinds:
        kind = "mcf"
    else:
        kind = "sale"
    return totals, sorted(types), quantity, kind


@dataclass(slots=True)
class _Segment:
    kind: CostSourceKind
    quantity: Decimal
    msku: str | None
    scope_ref: str | None
    purchase: Decimal | None
    head: Decimal | None
    last_leg: Decimal | None
    reasons: list[str]
    detail: dict[str, Any]
    entry_id: str | None = None


def _apply_entry(segment: _Segment, entry: CostEntry | None, *, with_last_leg: bool) -> None:
    """旧的发货单 / 出库单范围录入：整体覆盖（None 也覆盖），PR-B 之前录的照此生效。"""
    if entry is None or entry.status == "revoked":
        return
    segment.detail.setdefault("source_kind", segment.kind)
    segment.kind = "entry"
    segment.entry_id = entry.id
    segment.purchase = money(entry.purchase_cny)
    segment.head = money(entry.head_cny)
    if with_last_leg:
        segment.last_leg = money(entry.last_leg_cny)
    segment.reasons = []
    segment.detail["entry_kind"] = entry.entry_kind
    segment.detail["entry_scope"] = "document"


def _apply_order_entry(segment: _Segment, entry: CostEntry | None, *, with_last_leg: bool) -> None:
    """订单范围录入（PR-B 第 4、7 项，店铺 + MSKU + 订单号）：按项覆盖，录入里某项为空就用这一段
    按来源算出的值（PRP §1-3）。和旧的发货单 / 出库单范围录入（_apply_entry，整体覆盖）分开。"""
    if entry is None or entry.status == "revoked":
        return
    segment.detail.setdefault("source_kind", segment.kind)
    segment.kind = "entry"
    segment.entry_id = entry.id
    segment.detail["entry_kind"] = entry.entry_kind
    segment.detail["entry_scope"] = "order"
    if entry.purchase_cny is not None:
        segment.purchase = money(entry.purchase_cny)
    if entry.head_cny is not None:
        segment.head = money(entry.head_cny)
    if with_last_leg and entry.last_leg_cny is not None:
        segment.last_leg = money(entry.last_leg_cny)


def _flow_cost(flow: FlowSegment) -> tuple[Decimal | None, Decimal | None]:
    """流水这一段的单位成本（PR-B 第 1 项）：采购价 = 采购成本 ÷ 件数；头程 = (头程成本 + 其他成本)
    ÷ 件数。单价四舍五入到 0.0001，以单价为准。"""
    if flow.quantity <= 0:
        return None, None
    purchase = None if flow.purchase_total is None else abs(flow.purchase_total) / flow.quantity
    head = None
    if flow.logistics_total is not None or flow.other_total is not None:
        head = (abs(flow.logistics_total or ZERO) + abs(flow.other_total or ZERO)) / flow.quantity
    return money(purchase), money(head)


def _source_segment(flow: FlowSegment, lookups: Lookups, *, seller: bool) -> _Segment:
    """流水一段 → 成本段（PR-B 第 1、2、8 项）。

    成本一律取流水这一段（不再用发货单明细四项）；固定值的流水成本不用、不预填，留空待人工录
    （Rocky 2026-12-09：固定值一定是错的）；最近签收照取。来源认不出的段同「缺成本」。
    旧范围录入（发货单 / 出库单）仍整体覆盖（PRP §1-3 第二优先）；自发货的录入范围在订单上。"""
    source = _text(flow.cost_source)
    msku = _text(flow.msku) or None
    number = _text(flow.business_number)
    kind: CostSourceKind
    code = shipment_code(source)
    if code is not None:
        kind = "shipment"
        scope: str | None = f"shipping:{code}"
    else:
        code = None
        kind = (
            "fixed_value"
            if source == FIXED_VALUE_SOURCE
            else "last_received"
            if source == LAST_RECEIVED_SOURCE
            else "missing"
        )
        scope = f"outbound:{number}" if number else None
    purchase, head = (None, None) if kind in ("fixed_value", "missing") else _flow_cost(flow)
    detail: dict[str, Any] = {
        "cost_source": flow.cost_source,
        "business_type": flow.business_type,
        "business_number": flow.business_number,
        "flow_row_hash": flow.row_hash,
    }
    if code:
        detail["shipping_list_code"] = code
    segment = _Segment(
        kind=kind,
        quantity=flow.quantity,
        msku=msku,
        scope_ref=scope,
        purchase=purchase,
        head=head,
        last_leg=None,
        reasons=[],
        detail=detail,
    )
    if msku and scope and not seller:
        _apply_entry(segment, lookups.cost_entry(msku, scope), with_last_leg=False)
    return segment


def _positive(value: Decimal | None) -> bool:
    return value is not None and value > 0


def _segment_reasons(segment: _Segment) -> list[str]:
    """一段的待审原因（PR-B 第 2、3、8 项，PRP §1-2）：套用了人工录入 → manual_entry；否则按来源：
    固定值 → fixed_value_manual，最近签收 → last_received，没有来源 → cost_missing。采购价或头程
    为空 / 为 0（固定值、缺来源没录过的不重复标）→ cost_zero。"""
    reasons: list[str] = []
    if segment.entry_id:
        reasons.append("manual_entry")
    elif segment.kind == "fixed_value":
        reasons.append("fixed_value_manual")
    elif segment.kind == "last_received":
        reasons.append("last_received")
    elif segment.kind == "missing":
        reasons.append("cost_missing")
    manual_blank = not segment.entry_id and segment.kind in ("fixed_value", "missing")
    if not manual_blank and not (_positive(segment.purchase) and _positive(segment.head)):
        reasons.append("cost_zero")
    return reasons


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(money(value))


def _weighted(segments: list[_Segment], attr: str) -> Decimal | None:
    """按件数加权合计；任何一段缺值整列为空（不拿半截数当货本）。"""
    total = ZERO
    for segment in segments:
        value = getattr(segment, attr)
        if value is None:
            return None
        total += value * segment.quantity
    return money(total)


def compute_line(
    group: OrderGroup,
    *,
    store_id: str,
    lookups: Lookups,
    settings: ReviewSettings,
) -> ComputedLine:
    totals, types, quantity, kind = _amounts(group)
    first = group.rows[0]
    # MCF 行账单里没有履约类型：按 §0.3 走 WFS 同一规则（经 costSource 定位发货单），不当自发货
    # 费用明细可能先到且没有履约方式。优先使用商品金额行的履约方式。
    fulfillment_value = next(
        (
            r.fulfillment_type
            for r in group.rows
            if r.amount_type == "Product Price" and _text(r.fulfillment_type)
        ),
        None,
    ) or next((r.fulfillment_type for r in group.rows if _text(r.fulfillment_type)), None)
    wfs_fee_only_evidence = not fulfillment_value and "wfs_fulfillment_fee" in totals
    fulfillment = (
        "wfs" if kind == "mcf" or wfs_fee_only_evidence else fulfillment_of(fulfillment_value)
    )
    # 账单 Partner Item Id = 店铺 SKU；沃尔玛 ItemID、本地 SKU、负责人都经 Listing 查
    store_sku = next(
        (_text(r.partner_item_id) for r in group.rows if _text(r.partner_item_id)), None
    )
    report_date = first.report_date
    line = ComputedLine(
        line_key=line_key_of(store_id, first.report_key, group.order_no, group.line_no, group.gtin),
        line_kind=kind,
        fulfillment_type=fulfillment,
        platform_order_no=group.order_no,
        order_line_no=group.line_no,
        purchase_order_no=group.purchase_order_no,
        gtin=group.gtin,
        item_id=lookups.listing_item_id(store_sku),
        sku=lookups.local_sku_for_item(store_sku),
        msku=lookups.msku_for_item(store_sku),
        owner_id=lookups.owner_for_item(store_sku),
        posted_date=min((r.posted_date for r in group.rows if r.posted_date), default=None),
        period_key=first.report_key,
        report_date=report_date,
        bill_month=bill_month_of(report_date, settings.bill_month_cutoff_day),
        quantity=qty(quantity),
        transaction_types=types,
        sales_usd=money(totals.get("sales", ZERO)) or ZERO,
        refund_usd=money(totals.get("refund", ZERO)) or ZERO,
        promotion_usd=money(totals.get("promotion", ZERO)) or ZERO,
        commission_usd=money(totals.get("commission", ZERO)) or ZERO,
        return_fee_usd=money(totals.get("return_fee", ZERO)) or ZERO,
        tax_withheld_usd=money(totals.get("tax_withheld", ZERO)) or ZERO,
        wfs_fulfillment_fee_usd=money(totals.get("wfs_fulfillment_fee", ZERO)) or ZERO,
        mcf_fee_usd=money(totals.get("mcf_fee", ZERO)) or ZERO,
    )
    line.settlement_amount_usd = money(sum(totals.values(), ZERO)) or ZERO

    if kind == "refund":
        _refund_cost(line, group, lookups)
    else:
        _sale_cost(line, group, lookups, settings)

    # 商品没有负责人就留空，不挂待审、不挡审核（Rocky 2026-12-12）；owner_missing 只留给历史行显示
    line.reasons = sorted(set(line.reasons))
    line.auto_passed = bool(line.auto_passed and not line.reasons)
    _fx(line, lookups)
    line.content_hash = content_hash(line)
    return line


def _split_flows(group: OrderGroup, lookups: Lookups, line: ComputedLine) -> list[FlowSegment]:
    """拆单只用逐单核平的采购单流水，避免叠加客户订单号下的同笔成本。"""
    if group.ambiguous_po or not group.gtin or sum(group.sale_pos.values()) != line.quantity:
        return []
    result: list[FlowSegment] = []
    for po, units in sorted(group.sale_pos.items()):
        parts = lookups.flow_segments([po], group.gtin)
        if units <= 0 or sum(part.quantity for part in parts) != units:
            return []
        if any(
            part.unmapped_store or part.gtin != group.gtin or (line.msku and part.msku != line.msku)
            for part in parts
        ):
            return []
        result.extend(parts)
    return result


def _sale_cost(
    line: ComputedLine, group: OrderGroup, lookups: Lookups, settings: ReviewSettings
) -> None:
    del settings  # PR-B 起成本规则不读设置（承运商清单已停用）
    # 客户订单号和 PO 号常常相同：去重后再查流水，免得同一段取两遍
    order_nos = list(dict.fromkeys(n for n in (group.order_no, group.purchase_order_no) if n))
    seller = line.fulfillment_type == "seller"
    sold = line.quantity
    # 自发货销售不使用 WFS 成本，保留净件数为零的取消退款判定。
    flows = [] if seller and sold > 0 else lookups.flow_segments(order_nos, group.gtin)
    if (
        line.fulfillment_type == "wfs"
        and line.line_kind == "sale"
        and sold > 0
        and len(group.sale_pos) > 1
    ):
        split = _split_flows(group, lookups, line)
        if split:
            flows = split
        elif sum(f.quantity for f in flows) >= sold:
            # 首单超量可能碰巧抵掉后续缺口。仅允许独立、完整的客户订单流水兜底。
            customer = lookups.flow_segments([group.order_no], group.gtin)
            flows = (
                customer
                if group.order_no not in group.sale_pos
                and not group.ambiguous_po
                and group.gtin
                and sum(f.quantity for f in customer) == sold
                and all(
                    not f.unmapped_store and f.gtin == group.gtin and f.msku == line.msku
                    for f in customer
                )
                else []
            )

    # 同期卖出又取消退款、净件数 0、未发货的自发货订单（§8.4 cancelled_refund）
    if seller and sold == 0 and line.refund_usd != 0 and not flows:
        line.reasons.append("cancelled_refund")
        line.purchase_cny = line.head_cny = line.last_leg_cny = ZERO
        line.cost_total_cny = ZERO
        line.cost_sources = [{"kind": "cancelled_refund", "quantity": "0"}]
        return

    if seller and sold > 0:
        segments = [_seller_cost(group, line, lookups)]
    else:
        segments = [_source_segment(flow, lookups, seller=seller) for flow in flows]

    covered = sum((s.quantity for s in segments), ZERO)
    if sold > 0 and covered < sold:
        # 流水没覆盖全部件数：差的那部分没有来源
        missing_msku = line.msku
        segments.append(
            _Segment(
                kind="missing",
                quantity=sold - covered,
                msku=missing_msku,
                scope_ref=f"{ORDER_SCOPE_PREFIX}{group.order_no}",
                purchase=None,
                head=None,
                last_leg=None,
                reasons=[],
                # 没有任何单据可挂：范围退化为 MSKU × 平台订单号（order: 前缀，见接口文档 §2）
                detail={"note": "flow_not_covering", "scope_kind": "platform_order"},
            )
        )

    if seller:
        _seller_last_leg(line, group, segments, lookups)

    # 订单范围录入（店铺 + MSKU + 客户订单号）覆盖这一单这个 MSKU 的全部段，优先于旧范围录入和来源
    order_scope = f"{ORDER_SCOPE_PREFIX}{group.order_no}"
    fallback_msku = line.msku or next((s.msku for s in segments if s.msku), None)
    for segment in segments:
        entry_msku = segment.msku or fallback_msku
        if entry_msku:
            _apply_order_entry(
                segment, lookups.cost_entry(entry_msku, order_scope), with_last_leg=seller
            )
        segment.reasons = _segment_reasons(segment)

    for segment in segments:
        line.reasons.extend(segment.reasons)
        if segment.entry_id:
            line.cost_entry_ids.append(segment.entry_id)
    if not segments:
        line.reasons.append("cost_missing")

    line.cost_sources = [
        {
            "kind": s.kind,
            "quantity": str(s.quantity),
            "msku": s.msku,
            "scope_ref": s.scope_ref,
            "purchase_cny": _s(s.purchase),
            "head_cny": _s(s.head),
            "last_leg_cny": _s(s.last_leg),
            "reasons": s.reasons,
            "entry_id": s.entry_id,
            **s.detail,
        }
        for s in segments
    ]
    line.purchase_cny = _weighted(segments, "purchase") if segments else None
    line.head_cny = _weighted(segments, "head") if segments else None
    if seller:
        line.last_leg_cny = _weighted(segments, "last_leg") if segments else None
        # 同一商品的订单尾程单价乘账单件数。流水段可能覆盖更多件，不能多扣尾程。
        if (
            segments
            and covered > sold >= ZERO
            and all(s.last_leg == segments[0].last_leg for s in segments)
        ):
            unit = segments[0].last_leg
            line.last_leg_cny = money(unit * sold) if unit is not None else None
    else:
        line.last_leg_cny = None
    parts = [line.purchase_cny, line.head_cny] + ([line.last_leg_cny] if seller else [])
    present = [p for p in parts if p is not None]
    line.cost_total_cny = money(sum(present, ZERO)) if len(present) == len(parts) else None
    if line.msku is None:
        line.msku = next((s.msku for s in segments if s.msku), None)
    if seller:
        line.reasons.append("self_fulfilled")
    # 自动通过只认发货单来源；套用了人工录入（entry）的段要走初审 / 终审（#373 复审 P1）
    line.auto_passed = (
        not seller
        and bool(segments)
        and all(s.kind == "shipment" for s in segments)
        and all(not s.reasons for s in segments)
        and covered >= sold
    )


def _outbounds_of(group: OrderGroup, lookups: Lookups) -> list[OutboundOrder]:
    """该订单的销售出库单：客户订单号、采购单号（PO）两个号都查，按出库单号去重。

    领星销售出库单的平台单号存的常常是沃尔玛采购单号（1291…），客户订单号（2000…）
    在领星是参考号；只按客户订单号查会找不到出库单（Rocky 2026-12-03，生产 35 / 55 行）。
    """
    order_nos = dict.fromkeys(n for n in (group.order_no, group.purchase_order_no) if n)
    seen: set[str] = set()
    found: list[OutboundOrder] = []
    for order_no in order_nos:
        for outbound in lookups.outbound_orders(order_no):
            if outbound.outbound_order_no in seen:
                continue
            seen.add(outbound.outbound_order_no)
            found.append(outbound)
    return found


def prepare_seller_quantities(groups: list[OrderGroup], lookups: Lookups) -> None:
    """同一商品可能拆成多条账单行，按整组核对出库件数，分别按本行件数计价。"""
    grouped: dict[tuple[str, tuple[str, ...]], list[tuple[OrderGroup, Decimal]]] = {}
    for group in groups:
        if not any(
            r.amount_type == "Product Price" and fulfillment_of(r.fulfillment_type) == "seller"
            for r in group.rows
        ):
            continue
        _, _, quantity, kind = _amounts(group)
        if kind != "sale" or quantity <= 0:
            continue
        item = next(
            (_text(r.partner_item_id) for r in group.rows if _text(r.partner_item_id)), None
        )
        msku = lookups.msku_for_item(item)
        if not msku:
            continue
        numbers = tuple(
            sorted(
                order.outbound_order_no
                for order in _outbounds_of(group, lookups)
                if _text(order.order_status) in OUTBOUND_SHIPPED_STATUSES
                and any(_text(i.msku) == msku for i in order.items)
            )
        )
        if numbers:
            grouped.setdefault((msku, numbers), []).append((group, quantity))
    for parts in grouped.values():
        total = sum((q for _, q in parts), ZERO)
        for group, _ in parts:
            group.seller_quantity = total


def _seller_cost(group: OrderGroup, line: ComputedLine, lookups: Lookups) -> _Segment:
    segment = _Segment("missing", line.quantity, line.msku, None, None, None, None, [], {})
    if not line.msku:
        return segment
    items = []
    for order in _outbounds_of(group, lookups):
        if _text(order.order_status) in OUTBOUND_EXCLUDED_STATUSES:
            continue
        for item in order.items:
            if _text(item.msku) != line.msku:
                continue
            if (
                _text(order.order_status) not in OUTBOUND_SHIPPED_STATUSES
                or item.count is None
                or item.count <= ZERO
                or not item.statement_ids
            ):
                return segment
            items.append(item)
    total = sum((i.count for i in items if i.count is not None), ZERO)
    if total != (group.seller_quantity or line.quantity):
        return segment

    def unit(field: str) -> Decimal | None:
        amount = ZERO
        for item in items:
            value = getattr(item, field)
            if value is None or item.count is None:
                return None
            amount += value * item.count
        return amount / total

    segment.kind = "outbound"
    segment.purchase = unit("purchase_cny")
    segment.head = unit("head_cny")
    segment.detail = {
        "cost_source": "海外仓销售出库流水",
        "statement_ids": sorted({s for i in items for s in i.statement_ids}),
    }
    return segment


def _seller_last_leg(
    line: ComputedLine, group: OrderGroup, segments: list[_Segment], lookups: Lookups
) -> None:
    """自发货尾程（#373 P1）。

    该平台订单号下全部出库单 items 里本 MSKU 的 apportion_freight 跨张累加，
    按本 MSKU 出库件数折成单价；不用整单 logistics_fee（一单多商品会把同一笔运费扣多次）。
    items 缺本 MSKU、缺分摊运费或缺件数 → 尾程留空、self_fulfilled 待审，不退回整单运费。
    录入范围 = MSKU × 平台订单号（一单拆多张出库单也只有一个范围）。"""
    if not segments:
        return
    msku = line.msku or next((s.msku for s in segments if s.msku), None)
    unit, total, outbounds, note = _msku_freight(
        msku, _outbounds_of(group, lookups), line.report_date, lookups
    )
    scope = f"{ORDER_SCOPE_PREFIX}{group.order_no}"
    for segment in segments:
        segment.scope_ref = scope
        segment.detail["scope_kind"] = "platform_order"
        segment.detail["outbound_order_nos"] = outbounds  # [{no, status, counted}]
        segment.detail["last_leg_prefill_cny"] = _s(unit)  # 单价，录入抽屉的默认值
        segment.detail["last_leg_msku_total_cny"] = _s(total)  # 本 MSKU 在该订单的运费合计
        if note:
            segment.detail["last_leg_note"] = note
        segment.last_leg = unit


def _freight_cny(
    amount: Decimal, currency: str | None, report_date: date, lookups: Lookups
) -> Decimal | None:
    code = _text(currency).upper()
    if code == "CNY":
        return amount
    if code == "USD":
        rate = lookups.fx_rate(report_date)
        return amount * rate if rate is not None and rate > ZERO else None
    return None


def _msku_freight(
    msku: str | None, outbounds: list[OutboundOrder], report_date: date, lookups: Lookups
) -> tuple[Decimal | None, Decimal | None, list[dict[str, Any]], str | None]:
    """返回（单价 ¥、合计 ¥、含本 MSKU 的出库单 [{no, status, counted}]、留空原因）。

    只看含本 MSKU 的出库单。已截单 / 已作废跳过；状态确认不了 → 整体留空待核实；
    本 MSKU 任何一行缺分摊运费或件数 → 整体留空，不按剩余件数半算（#373 终审）。
    """
    if not msku:
        return None, None, [], "msku_missing"
    total = ZERO
    count = ZERO
    listed: list[dict[str, Any]] = []
    blank: str | None = None
    for outbound in outbounds:
        mine = [item for item in outbound.items if _text(item.msku) == msku]
        if not mine:
            continue
        status = _text(outbound.order_status)
        counted = status in OUTBOUND_SHIPPED_STATUSES
        listed.append(
            {"no": outbound.outbound_order_no, "status": status or None, "counted": counted}
        )
        if status in OUTBOUND_EXCLUDED_STATUSES:
            continue
        if not counted:
            blank = blank or "outbound_status_unverified"
            continue
        for item in mine:
            if item.apportion_freight is None:
                blank = blank or "apportion_freight_missing"
                continue
            if item.count is None or item.count <= 0:
                blank = blank or "outbound_count_missing"
                continue
            cny = _freight_cny(
                item.apportion_freight,
                item.currency_code or outbound.currency_code,
                report_date,
                lookups,
            )
            if cny is None:
                blank = blank or "freight_currency_unconverted"
                continue
            total += cny
            count += item.count
    if blank is not None:
        # 半算会误导：单价和合计都不给
        return None, None, listed, blank
    if count <= 0:
        # 含本 MSKU 的出库单都已截单 / 作废（或根本没有）
        return None, None, listed, "msku_not_in_outbound"
    return money(total / count), money(total), listed, None


def _refund_cost(line: ComputedLine, group: OrderGroup, lookups: Lookups) -> None:
    """退款行一律不冲回成本，货本按 0（Rocky 2026-12-12）：退回来的货不管有没有被沃尔玛重新上架，
    都按「不要了」处理——卖出时扣的货本就是亏掉的，成本只会多算、利润只会少算，不会虚高。
    所以不再找原销售行算冲回，也不再有「找不到原销售行」「原销售行成本不全」两类待审。
    原销售行只用来补 MSKU（退款账单行常不带 SKU）。"""
    returned = any(
        _text(r.transaction_description) in RETURNED_REFUND_DESCRIPTIONS for r in group.rows
    )
    line.cost_sources = [{"kind": "refund", "returned": returned, "note": "refund_cost_zero"}]
    line.purchase_cny = line.head_cny = ZERO
    line.last_leg_cny = ZERO if line.fulfillment_type == "seller" else None
    line.cost_total_cny = ZERO
    line.auto_passed = True
    if line.msku is None:
        original = lookups.original_line(group.order_no, group.line_no, group.gtin)
        if original is not None and original.msku:
            line.msku = original.msku


def _fx(line: ComputedLine, lookups: Lookups) -> None:
    rate = lookups.fx_rate(line.report_date)
    line.fx_month = date(line.report_date.year, line.report_date.month, 1)
    if rate is None or rate <= 0:
        line.fx_rate = None
        line.fx_status = "missing"
        line.cost_total_usd = None
        return
    line.fx_rate = rate
    line.fx_status = "final"
    line.cost_total_usd = None if line.cost_total_cny is None else money(line.cost_total_cny / rate)


_HASH_FIELDS = (
    "line_key",
    "line_kind",
    "fulfillment_type",
    "platform_order_no",
    "order_line_no",
    "gtin",
    "item_id",
    "msku",
    "owner_id",
    "posted_date",
    "period_key",
    "bill_month",
    "quantity",
    "transaction_types",
    "sales_usd",
    "refund_usd",
    "promotion_usd",
    "commission_usd",
    "return_fee_usd",
    "tax_withheld_usd",
    "wfs_fulfillment_fee_usd",
    "mcf_fee_usd",
    "settlement_amount_usd",
    "purchase_cny",
    "head_cny",
    "last_leg_cny",
    "cost_total_cny",
    "cost_total_usd",
    "fx_rate",
    "fx_status",
    "cost_sources",
    "cost_entry_ids",
    "reasons",
    "auto_passed",
)


def content_hash(line: ComputedLine) -> str:
    """只算业务字段（§8.1）：不含 id、版本、时间戳、同步批次。"""

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in sorted(value.items())}
        return value

    payload = {name: normalize(getattr(line, name)) for name in _HASH_FIELDS}
    # 第 6 项（R10）：流水 row_hash 跨天大面积变化，只留在 cost_sources 里，不进内容摘要
    payload["cost_sources"] = [
        {k: v for k, v in source.items() if k != "flow_row_hash"}
        if isinstance(source, dict)
        else source
        for source in payload["cost_sources"]
    ]
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# 审核关心的字段（PRP §1-4）：变了才标「审核后数据有变」；原因代码、成本来源明细结构、是否自动通过
# 变了只升版本。套用录入用三项值而不是录入 id（后台撤销再录同样的值不该标）。
REVIEW_HASH_FIELDS = (
    "quantity",
    "transaction_types",
    "bill_month",
    "line_kind",
    "fulfillment_type",
    "msku",
    "sales_usd",
    "refund_usd",
    "promotion_usd",
    "commission_usd",
    "return_fee_usd",
    "tax_withheld_usd",
    "wfs_fulfillment_fee_usd",
    "mcf_fee_usd",
    "settlement_amount_usd",
    "purchase_cny",
    "head_cny",
    "last_leg_cny",
    "cost_total_cny",
    "cost_total_usd",
    "fx_rate",
)


def review_hash_of(values: dict[str, Any], cost_sources: Iterable[dict[str, Any]]) -> str:
    """复审指纹：values 取 REVIEW_HASH_FIELDS（计算结果或订单行表上的同名列都行，补齐历史行时用
    订单行表），cost_sources 里套用了录入的段只取三项值。"""

    def norm(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, Decimal):
            # 库里 7.20000000 和算出来的 7.2 是同一个数：去掉尾零、不用科学计数
            return format(value.normalize(), "f") if value else "0"
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, (list, tuple)):
            return [norm(v) for v in value]
        return value if isinstance(value, (str, int, bool)) else str(value)

    payload = {name: norm(values.get(name)) for name in REVIEW_HASH_FIELDS}

    def num(value: Any) -> Any:
        # cost_sources 里的金额是字符串（"4.0000"）：按数值比，不按写法
        if isinstance(value, str) and value:
            try:
                return norm(Decimal(value))
            except ArithmeticError:
                return value
        return norm(value)

    payload["entries"] = sorted(
        [
            [num(s.get("purchase_cny")), num(s.get("head_cny")), num(s.get("last_leg_cny"))]
            for s in cost_sources
            if isinstance(s, dict) and s.get("entry_id")
        ],
        key=lambda x: json.dumps(x),
    )
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def review_hash(line: ComputedLine) -> str:
    return review_hash_of(
        {name: getattr(line, name) for name in REVIEW_HASH_FIELDS}, line.cost_sources
    )


LookupFactory = Callable[[], Lookups]
