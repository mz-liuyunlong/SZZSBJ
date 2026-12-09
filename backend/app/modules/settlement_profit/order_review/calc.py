"""订单审核计算的数据库层：一店一期读账单明细，查各来源表，写 FACT / MART（PRP §8.1）。

- 同一输入重算内容 hash 不变就不写新版本；变了同一事务里把旧版本 is_current=false 再插新版本
  （#365 复审意见）。
- 已结账的月不重算（本 PR 只跳过并计数；结账后差异由结算利润 PR 写）。
- 审核页行（mart_settlement_order_review）按 line_key upsert：已初审 / 终审的行不自动改状态。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.modules.data_pages.models import ListingManagementCurrentMart
from app.modules.fx_rates.reader import load_usd_cny_rates, month_key
from app.modules.settlement_profit.models import (
    FinShippingDetailItem,
    FinShippingList,
    FinWmsOutboundOrder,
    OwnerTagRule,
    SettlementCostEntry,
    SettlementMonthClose,
    SettlementOrderLine,
    SettlementOrderReview,
    SettlementSetting,
)
from app.modules.settlement_profit.order_review.calc_inputs import CALC_VERSION
from app.modules.settlement_profit.order_review.recalc_scope import norm_msku
from app.modules.settlement_profit.order_review.rules import (
    BillRow,
    ComputedLine,
    CostEntry,
    FlowSegment,
    Lookups,
    OrderGroup,
    OriginalLine,
    OutboundItem,
    OutboundOrder,
    ReviewSettings,
    ShipmentDetail,
    ShipmentHeader,
    _amounts,
    bill_month_of,
    compute_line,
    group_order_rows,
    qty,
)
from app.modules.sku_detail.models import LingxingSkuProductInfoCurrent
from app.modules.walmart_bills.models import WalmartBillLine, WalmartBillPeriod
from app.modules.warehouse_wfs.inventory_flow_models import WfsCostValuationFlowOds

DEFAULT_CUTOFF_DAY = 5
# 审核行上的差异提示（不是订单行的待审原因）：已初审 / 终审后计算值变了
CHANGED_AFTER_REVIEW = "changed_after_review"
# 订单行这次重算不在账单里了（刘云龙终审）：审核过的行不删，打这个标记保留审核结果；
# 列表和期计数不显示，不能再审；行回到账单时沿用同一条审核行，标记随原因重算自动清掉。
LINE_NOT_IN_BILL = "line_not_in_bill"
REVIEWED_STATUSES = frozenset({"first_passed", "final_passed", "rejected"})


class OrderReviewCalcError(RuntimeError):
    """Safe error code only."""


@dataclass(slots=True)
class RecalcResult:
    store_id: str
    period_key: str
    status: str  # calculated / skipped_closed / no_period
    lines_total: int = 0
    lines_new_version: int = 0
    lines_unchanged: int = 0
    lines_retired: int = 0
    lines_kept_for_audit: int = 0  # 不在账单里但审核过、保留下来的审核行
    auto_passed: int = 0
    pending: int = 0
    calc_version: int = 0
    notes: list[str] = field(default_factory=list)
    # 本期计算输入摘要（重算修复 P0-03）；队列据此判断下次输入没变就跳过
    fingerprint: str | None = None


def utc_now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- 设置


def load_settings(session: Session, *, bill_month: date) -> ReviewSettings:
    """按生效月取最近一条；没有就是「清单未配置」/ 默认分界日。"""

    def latest(key: str) -> dict[str, Any] | None:
        row = session.scalars(
            select(SettlementSetting)
            .where(
                SettlementSetting.setting_key == key,
                SettlementSetting.effective_month <= bill_month,
            )
            .order_by(SettlementSetting.effective_month.desc())
            .limit(1)
        ).one_or_none()
        return None if row is None else row.value

    carriers = latest("wfs_carrier_provider_ids")
    provider_ids: frozenset[str] | None = None
    if carriers is not None:
        raw = carriers.get("provider_ids")
        if isinstance(raw, list):
            provider_ids = frozenset(str(v).strip() for v in raw if str(v).strip())
    cutoff = latest("bill_month_cutoff_day")
    cutoff_day = DEFAULT_CUTOFF_DAY
    if cutoff is not None and isinstance(cutoff.get("day"), int) and 1 <= cutoff["day"] <= 28:
        cutoff_day = int(cutoff["day"])
    return ReviewSettings(wfs_carrier_provider_ids=provider_ids, bill_month_cutoff_day=cutoff_day)


def month_is_closed(session: Session, *, store_id: str, bill_month: date) -> bool:
    last = session.scalars(
        select(SettlementMonthClose.action)
        .where(
            SettlementMonthClose.store_id == store_id,
            SettlementMonthClose.bill_month == bill_month,
        )
        .order_by(SettlementMonthClose.seq.desc())
        .limit(1)
    ).one_or_none()
    return last == "close"


# --------------------------------------------------------------------------- 查表


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError):
        return None


def _outbound_item(item: dict[str, Any]) -> OutboundItem:
    """出库单 items 一行（#370 保留的键）。

    seller_sku 即 MSKU；运费币种取 logistics_freight_currency_code。
    """
    msku = item.get("seller_sku")
    currency = item.get("logistics_freight_currency_code")
    return OutboundItem(
        msku=str(msku).strip() if msku not in (None, "") else None,
        count=_decimal(item.get("count")),
        apportion_freight=_decimal(item.get("apportion_freight")),
        currency_code=str(currency).strip() if currency not in (None, "") else None,
    )


@dataclass(frozen=True, slots=True)
class ListingRef:
    """计算要用的 Listing 字段值。只存值、不存数据库对象：每期提交后对象会过期，
    再读属性会逐个回库重查，缓存就白做了。"""

    source_account_ref: str
    item_id: str
    msku: str | None
    local_sku: str | None
    owner_ref: str | None
    tags_json: list[Any]


@dataclass(frozen=True, slots=True)
class StoreListingIndex:
    """一个店铺的 Listing（按归一后的 MSKU）和这些 Listing 本地 SKU 的产品负责人。

    开算前一次装好，不再逐个商品查（#377 终审）。
    """

    by_msku: dict[str, ListingRef]
    owners: dict[str, str]


def load_store_listings(
    session: Session, *, source_account_ref: str, store_id: str
) -> StoreListingIndex:
    """两条查询：店铺全部 Listing；这些 Listing 本地 SKU 的产品负责人（IN 一次）。

    匹配规则和逐条查询时一样：同账号同店铺，lower(btrim(msku)) 相等，多条按 item_id 取第一条；
    负责人 = max(nullif(btrim(owner_name), ''))，按账号 + 本地 SKU。
    """
    listing = ListingManagementCurrentMart
    rows = session.execute(
        select(
            listing.source_account_ref,
            listing.item_id,
            listing.msku,
            listing.local_sku,
            listing.owner_ref,
            listing.tags_json,
        )
        .where(listing.source_account_ref == source_account_ref, listing.store_id == store_id)
        .order_by(listing.item_id)
    ).all()
    by_msku: dict[str, ListingRef] = {}
    for account, item_id, msku, local_sku, owner_ref, tags in rows:
        key = norm_msku(msku)
        if key is not None and key not in by_msku:
            by_msku[key] = ListingRef(
                source_account_ref=account,
                item_id=item_id,
                msku=msku,
                local_sku=local_sku,
                owner_ref=owner_ref,
                tags_json=list(tags or []),
            )
    local_skus = sorted({(row.local_sku or "").strip() for row in by_msku.values()} - {""})
    owners: dict[str, str] = {}
    if local_skus:
        product = LingxingSkuProductInfoCurrent
        for sku, name in session.execute(
            select(
                product.lingxing_sku_code,
                func.max(func.nullif(func.btrim(product.owner_name), "")),
            )
            .where(
                product.source_account_ref == source_account_ref,
                product.lingxing_sku_code.in_(local_skus),
            )
            .group_by(product.lingxing_sku_code)
        ).all():
            if sku and name:
                owners[sku] = name
    return StoreListingIndex(by_msku=by_msku, owners=owners)


SHIPMENT_SOURCE = "shipment:"  # 同 rules.SHIPMENT_PREFIX


def _jsonable(value: Any) -> Any:
    """输入摘要的序列化：dataclass → dict，金额 → 字符串，日期 → ISO，集合 → 排序后的列表。"""
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if isinstance(value, tuple):
        return list(value)
    return str(value)


def _without_row_hash(flow: FlowSegment) -> dict[str, Any]:
    """流水段进摘要时不带 row_hash：它跨天拉数会大面积变化，计算结果却不变（R2 / R10）。"""
    values = asdict(flow)
    values.pop("row_hash", None)
    return values


PRELOAD_CHUNK = 500


def _chunked(values: list[str]) -> Iterable[list[str]]:
    for start in range(0, len(values), PRELOAD_CHUNK):
        yield values[start : start + PRELOAD_CHUNK]


def _segment_of(row: WfsCostValuationFlowOds) -> FlowSegment:
    return FlowSegment(
        cost_source=row.cost_source,
        msku=row.msku,
        gtin=row.gtin,
        quantity=qty(abs(row.quantity)),
        business_number=row.business_number,
        business_type=row.business_type,
        purchase_total=row.purchase_total_amount,
        logistics_total=row.logistics_total_amount,
        other_total=row.other_total_amount,
        currency_code=row.currency_code,
        row_hash=row.row_hash,
    )


def _detail_of(row: FinShippingDetailItem) -> ShipmentDetail:
    return ShipmentDetail(
        shipping_list_code=row.shipping_list_code,
        msku=row.msku,
        purchase_price=row.purchase_price,
        head_stock_price=row.head_stock_price,
        per_firstlet_cost=row.per_firstlet_cost,
        per_tax=row.per_tax,
        wfs_stock_price=row.wfs_stock_price,
        currency_code=row.currency_code,
        logistics_way=row.logistics_way,
    )


def _outbound_of(row: FinWmsOutboundOrder) -> OutboundOrder:
    return OutboundOrder(
        outbound_order_no=row.outbound_order_no,
        logistics_fee=row.logistics_fee,
        currency_code=row.currency_code,
        items=tuple(_outbound_item(item) for item in row.items or [] if item),
        order_status=row.order_status,
    )


def _entry_of(row: SettlementCostEntry) -> CostEntry:
    return CostEntry(
        id=str(row.id),
        msku=row.msku,
        scope_ref=row.scope_ref,
        purchase_cny=row.purchase_cny,
        head_cny=row.head_cny,
        last_leg_cny=row.last_leg_cny,
        entry_kind=row.entry_kind,
        status=row.status,
    )


def _original_of(row: SettlementOrderLine) -> OriginalLine:
    return OriginalLine(
        quantity=row.quantity,
        purchase_cny=row.purchase_cny,
        head_cny=row.head_cny,
        last_leg_cny=row.last_leg_cny,
        auto_passed=row.auto_passed,
        msku=row.msku,
    )


class DbLookups(Lookups):
    def __init__(
        self,
        session: Session,
        *,
        source_account_ref: str,
        store_id: str,
        period_key: str,
        report_date: date,
        listings: StoreListingIndex | None = None,
    ) -> None:
        self.session = session
        self.account = source_account_ref
        self.store_id = store_id
        self.period_key = period_key
        self.report_date = report_date
        self._rates = load_usd_cny_rates(session)
        # 计算器按店铺预载后传进来；单独构造（测试）时第一次用到再装
        self._listings = listings
        self._tag_rules: dict[str, str] | None = None
        self._details: dict[tuple[str, str], ShipmentDetail | None] = {}
        self._headers: dict[str, ShipmentHeader | None] = {}
        self._outbound: dict[str, list[OutboundOrder]] = {}
        self._entries: dict[tuple[str, str], CostEntry | None] = {}
        self._originals: dict[tuple[str, str, str], OriginalLine | None] = {}
        # 批量预载（重算修复 P0-07）：preload() 之后这些键都已装好，缓存里没有就是「库里没有」，
        # 不再逐条回库。没预载（页面单独构造、测试）时照旧逐条查。
        self._flows_by_order: dict[str, list[WfsCostValuationFlowOds]] | None = None
        self._loaded_detail_codes: set[str] = set()
        self._loaded_header_codes: set[str] = set()
        self._loaded_outbound_orders: set[str] = set()
        self._entries_loaded = False

    # ------------------------------------------------------------ 输入摘要（P0-03）

    def fingerprint(
        self,
        *,
        rows: list[BillRow],
        groups: list[OrderGroup],
        settings: ReviewSettings,
        bill_month: date,
    ) -> str:
        """本期计算会读到的全部输入的摘要（含 CALC_VERSION）：账单行、每组订单经同样的查询方法
        取到的流水段 / 发货单明细和抬头 / 出库单 / Listing 与负责人 / 退款原行、本店成本录入、
        设置、汇率。输入没变摘要就不变，队列据此跳过（重算修复 P0-03）。只读，查询走预载缓存。"""
        per_group: list[dict[str, Any]] = []
        for group in groups:
            order_nos = list(
                dict.fromkeys(n for n in (group.order_no, group.purchase_order_no) if n)
            )
            flows = self.flow_segments(order_nos, group.gtin)
            shipments = []
            for flow in flows:
                source = (flow.cost_source or "").strip()
                if not source.startswith(SHIPMENT_SOURCE):
                    continue
                code = source[len(SHIPMENT_SOURCE) :]
                msku = (flow.msku or "").strip() or None
                shipments.append(
                    [
                        self.shipment_detail(code, msku) if msku else None,
                        self.shipment_header(code),
                    ]
                )
            items = sorted({row.partner_item_id or "" for row in group.rows})
            listing = [
                [
                    item,
                    self.owner_for_item(item),
                    self.msku_for_item(item),
                    self.listing_item_id(item),
                    self.local_sku_for_item(item),
                ]
                for item in items
            ]
            kind = _amounts(group)[3]
            original = (
                self.original_line(group.order_no, group.line_no, group.gtin)
                if kind == "refund"
                else None
            )
            per_group.append(
                {
                    "flows": [_without_row_hash(flow) for flow in flows],
                    "shipments": shipments,
                    "outbound": [self.outbound_orders(number) for number in order_nos],
                    "listing": listing,
                    "original": original,
                }
            )
        entries = sorted((key, entry) for key, entry in self._entries.items() if entry is not None)
        payload = {
            "calc_version": CALC_VERSION,
            "bill_month": bill_month,
            "settings": settings,
            "fx": sorted(self._rates.items()),
            "bill": rows,
            "groups": per_group,
            "entries": entries,
        }
        encoded = json.dumps(payload, default=_jsonable, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------ 批量预载（P0-07）

    def preload(self, order_nos: Iterable[str]) -> None:
        """一期开始时按本期全部订单号（客户订单号 + PO 号）一次取齐流水、发货单明细 / 抬头、
        出库单和本店成本录入，分块 500；之后各查询方法只读内存，结果和逐条查完全一样。"""
        numbers = sorted({n for n in order_nos if n})
        flow = WfsCostValuationFlowOds
        by_order: dict[str, list[WfsCostValuationFlowOds]] = {}
        for part in _chunked(numbers):
            rows = self.session.scalars(
                select(flow)
                .where(
                    flow.source_account_ref == self.account,
                    flow.is_current.is_(True),
                    flow.order_number.in_(part),
                    flow.quantity < 0,
                    or_(flow.store_id == self.store_id, flow.store_id.is_(None)),
                )
                .order_by(flow.source_item_ordinal, flow.id)
            ).all()
            for row in rows:
                by_order.setdefault(row.order_number or "", []).append(row)
        self._flows_by_order = by_order
        # 发货单号从「计算会拿到的流水段」取（经 flow_segments，同一条路径），不另读原始行
        codes = sorted(
            {
                source[len(SHIPMENT_SOURCE) :]
                for segment in self.flow_segments(numbers, None)
                if (source := (segment.cost_source or "").strip()).startswith(SHIPMENT_SOURCE)
            }
        )
        for part in _chunked(codes):
            details = self.session.scalars(
                select(FinShippingDetailItem).where(
                    FinShippingDetailItem.source_account_ref == self.account,
                    FinShippingDetailItem.shipping_list_code.in_(part),
                )
            ).all()
            for row in details:
                self._details[(row.shipping_list_code, row.msku)] = _detail_of(row)
            headers = self.session.scalars(
                select(FinShippingList)
                .where(
                    FinShippingList.source_account_ref == self.account,
                    FinShippingList.shipping_list_code.in_(part),
                )
                .order_by(FinShippingList.shipping_list_code, FinShippingList.store_id)
            ).all()
            grouped: dict[str, list[FinShippingList]] = {}
            for row in headers:
                grouped.setdefault(row.shipping_list_code, []).append(row)
            for code, rows_of_code in grouped.items():
                self._headers[code] = self._header_of(rows_of_code)
            self._loaded_detail_codes.update(part)
            self._loaded_header_codes.update(part)
        for part in _chunked(numbers):
            outbound = self.session.scalars(
                select(FinWmsOutboundOrder)
                .where(
                    FinWmsOutboundOrder.source_account_ref == self.account,
                    FinWmsOutboundOrder.store_id == self.store_id,
                    FinWmsOutboundOrder.platform_order_no.in_(part),
                )
                .order_by(
                    FinWmsOutboundOrder.outbound_at.asc().nulls_last(),
                    FinWmsOutboundOrder.outbound_order_no,
                )
            ).all()
            found: dict[str, list[OutboundOrder]] = {}
            for row in outbound:
                found.setdefault(row.platform_order_no or "", []).append(_outbound_of(row))
            for number in part:
                self._outbound[number] = found.get(number, [])
            self._loaded_outbound_orders.update(part)
        entries = self.session.scalars(
            select(SettlementCostEntry).where(
                SettlementCostEntry.store_id == self.store_id,
                SettlementCostEntry.status != "revoked",
            )
        ).all()
        for row in entries:
            self._entries[(row.msku, row.scope_ref)] = _entry_of(row)
        self._entries_loaded = True

    def preload_originals(self, groups: Iterable[OrderGroup]) -> None:
        """退款行要冲回的原行（sale / mcf）按订单号分块一次取齐（P0-07 补）：每个键取账单日最晚
        的一行，和 original_line 逐条查同一条规则、同一个次序；查不到记 None，不再回库。"""
        wanted = {
            (g.order_no, g.line_no, g.gtin or "")
            for g in groups
            if g.order_no and g.line_no and _amounts(g)[3] == "refund"
        }
        wanted -= self._originals.keys()
        if not wanted:
            return
        line, period = SettlementOrderLine, WalmartBillPeriod
        found: dict[tuple[str, str, str], OriginalLine] = {}
        for part in _chunked(sorted({order for order, _, _ in wanted})):
            rows = self.session.scalars(
                select(line)
                .join(
                    period,
                    (period.store_id == line.store_id)
                    & (period.report_key == line.period_key)
                    & (period.source_account_ref == line.source_account_ref),
                )
                .where(
                    line.source_account_ref == self.account,
                    line.store_id == self.store_id,
                    line.is_current.is_(True),
                    line.line_kind.in_(("sale", "mcf")),
                    line.platform_order_no.in_(part),
                    line.period_key != self.period_key,
                    period.report_date <= self.report_date,
                )
                .order_by(period.report_date.desc(), line.id)
            ).all()
            for row in rows:
                # 键里没有 GTIN = 不按 GTIN 过滤；有 GTIN 只认同 GTIN 的行。按次序第一行胜出
                for key in (
                    (row.platform_order_no, row.order_line_no, ""),
                    (row.platform_order_no, row.order_line_no, row.gtin or ""),
                ):
                    if key in wanted and key not in found and (key[2] == "" or row.gtin):
                        found[key] = _original_of(row)
        for key in wanted:
            self._originals[key] = found.get(key)

    def flow_segments(self, order_nos: Iterable[str], gtin: str | None) -> list[FlowSegment]:
        numbers = [n for n in order_nos if n]
        if not numbers:
            return []
        if self._flows_by_order is not None:
            # 预载过：同样的过滤（订单号、GTIN 为空或相同），同样按 source_item_ordinal 排
            wanted = set(numbers)
            rows = sorted(
                (
                    row
                    for number in wanted
                    for row in self._flows_by_order.get(number, [])
                    if not gtin or row.gtin is None or row.gtin == gtin
                ),
                key=lambda row: (row.source_item_ordinal, str(row.id)),
            )
            return [_segment_of(row) for row in rows]
        # 只取出库方向（quantity < 0）：流水表全类型入库，客户退货入库行也带订单号，
        # 不能当成第二段发货（#373 复审 P2-1）。订单发货的 businessType 编码待首次探测后再收紧。
        statement = select(WfsCostValuationFlowOds).where(
            WfsCostValuationFlowOds.source_account_ref == self.account,
            WfsCostValuationFlowOds.is_current.is_(True),
            WfsCostValuationFlowOds.order_number.in_(numbers),
            WfsCostValuationFlowOds.quantity < 0,
            or_(
                WfsCostValuationFlowOds.store_id == self.store_id,
                WfsCostValuationFlowOds.store_id.is_(None),
            ),
        )
        if gtin:
            statement = statement.where(
                or_(
                    WfsCostValuationFlowOds.gtin == gtin,
                    WfsCostValuationFlowOds.gtin.is_(None),
                )
            )
        rows = self.session.scalars(
            statement.order_by(
                WfsCostValuationFlowOds.source_item_ordinal, WfsCostValuationFlowOds.id
            )
        ).all()
        return [_segment_of(row) for row in rows]

    def shipment_detail(self, code: str, msku: str) -> ShipmentDetail | None:
        key = (code, msku)
        if key not in self._details and code in self._loaded_detail_codes:
            self._details[key] = None
        if key not in self._details:
            row = self.session.scalars(
                select(FinShippingDetailItem).where(
                    FinShippingDetailItem.source_account_ref == self.account,
                    FinShippingDetailItem.shipping_list_code == code,
                    FinShippingDetailItem.msku == msku,
                )
            ).one_or_none()
            self._details[key] = None if row is None else _detail_of(row)
        return self._details[key]

    def shipment_header(self, code: str) -> ShipmentHeader | None:
        if code not in self._headers and code in self._loaded_header_codes:
            self._headers[code] = None
        if code not in self._headers:
            rows = self.session.scalars(
                select(FinShippingList)
                .where(
                    FinShippingList.source_account_ref == self.account,
                    FinShippingList.shipping_list_code == code,
                )
                .order_by(FinShippingList.store_id)
            ).all()
            self._headers[code] = self._header_of(list(rows))
        return self._headers[code]

    def _header_of(self, rows: list[FinShippingList]) -> ShipmentHeader | None:
        # 多店发货单在每家店各有一行；优先本店那一行
        row = next((r for r in rows if r.store_id == self.store_id), rows[0] if rows else None)
        if row is None:
            return None
        return ShipmentHeader(
            shipping_list_code=row.shipping_list_code,
            logistics_provider_id=row.logistics_provider_id,
            logistics_provider_name=row.logistics_provider_name,
        )

    def outbound_orders(self, platform_order_no: str) -> list[OutboundOrder]:
        # 一单拆多个包裹会有多张出库单：全部取回，按 MSKU 累加分摊运费（#373 P1，不再 limit 1）
        if platform_order_no not in self._outbound:
            rows = self.session.scalars(
                select(FinWmsOutboundOrder)
                .where(
                    FinWmsOutboundOrder.source_account_ref == self.account,
                    FinWmsOutboundOrder.store_id == self.store_id,
                    FinWmsOutboundOrder.platform_order_no == platform_order_no,
                )
                .order_by(
                    FinWmsOutboundOrder.outbound_at.asc().nulls_last(),
                    FinWmsOutboundOrder.outbound_order_no,
                )
            ).all()
            self._outbound[platform_order_no] = [_outbound_of(row) for row in rows]
        return self._outbound[platform_order_no]

    def cost_entry(self, msku: str, scope_ref: str) -> CostEntry | None:
        key = (msku, scope_ref)
        if key not in self._entries and self._entries_loaded:
            self._entries[key] = None
        if key not in self._entries:
            row = self.session.scalars(
                select(SettlementCostEntry).where(
                    SettlementCostEntry.store_id == self.store_id,
                    SettlementCostEntry.msku == msku,
                    SettlementCostEntry.scope_ref == scope_ref,
                    SettlementCostEntry.status != "revoked",
                )
            ).one_or_none()
            self._entries[key] = None if row is None else _entry_of(row)
        return self._entries[key]

    def _index(self) -> StoreListingIndex:
        if self._listings is None:
            self._listings = load_store_listings(
                self.session, source_account_ref=self.account, store_id=self.store_id
            )
        return self._listings

    def _listing_for(self, store_sku: str | None) -> ListingRef | None:
        """账单店铺 SKU → 同店铺 Listing（按 MSKU，忽略大小写和首尾空格）。"""
        key = norm_msku(store_sku)
        if key is None:
            return None
        return self._index().by_msku.get(key)

    def _product_owner(self, account: str, local_sku: str) -> str | None:
        """领星产品资料的产品负责人（和 Listing 管理页同一来源：账号 + 本地 SKU）。"""
        if account != self.account:
            return None
        return self._index().owners.get(local_sku)

    def _rules(self) -> dict[str, str]:
        if self._tag_rules is None:
            rows = self.session.execute(
                select(OwnerTagRule.tag_name, OwnerTagRule.owner_id).where(
                    OwnerTagRule.is_active.is_(True)
                )
            ).all()
            self._tag_rules = {name.strip(): owner for name, owner in rows if name}
        return self._tag_rules

    def owner_for_item(self, item_id: str | None) -> str | None:
        """负责人：领星产品资料（本地 SKU）→ Listing 业务填写的负责人 → 标签规则。"""
        listing = self._listing_for(item_id)
        if listing is None:
            return None
        local_sku = (listing.local_sku or "").strip()
        if local_sku:
            owner = self._product_owner(listing.source_account_ref, local_sku)
            if owner:
                return owner
        owner = (listing.owner_ref or "").strip()
        if owner:
            return owner
        rules = self._rules()
        for tag in listing.tags_json or []:
            name = ""
            if isinstance(tag, str):
                name = tag.strip()
            elif isinstance(tag, dict):
                raw = tag.get("name") or tag.get("label") or tag.get("title")
                name = str(raw).strip() if raw is not None else ""
            if name and name in rules:
                return rules[name]
        return None

    def msku_for_item(self, item_id: str | None) -> str | None:
        """MSKU：Listing 上的写法；Listing 没有这个商品时，账单的店铺 SKU 本身就是 MSKU。"""
        listing = self._listing_for(item_id)
        value = (listing.msku or "").strip() if listing else ""
        return value or ((item_id or "").strip() or None)

    def listing_item_id(self, item_id: str | None) -> str | None:
        listing = self._listing_for(item_id)
        return listing.item_id if listing else None

    def local_sku_for_item(self, item_id: str | None) -> str | None:
        listing = self._listing_for(item_id)
        value = (listing.local_sku or "").strip() if listing else ""
        return value or None

    def fx_rate(self, month: date) -> Decimal | None:
        return self._rates.get(month_key(month))

    def original_line(
        self, platform_order_no: str, order_line_no: str, gtin: str | None
    ) -> OriginalLine | None:
        key = (platform_order_no, order_line_no, gtin or "")
        if key not in self._originals:
            statement = (
                select(SettlementOrderLine)
                .join(
                    WalmartBillPeriod,
                    (WalmartBillPeriod.store_id == SettlementOrderLine.store_id)
                    & (WalmartBillPeriod.report_key == SettlementOrderLine.period_key)
                    & (
                        WalmartBillPeriod.source_account_ref
                        == SettlementOrderLine.source_account_ref
                    ),
                )
                .where(
                    SettlementOrderLine.source_account_ref == self.account,
                    SettlementOrderLine.store_id == self.store_id,
                    SettlementOrderLine.is_current.is_(True),
                    SettlementOrderLine.line_kind.in_(("sale", "mcf")),
                    SettlementOrderLine.platform_order_no == platform_order_no,
                    SettlementOrderLine.order_line_no == order_line_no,
                    SettlementOrderLine.period_key != self.period_key,
                    WalmartBillPeriod.report_date <= self.report_date,
                )
                # 同一天两行时按 id 定次序，和批量预载一致
                .order_by(WalmartBillPeriod.report_date.desc(), SettlementOrderLine.id)
                .limit(1)
            )
            if gtin:
                statement = statement.where(SettlementOrderLine.gtin == gtin)
            row = self.session.scalars(statement).one_or_none()
            self._originals[key] = None if row is None else _original_of(row)
        return self._originals[key]


# --------------------------------------------------------------------------- 读账单


def load_bill_rows(
    session: Session, *, source_account_ref: str, store_id: str, period_key: str
) -> list[BillRow]:
    rows = session.scalars(
        select(WalmartBillLine)
        .where(
            WalmartBillLine.source_account_ref == source_account_ref,
            WalmartBillLine.store_id == store_id,
            WalmartBillLine.report_key == period_key,
            WalmartBillLine.delete_flag == 0,
            WalmartBillLine.missing_since.is_(None),
        )
        .order_by(WalmartBillLine.posted_at, WalmartBillLine.lx_line_id)
    ).all()
    return [
        BillRow(
            transaction_type=row.transaction_type,
            transaction_description=row.transaction_description,
            amount_type=row.amount_type,
            amount=row.amount,
            currency_code=row.currency_code,
            ship_qty=row.ship_qty,
            customer_order_no=row.customer_order_no,
            customer_order_line_no=row.customer_order_line_no,
            purchase_order_no=row.purchase_order_no,
            purchase_order_line_no=row.purchase_order_line_no,
            partner_gtin=row.partner_gtin,
            partner_item_id=row.partner_item_id,
            fulfillment_type=row.fulfillment_type,
            posted_date=row.posted_date,
            report_key=row.report_key,
            report_date=row.report_date,
        )
        for row in rows
    ]


# --------------------------------------------------------------------------- 计算 + 写表


class OrderReviewCalculator:
    def __init__(self, session: Session, *, source_account_ref: str) -> None:
        self.session = session
        self.account = source_account_ref
        # 同一个计算器（一次接口重算 / 一次队列任务）里每个店铺的 Listing 和负责人只装一次
        self._store_listings: dict[str, StoreListingIndex] = {}

    def _listings(self, store_id: str) -> StoreListingIndex:
        if store_id not in self._store_listings:
            self._store_listings[store_id] = load_store_listings(
                self.session, source_account_ref=self.account, store_id=store_id
            )
        return self._store_listings[store_id]

    def recalc_period(
        self,
        store_id: str,
        period_key: str,
        *,
        run_ids: Iterable[str] = (),
        heartbeat: Callable[[], None] | None = None,
        skip_if_fingerprint: str | None = None,
    ) -> RecalcResult:
        """heartbeat：队列任务传进来的续心跳（按耗时节流，token 已换会抛错让本期回滚）；
        每算完一组订单调一次，写结果前再调一次。页面手动重算不传。

        skip_if_fingerprint：队列记的上次输入摘要；这次摘要相同就不算、不写，返回 unchanged
        （重算修复 P0-03）。页面手动重算不传，总是算。"""
        beat = heartbeat or (lambda: None)
        # 锁住这一期：页面「重算」和账单同步后的任务可能同时跑同一期，串行化免得撞当前版本唯一索引
        period = self.session.scalars(
            select(WalmartBillPeriod)
            .where(
                WalmartBillPeriod.source_account_ref == self.account,
                WalmartBillPeriod.store_id == store_id,
                WalmartBillPeriod.report_key == period_key,
            )
            .with_for_update()
        ).one_or_none()
        if period is None:
            return RecalcResult(store_id=store_id, period_key=period_key, status="no_period")
        settings = load_settings(self.session, bill_month=period.report_date)
        bill_month = bill_month_of(period.report_date, settings.bill_month_cutoff_day)
        if month_is_closed(self.session, store_id=store_id, bill_month=bill_month):
            return RecalcResult(store_id=store_id, period_key=period_key, status="skipped_closed")

        rows = load_bill_rows(
            self.session, source_account_ref=self.account, store_id=store_id, period_key=period_key
        )
        lookups = DbLookups(
            self.session,
            source_account_ref=self.account,
            store_id=store_id,
            period_key=period_key,
            report_date=period.report_date,
            listings=self._listings(store_id),
        )
        groups = group_order_rows(rows)
        lookups.preload(n for g in groups for n in (g.order_no, g.purchase_order_no) if n)
        lookups.preload_originals(groups)
        fingerprint = lookups.fingerprint(
            rows=rows, groups=groups, settings=settings, bill_month=bill_month
        )
        if skip_if_fingerprint and fingerprint == skip_if_fingerprint:
            return RecalcResult(
                store_id=store_id,
                period_key=period_key,
                status="unchanged",
                fingerprint=fingerprint,
            )
        lines = []
        for group in groups:
            lines.append(compute_line(group, store_id=store_id, lookups=lookups, settings=settings))
            beat()
        beat()
        result = RecalcResult(
            store_id=store_id,
            period_key=period_key,
            status="calculated",
            lines_total=len(lines),
            fingerprint=fingerprint,
        )
        self._write_fact(store_id, period_key, lines, result, run_ids=list(run_ids))
        self._write_review(store_id, period_key, bill_month, lines, result)
        return result

    def _write_fact(
        self,
        store_id: str,
        period_key: str,
        lines: list[ComputedLine],
        result: RecalcResult,
        *,
        run_ids: list[str],
    ) -> None:
        current = {
            row.line_key: row
            for row in self.session.scalars(
                select(SettlementOrderLine).where(
                    SettlementOrderLine.source_account_ref == self.account,
                    SettlementOrderLine.store_id == store_id,
                    SettlementOrderLine.period_key == period_key,
                    SettlementOrderLine.is_current.is_(True),
                )
            ).all()
        }
        max_version = (
            self.session.scalar(
                select(func.max(SettlementOrderLine.calc_version)).where(
                    SettlementOrderLine.source_account_ref == self.account,
                    SettlementOrderLine.store_id == store_id,
                    SettlementOrderLine.period_key == period_key,
                )
            )
            or 0
        )
        next_version = max_version + 1
        wrote_new = False
        seen: set[str] = set()
        new_rows: list[SettlementOrderLine] = []
        for line in lines:
            seen.add(line.line_key)
            existing = current.get(line.line_key)
            if existing is not None and existing.content_hash == line.content_hash:
                # 采购订单号不进摘要：老行没有、这次算出来了就补上，不算新版本
                if existing.purchase_order_no is None and line.purchase_order_no:
                    existing.purchase_order_no = line.purchase_order_no
                result.lines_unchanged += 1
                continue
            if existing is not None:
                existing.is_current = False
            new_rows.append(_fact_row(self.account, store_id, line, next_version, run_ids))
            result.lines_new_version += 1
            wrote_new = True
        # 重算修复 P0-07：旧版本一次全部置非当前、一次 flush，再一次加入新版本（以前每行 flush
        # 一次）；先 flush 旧版本是因为「当前版本」有部分唯一索引
        if new_rows:
            self.session.flush()
            self.session.add_all(new_rows)
        for line_key, existing in current.items():
            if line_key not in seen:
                existing.is_current = False
                result.lines_retired += 1
        result.calc_version = next_version if wrote_new else max_version
        self.session.flush()

    def _write_review(
        self,
        store_id: str,
        period_key: str,
        bill_month: date,
        lines: list[ComputedLine],
        result: RecalcResult,
    ) -> None:
        existing = {
            row.line_key: row
            for row in self.session.scalars(
                select(SettlementOrderReview).where(
                    SettlementOrderReview.store_id == store_id,
                    SettlementOrderReview.period_key == period_key,
                    SettlementOrderReview.row_kind == "order",
                )
            ).all()
        }
        seen: set[str] = set()
        for line in lines:
            seen.add(line.line_key)
            row = existing.get(line.line_key)
            computed_status = "auto" if line.auto_passed else "pending"
            flagged = row is not None and CHANGED_AFTER_REVIEW in (row.reasons or [])
            if row is None:
                row = SettlementOrderReview(
                    id=uuid4(),
                    store_id=store_id,
                    period_key=period_key,
                    bill_month=bill_month,
                    line_key=line.line_key,
                    row_kind="order",
                    review_status=computed_status,
                    calc_version=result.calc_version,
                    content_hash=line.content_hash,
                )
                self.session.add(row)
            else:
                changed = row.content_hash != line.content_hash
                if row.review_status in {"pending", "auto"}:
                    row.review_status = computed_status
                elif changed and row.review_status == "rejected":
                    row.review_status = computed_status
                # first_passed / final_passed 保持；计算值变了版本号 +1，并加差异提示
                # changed_after_review（§8.4：已确认 / 修正的行不自动改，写差异提示；
                # 撤销或重审后清掉）
                if changed:
                    row.version += 1
                    if row.review_status in {"first_passed", "final_passed"}:
                        flagged = True
                row.calc_version = result.calc_version
                row.content_hash = line.content_hash
                row.bill_month = bill_month
            row.platform_order_no = line.platform_order_no
            row.item_id = line.item_id
            row.sku = line.sku
            row.msku = line.msku
            row.owner_id = line.owner_id
            row.transaction_types = list(line.transaction_types)
            row.reasons = list(line.reasons) + ([CHANGED_AFTER_REVIEW] if flagged else [])
            row.settlement_amount_usd = line.settlement_amount_usd
            row.cost_total_cny = line.cost_total_cny
            row.updated_at = utc_now()
            if row.review_status == "auto":
                result.auto_passed += 1
            elif row.review_status == "pending":
                result.pending += 1
        for line_key, row in existing.items():
            if line_key in seen:
                continue
            reviewed = (
                row.review_status in REVIEWED_STATUSES
                or row.first_reviewed_by is not None
                or row.final_reviewed_by is not None
            )
            if not reviewed:
                # 没人审过（待审 / 自动通过）：没有审核结果要保留，直接删
                self.session.delete(row)
                continue
            if LINE_NOT_IN_BILL not in (row.reasons or []):
                row.reasons = [*(row.reasons or []), LINE_NOT_IN_BILL]
                row.version += 1
                row.updated_at = utc_now()
            result.lines_kept_for_audit += 1
        self.session.flush()


def _fact_row(
    account: str, store_id: str, line: ComputedLine, version: int, run_ids: list[str]
) -> SettlementOrderLine:
    return SettlementOrderLine(
        id=uuid4(),
        source_account_ref=account,
        store_id=store_id,
        period_key=line.period_key,
        bill_month=line.bill_month,
        line_key=line.line_key,
        is_current=True,
        line_kind=line.line_kind,
        fulfillment_type=line.fulfillment_type,
        platform_order_no=line.platform_order_no,
        order_line_no=line.order_line_no,
        purchase_order_no=line.purchase_order_no,
        gtin=line.gtin,
        item_id=line.item_id,
        sku=line.sku,
        msku=line.msku,
        owner_id=line.owner_id,
        posted_date=line.posted_date,
        quantity=line.quantity,
        transaction_types=list(line.transaction_types),
        sales_usd=line.sales_usd,
        refund_usd=line.refund_usd,
        promotion_usd=line.promotion_usd,
        commission_usd=line.commission_usd,
        return_fee_usd=line.return_fee_usd,
        tax_withheld_usd=line.tax_withheld_usd,
        wfs_fulfillment_fee_usd=line.wfs_fulfillment_fee_usd,
        mcf_fee_usd=line.mcf_fee_usd,
        settlement_amount_usd=line.settlement_amount_usd,
        purchase_cny=line.purchase_cny,
        head_cny=line.head_cny,
        last_leg_cny=line.last_leg_cny,
        cost_total_cny=line.cost_total_cny,
        cost_total_usd=line.cost_total_usd,
        fx_rate=line.fx_rate,
        fx_month=line.fx_month,
        fx_status=line.fx_status,
        cost_sources=list(line.cost_sources),
        cost_entry_ids=list(line.cost_entry_ids),
        reasons=list(line.reasons),
        auto_passed=line.auto_passed,
        source_run_ids=run_ids,
        calc_version=version,
        content_hash=line.content_hash,
    )


def periods_for_recalc(
    session: Session,
    *,
    source_account_ref: str,
    store_ids: Iterable[str] | None = None,
    report_date_from: date | None = None,
) -> list[tuple[str, str]]:
    """要重算的 (store_id, period_key)：有明细的期，默认 2026-10-01 起（§0.1）。"""
    statement = select(WalmartBillPeriod.store_id, WalmartBillPeriod.report_key).where(
        WalmartBillPeriod.source_account_ref == source_account_ref,
        WalmartBillPeriod.report_date >= (report_date_from or date(2026, 10, 1)),
        WalmartBillPeriod.line_count > 0,
    )
    stores = [s for s in (store_ids or []) if s]
    if stores:
        statement = statement.where(WalmartBillPeriod.store_id.in_(stores))
    rows = session.execute(
        statement.order_by(WalmartBillPeriod.store_id, WalmartBillPeriod.report_date)
    ).all()
    return [(store, key) for store, key in rows]
