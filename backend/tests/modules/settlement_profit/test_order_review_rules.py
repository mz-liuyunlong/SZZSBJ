"""订单审核纯规则（PRP §8.1～§8.4）：全部合成数据，不碰数据库。"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.modules.settlement_profit.order_review.rules import (
    BillRow,
    CostEntry,
    FlowSegment,
    Lookups,
    OriginalLine,
    OutboundItem,
    OutboundOrder,
    ReviewSettings,
    ShipmentDetail,
    ShipmentHeader,
    bill_month_of,
    compute_line,
    content_hash,
    fulfillment_of,
    group_order_rows,
    prepare_seller_quantities,
    review_hash,
    review_hash_of,
)
from app.modules.settlement_profit.transaction_types import categorize, describe

FIXTURE = Path(__file__).parent / "fixtures" / "bill_transaction_types.csv"
STORE = "990000000000000001"
ORDER = "900000000000000001"
GTIN = "00000000000001"
MSKU = "SYN-001"
CODE = "SP2026T0001"
WFS = "Walmart-fulfilled(WFS)"
SELLER = "Seller Fulfilled"
REPORT = date(2026, 11, 3)


def row(
    ttype: str,
    desc: str,
    atype: str,
    amount: str,
    *,
    qty: int | None = 1,
    fulfillment: str = WFS,
    order: str = ORDER,
    line: str = "1",
    gtin: str | None = GTIN,
    item: str | None = "SYN-ITEM-1",
) -> BillRow:
    return BillRow(
        transaction_type=ttype,
        transaction_description=desc,
        amount_type=atype,
        amount=Decimal(amount),
        currency_code="USD",
        ship_qty=qty,
        customer_order_no=order,
        customer_order_line_no=line,
        purchase_order_no=order,
        purchase_order_line_no=line,
        partner_gtin=gtin,
        partner_item_id=item,
        fulfillment_type=fulfillment,
        posted_date=date(2026, 10, 20),
        report_key="2026-11-03",
        report_date=REPORT,
    )


def sale_rows(fulfillment: str = WFS, qty: int = 1) -> list[BillRow]:
    return [
        row("Sale", "Purchase", "Product Price", "20.00", qty=qty, fulfillment=fulfillment),
        row("Sale", "Purchase", "Commission on Product", "-3.00", qty=qty, fulfillment=fulfillment),
        row("Sale", "Purchase", "Product tax", "1.50", qty=qty, fulfillment=fulfillment),
        row("Sale", "Purchase", "Product tax withheld", "-1.50", qty=qty, fulfillment=fulfillment),
        row("Sale", "Purchase", "Promo Code", "-2.00", qty=qty, fulfillment=fulfillment),
        row("Adjustment", "WFS Fulfillment fee", "Fee/Reimbursement", "-4.00", qty=None),
        # 店铺级和 WFS 退货处理费不进订单行
        row("Service Fee", "WFS StorageFee", "WFS Inventory Fee/Reimbursement", "-9", order=""),
        row("Adjustment", "WFS Return Processing Fee", "Fee/Reimbursement", "-1.00"),
    ]


def detail(**overrides: object) -> ShipmentDetail:
    values: dict[str, object] = {
        "shipping_list_code": CODE,
        "msku": MSKU,
        "purchase_price": Decimal("3.00"),
        "head_stock_price": Decimal("1.50"),
        "per_firstlet_cost": Decimal("2.00"),
        "per_tax": Decimal("0.00"),
        "wfs_stock_price": Decimal("6.50"),
        "currency_code": "CNY",
        "logistics_way": "合成-卡派",
    }
    values.update(overrides)
    return ShipmentDetail(**values)  # type: ignore[arg-type]


def flow(
    source: str | None = f"shipment:{CODE}",
    qty: int = 1,
    msku: str = MSKU,
    *,
    purchase: str | None = "-6.00",
    logistics: str | None = "-2.00",
    other: str | None = "0",
    row_hash: str = "a" * 64,
) -> FlowSegment:
    return FlowSegment(
        cost_source=source,
        msku=msku,
        gtin=GTIN,
        quantity=Decimal(qty),
        business_number="7600000001",
        purchase_total=None if purchase is None else Decimal(purchase),
        logistics_total=None if logistics is None else Decimal(logistics),
        other_total=None if other is None else Decimal(other),
        currency_code="CNY",
        row_hash=row_hash,
    )


class DictLookups(Lookups):
    def __init__(self) -> None:
        self.flows: list[FlowSegment] = []
        self.details: dict[tuple[str, str], ShipmentDetail] = {}
        self.headers: dict[str, ShipmentHeader] = {}
        self.outbound: dict[str, list[OutboundOrder]] = {}
        self.entries: dict[tuple[str, str], CostEntry] = {}
        self.owners: dict[str, str] = {"SYN-ITEM-1": "owner-a"}
        self.mskus: dict[str, str] = {"SYN-ITEM-1": MSKU}
        self.item_ids: dict[str, str] = {}
        self.local_skus: dict[str, str] = {}
        self.rates: dict[str, Decimal] = {"2026-11": Decimal("7.2")}
        self.originals: dict[tuple[str, str, str], OriginalLine] = {}
        self.entry_calls: list[tuple[str, str]] = []

    def flow_segments(self, order_nos: Iterable[str], gtin: str | None) -> list[FlowSegment]:
        del gtin
        return list(self.flows) if ORDER in set(order_nos) else []

    def shipment_detail(self, code: str, msku: str) -> ShipmentDetail | None:
        return self.details.get((code, msku))

    def shipment_header(self, code: str) -> ShipmentHeader | None:
        return self.headers.get(code)

    def outbound_orders(self, platform_order_no: str) -> list[OutboundOrder]:
        return list(self.outbound.get(platform_order_no, []))

    def cost_entry(self, msku: str, scope_ref: str) -> CostEntry | None:
        self.entry_calls.append((msku, scope_ref))
        return self.entries.get((msku, scope_ref))

    def owner_for_item(self, item_id: str | None) -> str | None:
        return self.owners.get(item_id or "")

    def msku_for_item(self, item_id: str | None) -> str | None:
        return self.mskus.get(item_id or "")

    def listing_item_id(self, item_id: str | None) -> str | None:
        return self.item_ids.get(item_id or "")

    def local_sku_for_item(self, item_id: str | None) -> str | None:
        return self.local_skus.get(item_id or "")

    def fx_rate(self, month: date) -> Decimal | None:
        return self.rates.get(f"{month.year:04d}-{month.month:02d}")

    def original_line(
        self, platform_order_no: str, order_line_no: str, gtin: str | None
    ) -> OriginalLine | None:
        return self.originals.get((platform_order_no, order_line_no, gtin or ""))


def settings(**overrides: object) -> ReviewSettings:
    return ReviewSettings(**overrides)  # type: ignore[arg-type]


def compute(rows: list[BillRow], lookups: DictLookups, cfg: ReviewSettings | None = None):
    groups = group_order_rows(rows)
    assert len(groups) == 1
    return compute_line(groups[0], store_id=STORE, lookups=lookups, settings=cfg or settings())


def outbound(
    number: str,
    *items: tuple[str, int | None, str | None],
    fee: str = "0",
    currency: str = "CNY",
    status: str | None = "已出库",
) -> OutboundOrder:
    """合成出库单：items = (MSKU, 件数, 分摊运费)；默认状态已出库。"""
    return OutboundOrder(
        number,
        Decimal(fee),
        currency,
        tuple(
            OutboundItem(
                msku,
                None if count is None else Decimal(count),
                None if freight is None else Decimal(freight),
                None,
            )
            for msku, count, freight in items
        ),
        status,
    )


def shipped(number: str) -> dict[str, object]:
    return {"no": number, "status": "已出库", "counted": True}


# --------------------------------------------------------------------------- 翻译表 / 归类


def test_every_known_transaction_type_has_a_chinese_name_and_a_category() -> None:
    with FIXTURE.open(encoding="utf-8") as fh:
        combos = list(csv.DictReader(fh))
    assert len(combos) >= 90
    for combo in combos:
        info = describe(
            combo["transaction_type"], combo["transaction_description"], combo["amount_type"]
        )
        assert info is not None, combo
        assert info.name_zh and "/" in info.name_zh
    assert describe("Sale", "Brand New Type", "Product Price") is None


def test_categories_follow_prp_0_3() -> None:
    assert categorize("Sale", "Purchase", "Product Price") == "sales"
    assert categorize("Refund", "Return Refund", "Product Price") == "refund"
    assert categorize("Sale", "Purchase", "Commission on Product") == "commission"
    assert categorize("Sale", "Purchase", "Product tax withheld") == "tax_withheld"
    assert categorize("Sale", "Purchase", "Total Walmart Funded Savings") == "promotion"
    assert (
        categorize("Adjustment", "WFS Fulfillment fee", "Fee/Reimbursement")
        == "wfs_fulfillment_fee"
    )
    assert categorize("Other", "WFS MultiChannelFulfillmentFee", "") == "mcf_fee"
    assert categorize("Adjustment", "WFS Return Processing Fee", "Fee/Reimbursement") == "excluded"
    # Rocky 2026-12-12：沃尔玛责任退货重新上架费带订单号，也按 WFS 服务费处理、不进订单行
    assert (
        categorize("Adjustment", "Walmart Fault Return Restocked", "Fee/Reimbursement")
        == "excluded"
    )
    assert categorize("Service Fee", "Walmart Return Shipping Charge", "Item Fees") == "return_fee"
    assert categorize("Service Fee", "WFS StorageFee", "WFS Inventory Fee/Reimbursement") == "store"
    assert categorize("Campaigns", "SEM Marketing", "SEM Marketing Fee") == "store"


# --------------------------------------------------------------------------- 分组 / 期


def test_bill_month_cutoff_and_fulfillment() -> None:
    assert bill_month_of(date(2026, 11, 3), 5) == date(2026, 10, 1)
    assert bill_month_of(date(2026, 11, 6), 5) == date(2026, 11, 1)
    assert bill_month_of(date(2026, 1, 2), 5) == date(2025, 12, 1)
    assert fulfillment_of(WFS) == "wfs"
    assert fulfillment_of(SELLER) == "seller"
    assert fulfillment_of(None) == "seller"


def test_group_drops_store_level_and_excluded_rows() -> None:
    groups = group_order_rows(sale_rows())
    assert len(groups) == 1
    assert len(groups[0].rows) == 6  # 仓储费（无订单号）和 WFS 退货处理费不进组


# --------------------------------------------------------------------------- 自动通过 / 待审


def entry(
    scope: str, purchase: str | None, head: str | None, last_leg: str | None = None, **kw: str
) -> CostEntry:
    return CostEntry(
        kw.get("id", "entry-1"),
        MSKU,
        scope,
        None if purchase is None else Decimal(purchase),
        None if head is None else Decimal(head),
        None if last_leg is None else Decimal(last_leg),
        kw.get("kind", "override"),
        kw.get("status", "pending_first"),
    )


def test_shipment_cost_comes_from_the_flow_and_auto_passes() -> None:
    """PR-B 第 1 项：成本一律取流水这一段（采购价 = 采购成本 ÷ 件数，头程 = (头程 + 其他) ÷ 件数），
    不再用发货单明细四项，也不再看 WFS 承运商清单。"""
    lookups = DictLookups()
    lookups.flows = [flow()]
    # 发货单明细 / 抬头（承运商）随便给什么都不影响结果
    lookups.details[(CODE, MSKU)] = detail(purchase_price=Decimal("99"))
    lookups.headers[CODE] = ShipmentHeader(CODE, "6899", "WFS")
    line = compute(sale_rows(), lookups)
    assert line.line_kind == "sale"
    assert line.fulfillment_type == "wfs"
    assert line.quantity == Decimal("1")
    assert (line.sales_usd, line.commission_usd, line.promotion_usd) == (
        Decimal("20.00"),
        Decimal("-3.00"),
        Decimal("-2.00"),
    )
    assert line.wfs_fulfillment_fee_usd == Decimal("-4.00")
    assert line.settlement_amount_usd == Decimal("11.00")
    assert (line.purchase_cny, line.head_cny, line.last_leg_cny) == (
        Decimal("6.0000"),
        Decimal("2.0000"),
        None,
    )
    assert line.cost_total_cny == Decimal("8.0000")
    assert line.cost_total_usd == Decimal("1.1111")
    assert line.fx_status == "final"
    assert line.reasons == []
    assert line.auto_passed is True
    assert line.msku == MSKU
    source = line.cost_sources[0]
    assert (source["kind"], source["scope_ref"], source["shipping_list_code"]) == (
        "shipment",
        f"shipping:{CODE}",
        CODE,
    )
    assert "prefill" not in source
    assert line.content_hash == content_hash(line)


@pytest.mark.parametrize(
    "amounts",
    [
        {"purchase": "0"},
        {"purchase": None},
        {"logistics": None, "other": None},
        {"logistics": "0", "other": "0"},
    ],
)
def test_shipment_with_zero_or_missing_flow_cost_is_cost_zero(amounts: dict[str, str]) -> None:
    """PR-B 第 2、5 项：任何来源采购价或头程为 0 / 缺失 → 待审「采购价 / 头程为 0（需补录）」。"""
    lookups = DictLookups()
    lookups.flows = [flow(**amounts)]  # type: ignore[arg-type]
    line = compute(sale_rows(), lookups)
    assert line.reasons == ["cost_zero"]
    assert line.auto_passed is False


def test_fixed_value_is_left_blank_for_manual_entry() -> None:
    """PR-B 第 8 项（Rocky 2026-12-09）：固定值一定是错的——流水里的成本不用、不预填，
    留空待人工录。"""
    lookups = DictLookups()
    lookups.flows = [flow(source="无源单配置-固定值", qty=2)]
    line = compute(sale_rows(qty=2), lookups)
    assert line.reasons == ["fixed_value_manual"]
    assert (line.purchase_cny, line.head_cny, line.cost_total_cny) == (None, None, None)
    assert line.auto_passed is False
    source = line.cost_sources[0]
    assert source["kind"] == "fixed_value" and "prefill" not in source
    assert source["scope_ref"] == "outbound:7600000001"


def test_last_received_brings_the_flow_cost_but_stays_pending() -> None:
    """PR-B 第 1、2 项（Rocky 2026-12-09 11:26 维持）：最近签收按流水带出成本，待审，审核即确认。"""
    lookups = DictLookups()
    lookups.flows = [flow(source="无源单配置-最近签收成本", qty=2)]
    line = compute(sale_rows(qty=2), lookups)
    assert line.reasons == ["last_received"]
    assert (line.purchase_cny, line.head_cny) == (Decimal("6.0000"), Decimal("2.0000"))
    assert line.cost_total_cny == Decimal("8.0000")
    assert line.auto_passed is False


@pytest.mark.parametrize("prefix", ["shipment:", "发货单:", "发货单："])
def test_shipment_source_is_recognised_in_old_and_new_lingxing_wording(prefix: str) -> None:
    """领星 12-12 起把成本来源从「shipment:单号」改成「发货单:单号」：两种都按发货单来源取成本、
    录入范围同一个 shipping:单号，不能被当成缺成本（生产 12-12 4.9 万行误判）。"""
    lookups = DictLookups()
    lookups.flows = [flow(source=f"{prefix}{CODE}")]
    line = compute(sale_rows(), lookups)
    assert "cost_missing" not in line.reasons
    assert (line.purchase_cny, line.head_cny) == (Decimal("6.0000"), Decimal("2.0000"))
    assert line.cost_sources[0]["kind"] == "shipment"
    assert line.cost_sources[0]["scope_ref"] == f"shipping:{CODE}"


@pytest.mark.parametrize("source", [None, "", "合成-未知来源"])
def test_unknown_source_is_cost_missing_and_blank(source: str | None) -> None:
    lookups = DictLookups()
    lookups.flows = [flow(source=source)]
    line = compute(sale_rows(), lookups)
    assert line.reasons == ["cost_missing"]
    assert line.cost_total_cny is None


class SplitLookups(DictLookups):
    def __init__(self, by_po: dict[str, list[FlowSegment]]) -> None:
        super().__init__()
        self.by_po = by_po

    def flow_segments(self, order_nos: Iterable[str], gtin: str | None) -> list[FlowSegment]:
        return [f for n in order_nos for f in self.by_po.get(n, [])]


def split_sale(*units: int) -> list[BillRow]:
    return [
        replace(r, purchase_order_no=f"PO-{i}")
        for i, n in enumerate(units)
        for r in sale_rows(qty=n)[:2]
    ]


def test_split_wfs_uses_each_sale_po_once_and_never_adds_customer_summary() -> None:
    rows = split_sale(18, 9, 3)
    lookups = SplitLookups(
        {
            ORDER: [flow(qty=30)],
            "PO-0": [flow(qty=18)],
            "PO-1": [flow(qty=4), flow(qty=5)],
            "PO-2": [flow(qty=3)],
        }
    )
    line = compute(rows, lookups)
    assert line.quantity == 30
    assert line.purchase_order_no == "PO-0"
    assert line.auto_passed
    assert [Decimal(s["quantity"]) for s in line.cost_sources] == [18, 4, 5, 3]
    assert line.purchase_cny == Decimal("23.9994")
    assert compute(list(reversed(rows)), lookups).cost_total_cny == line.cost_total_cny


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [flow(qty=2)],
        [replace(flow(), gtin=None)],
        [flow(msku="OTHER")],
        [replace(flow(), unmapped_store=True)],
    ],
)
def test_split_wfs_does_not_guess_missing_or_ambiguous_cost(bad: list[FlowSegment]) -> None:
    line = compute(split_sale(1, 1), SplitLookups({"PO-0": [flow()], "PO-1": bad}))
    assert line.cost_total_cny is None
    assert "cost_missing" in line.reasons


def test_split_wfs_first_po_cannot_cover_another_but_full_customer_flow_can() -> None:
    rows = split_sale(1, 1)
    lookups = SplitLookups({"PO-0": [flow(qty=2)]})
    assert compute(rows, lookups).cost_total_cny is None
    lookups.by_po[ORDER] = [flow(qty=2)]
    assert compute(rows, lookups).cost_total_cny == 8


def test_split_wfs_preserves_fixed_and_last_received_review() -> None:
    lookups = SplitLookups(
        {
            "PO-0": [flow()],
            "PO-1": [flow(source="无源单配置-最近签收成本")],
            "PO-2": [flow(source="无源单配置-固定值")],
        }
    )
    line = compute(split_sale(1, 1), lookups)
    assert line.cost_total_cny == 16 and line.reasons == ["last_received"]
    line = compute(split_sale(1, 1, 1), lookups)
    assert line.cost_total_cny is None
    assert "fixed_value_manual" in line.reasons and not line.auto_passed


def test_split_wfs_conflicting_order_lines_do_not_share_po_costs() -> None:
    rows = split_sale(1, 1)
    groups = group_order_rows([*rows, replace(rows[2], customer_order_line_no="2")])
    lookups = SplitLookups({"PO-0": [flow()], "PO-1": [flow()]})
    line = compute_line(groups[0], store_id=STORE, lookups=lookups, settings=settings())
    assert line.cost_total_cny is None


def test_no_flow_row_at_all_is_cost_missing() -> None:
    line = compute(sale_rows(), DictLookups())
    assert line.reasons == ["cost_missing"]
    assert line.cost_sources[0]["scope_ref"] == f"order:{ORDER}"
    assert line.cost_sources[0]["scope_kind"] == "platform_order"


def test_two_segments_are_weighted_and_partial_coverage_is_missing() -> None:
    lookups = DictLookups()
    other = "SP2026T0002"
    lookups.flows = [
        flow(qty=2),  # 单价 3 / 1
        flow(source=f"shipment:{other}", qty=1, purchase="-6.00", logistics="-3.00", other="-0.5"),
    ]
    line = compute(sale_rows(qty=3), lookups)
    assert line.purchase_cny == Decimal("12.0000")  # 2×3 + 1×6
    assert line.head_cny == Decimal("5.5000")  # 2×1 + 1×3.5
    assert line.auto_passed is True

    line = compute(sale_rows(qty=4), lookups)
    assert "cost_missing" in line.reasons
    assert line.cost_total_cny is None
    assert line.cost_sources[-1]["note"] == "flow_not_covering"


def test_order_entry_overrides_only_the_items_it_has() -> None:
    """PRP §1-3：订单范围录入按项覆盖，某项为空就用来源值；套用了录入 → manual_entry 待审。"""
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.entries[(MSKU, f"order:{ORDER}")] = entry(f"order:{ORDER}", "4", None)
    line = compute(sale_rows(), lookups)
    assert (line.purchase_cny, line.head_cny) == (Decimal("4.0000"), Decimal("2.0000"))
    assert line.reasons == ["manual_entry"]
    assert line.auto_passed is False
    assert line.cost_entry_ids == ["entry-1"]
    source = line.cost_sources[0]
    assert (source["kind"], source["source_kind"], source["entry_scope"]) == (
        "entry",
        "shipment",
        "order",
    )


def test_order_entry_fills_a_fixed_value_line_and_partial_entry_stays_cost_zero() -> None:
    lookups = DictLookups()
    lookups.flows = [flow(source="无源单配置-固定值")]
    lookups.entries[(MSKU, f"order:{ORDER}")] = entry(f"order:{ORDER}", "4", "1.5")
    line = compute(sale_rows(), lookups)
    assert (line.purchase_cny, line.head_cny, line.cost_total_cny) == (
        Decimal("4.0000"),
        Decimal("1.5000"),
        Decimal("5.5000"),
    )
    assert line.reasons == ["manual_entry"]
    # 只录了采购价：头程仍空（固定值不回落到流水）→ 还要补录
    lookups.entries[(MSKU, f"order:{ORDER}")] = entry(f"order:{ORDER}", "4", None)
    line = compute(sale_rows(), lookups)
    assert line.head_cny is None and line.cost_total_cny is None
    assert line.reasons == ["cost_zero", "manual_entry"]


def test_order_entry_wins_over_an_old_shipping_scope_entry() -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.entries[(MSKU, f"shipping:{CODE}")] = entry(f"shipping:{CODE}", "3", "3.5", id="old")
    lookups.entries[(MSKU, f"order:{ORDER}")] = entry(f"order:{ORDER}", "5", None, id="new")
    line = compute(sale_rows(), lookups)
    # 采购价取订单录入；头程订单录入为空 → 用这一段当前的值（旧范围录入整体覆盖后的 3.5）
    assert (line.purchase_cny, line.head_cny) == (Decimal("5.0000"), Decimal("3.5000"))
    assert line.cost_entry_ids == ["new"]


def test_missing_owner_is_left_blank_and_does_not_block_auto_pass() -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "1234", "x")
    lookups.owners = {}
    line = compute(sale_rows(), lookups)
    # Rocky 2026-12-12：没有负责人就留空，不挂待审
    assert line.reasons == []
    assert line.auto_passed is True
    assert line.owner_id is None


def priced(order: OutboundOrder, price: str = "56", head: str = "27.28") -> OutboundOrder:
    item = replace(
        order.items[0],
        purchase_cny=Decimal(price),
        head_cny=Decimal(head),
        statement_ids=(order.outbound_order_no,),
    )
    return replace(order, items=(item,))


def test_seller_split_same_item_and_partial_override() -> None:
    lookups = DictLookups()
    lookups.outbound[ORDER] = [
        priced(outbound("WO1", (MSKU, 1, "3"))),
        priced(outbound("WO2", (MSKU, 1, "5")), "60", "26"),
    ]
    rows = [
        row("Sale", "Purchase", "Product Price", "30", fulfillment=SELLER, line=str(i))
        for i in (1, 2)
    ]
    groups = group_order_rows(rows)
    prepare_seller_quantities(groups, lookups)
    for g in groups:
        line = compute_line(g, store_id=STORE, lookups=lookups, settings=settings())
        assert (line.purchase_cny, line.head_cny, line.last_leg_cny) == (
            Decimal("58"),
            Decimal("26.64"),
            Decimal("4"),
        )
    lookups.entries[(MSKU, f"order:{ORDER}")] = CostEntry(
        "manual", MSKU, f"order:{ORDER}", Decimal("61"), None, None, "override", "pending_first"
    )
    line = compute(sale_rows(SELLER, qty=2), lookups)
    assert (line.purchase_cny, line.head_cny, line.last_leg_cny) == (
        Decimal("122"),
        Decimal("53.28"),
        Decimal("8"),
    )
    assert line.reasons == ["manual_entry", "self_fulfilled"]


def test_seller_no_wfs_cost_fallback_on_incomplete_statement() -> None:
    lookups = DictLookups()
    lookups.flows = [flow(qty=2)]
    lookups.outbound[ORDER] = [
        priced(outbound("WO1", (MSKU, 1, "3"))),
        outbound("WO2", (MSKU, 1, "5")),
    ]
    line = compute(sale_rows(SELLER, qty=2), lookups)
    assert line.purchase_cny is line.head_cny is None
    assert line.last_leg_cny == Decimal("8")
    assert "cost_missing" in line.reasons


def test_seller_fulfilled_prefills_last_leg_from_outbound_in_usd() -> None:
    lookups = DictLookups()
    lookups.flows = [flow(qty=2)]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "6899", "WFS")
    lookups.outbound[ORDER] = [
        priced(outbound("WO1", (MSKU, 2, "4.20"), fee="4.20", currency="USD"))
    ]
    line = compute(sale_rows(SELLER, qty=2), lookups)
    assert line.fulfillment_type == "seller"
    assert line.reasons == ["self_fulfilled"]  # 自发货不叠加 wfs_carrier_shipment
    assert line.last_leg_cny == Decimal("30.2400")  # 本 MSKU 分摊 4.20 × 7.2
    assert line.purchase_cny == Decimal("112") and line.head_cny == Decimal("54.56")
    assert line.cost_total_cny == Decimal("166.56") + Decimal("30.2400")
    assert line.cost_sources[0]["scope_ref"] == f"order:{ORDER}"
    assert line.cost_sources[0]["last_leg_prefill_cny"] == "15.1200"  # 单价
    assert line.cost_sources[0]["outbound_order_nos"] == [shipped("WO1")]
    assert line.auto_passed is False


def test_seller_outbound_found_by_purchase_order_no() -> None:
    """领星出库单的平台单号是沃尔玛采购单号（PO），不是客户订单号（Rocky 2026-12-03）。"""
    purchase = "800000000000000001"
    lookups = DictLookups()
    lookups.flows = [flow(qty=2)]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "6899", "WFS")
    lookups.outbound[purchase] = [outbound("WO1", (MSKU, 2, "4.20"), fee="4.20", currency="USD")]
    rows = [replace(r, purchase_order_no=purchase) for r in sale_rows(SELLER, qty=2)]
    line = compute(rows, lookups)
    assert line.last_leg_cny == Decimal("30.2400")
    assert line.cost_sources[0]["outbound_order_nos"] == [shipped("WO1")]
    # 录入范围仍按客户订单号
    assert line.cost_sources[0]["scope_ref"] == f"order:{ORDER}"


def test_seller_same_outbound_under_both_numbers_counts_once() -> None:
    purchase = "800000000000000001"
    lookups = DictLookups()
    lookups.flows = [flow(qty=2)]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "6899", "WFS")
    same = [outbound("WO1", (MSKU, 2, "4.20"), fee="4.20", currency="USD")]
    lookups.outbound[ORDER] = same
    lookups.outbound[purchase] = same
    rows = [replace(r, purchase_order_no=purchase) for r in sale_rows(SELLER, qty=2)]
    line = compute(rows, lookups)
    assert line.last_leg_cny == Decimal("30.2400")  # 不翻倍
    assert line.cost_sources[0]["outbound_order_nos"] == [shipped("WO1")]


def test_seller_two_goods_one_outbound_each_gets_only_its_own_freight() -> None:
    other_item, other_msku = "SYN-ITEM-2", "SYN-002"
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.mskus[other_item] = other_msku
    lookups.owners[other_item] = "owner-a"
    lookups.outbound[ORDER] = [
        outbound("WO1", (MSKU, 1, "4.00"), (other_msku, 1, "6.00"), fee="10.00")
    ]
    rows = [
        row("Sale", "Purchase", "Product Price", "20.00", fulfillment=SELLER, line="1"),
        row(
            "Sale",
            "Purchase",
            "Product Price",
            "30.00",
            fulfillment=SELLER,
            line="2",
            gtin="00000000000002",
            item=other_item,
        ),
    ]
    groups = group_order_rows(rows)
    lines = [compute_line(g, store_id=STORE, lookups=lookups, settings=settings()) for g in groups]
    legs = {line.msku: line.last_leg_cny for line in lines}
    # 各自只摊到自己的运费，合计 = 整单运费（以前整单 10 元每行各扣一次）
    assert legs == {MSKU: Decimal("4.0000"), other_msku: Decimal("6.0000")}
    assert sum(legs.values(), Decimal("0")) == Decimal("10.00")


def test_seller_one_good_two_outbounds_adds_up() -> None:
    lookups = DictLookups()
    lookups.flows = [flow(qty=2)]
    lookups.outbound[ORDER] = [
        outbound("WO1", (MSKU, 1, "3.00"), fee="3.00", currency="USD"),
        outbound("WO2", (MSKU, 1, "1.00"), fee="1.00", currency="USD"),
    ]
    line = compute(sale_rows(SELLER, qty=2), lookups)
    assert line.last_leg_cny == Decimal("28.8000")  # (3 + 1) × 7.2，拆两个包裹都算上
    assert line.cost_sources[0]["outbound_order_nos"] == [shipped("WO1"), shipped("WO2")]
    assert line.cost_sources[0]["last_leg_msku_total_cny"] == "28.8000"


@pytest.mark.parametrize(
    ("items", "note"),
    [
        ((("SYN-002", 1, "6.00"),), "msku_not_in_outbound"),
        (((MSKU, 1, None),), "apportion_freight_missing"),
        (((MSKU, None, "6.00"),), "outbound_count_missing"),
    ],
)
def test_seller_without_own_msku_freight_leaves_last_leg_empty(
    items: tuple[tuple[str, int | None, str | None], ...], note: str
) -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.outbound[ORDER] = [outbound("WO1", *items, fee="10.00")]
    line = compute(sale_rows(SELLER), lookups)
    # 不退回整单运费：尾程留空、待审
    assert line.last_leg_cny is None
    assert line.cost_total_cny is None
    assert line.reasons == ["cost_missing", "self_fulfilled"]
    assert line.cost_sources[0]["last_leg_note"] == note
    assert line.cost_sources[0]["scope_ref"] == f"order:{ORDER}"


def test_seller_voided_outbound_is_skipped_only_shipped_one_counts() -> None:
    # 刘云龙 11-27 终审：已截单 / 已作废不计运费（以前会 5 + 6 = 11）
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.outbound[ORDER] = [
        outbound("WO1", (MSKU, 1, "5.00"), fee="5.00", status="已作废"),
        outbound("WO2", (MSKU, 1, "6.00"), fee="6.00"),
    ]
    line = compute(sale_rows(SELLER), lookups)
    assert line.last_leg_cny == Decimal("6.0000")
    assert line.cost_sources[0]["outbound_order_nos"] == [
        {"no": "WO1", "status": "已作废", "counted": False},
        shipped("WO2"),
    ]
    assert "last_leg_note" not in line.cost_sources[0]


@pytest.mark.parametrize("status", [None, "3", "物流下单"])
def test_seller_outbound_with_unverified_status_leaves_last_leg_pending(
    status: str | None,
) -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.outbound[ORDER] = [outbound("WO1", (MSKU, 1, "6.00"), fee="6.00", status=status)]
    line = compute(sale_rows(SELLER), lookups)
    # 状态确认不了：不自动算，单独的留空原因，页面显示"出库单状态待核实"
    assert line.last_leg_cny is None
    assert line.cost_total_cny is None
    assert line.reasons == ["cost_missing", "self_fulfilled"]
    assert line.cost_sources[0]["last_leg_note"] == "outbound_status_unverified"
    assert line.cost_sources[0]["last_leg_msku_total_cny"] is None


def test_seller_all_outbounds_voided_is_not_in_outbound() -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.outbound[ORDER] = [outbound("WO1", (MSKU, 1, "5.00"), status="已截单")]
    line = compute(sale_rows(SELLER), lookups)
    assert line.last_leg_cny is None
    assert line.cost_sources[0]["last_leg_note"] == "msku_not_in_outbound"


def test_seller_one_package_missing_count_blanks_the_whole_freight() -> None:
    # 两个包裹 3 + 5，其中一个没填件数：整体留空待审，不是 8 ÷ 1 全摊到一件上
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.outbound[ORDER] = [
        outbound("WO1", (MSKU, 1, "3.00"), fee="3.00"),
        outbound("WO2", (MSKU, None, "5.00"), fee="5.00"),
    ]
    line = compute(sale_rows(SELLER), lookups)
    assert line.last_leg_cny is None
    assert line.cost_total_cny is None
    assert line.cost_sources[0]["last_leg_note"] == "outbound_count_missing"
    assert line.cost_sources[0]["last_leg_msku_total_cny"] is None  # 合计也不给，免得误导
    assert line.cost_sources[0]["last_leg_prefill_cny"] is None


def test_cost_entry_on_platform_order_scope_covers_seller_line() -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "1234", "x")
    lookups.outbound[ORDER] = [outbound("WO1", (MSKU, 1, "30"), fee="30")]
    lookups.entries[(MSKU, f"order:{ORDER}")] = CostEntry(
        "entry-1",
        MSKU,
        f"order:{ORDER}",
        Decimal("3.5"),
        Decimal("4"),
        Decimal("28"),
        "override",
        "pending_first",
    )
    line = compute(sale_rows(SELLER), lookups)
    assert line.reasons == ["manual_entry", "self_fulfilled"]
    assert line.cost_entry_ids == ["entry-1"]
    assert (line.purchase_cny, line.head_cny, line.last_leg_cny) == (
        Decimal("3.5000"),
        Decimal("4.0000"),
        Decimal("28.0000"),
    )
    assert line.cost_sources[0]["kind"] == "entry"
    assert all(scope != f"shipping:{CODE}" for _, scope in lookups.entry_calls)


def test_cost_entry_on_shipping_scope_clears_shipment_reasons() -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.headers[CODE] = ShipmentHeader(CODE, "6899", "WFS")
    lookups.entries[(MSKU, f"shipping:{CODE}")] = CostEntry(
        "entry-2",
        MSKU,
        f"shipping:{CODE}",
        Decimal("3"),
        Decimal("3.5"),
        None,
        "confirm",
        "pending_first",
    )
    line = compute(sale_rows(), lookups)
    # 旧的发货单范围录入照旧整体覆盖；套用了人工录入 → manual_entry，不自动通过（#373 复审 P1）
    assert line.reasons == ["manual_entry"]
    assert line.cost_entry_ids == ["entry-2"]
    assert line.cost_total_cny == Decimal("6.5000")
    assert line.auto_passed is False
    revoked = CostEntry("entry-2", MSKU, f"shipping:{CODE}", None, None, None, "confirm", "revoked")
    lookups.entries[(MSKU, f"shipping:{CODE}")] = revoked
    line = compute(sale_rows(), lookups)
    # 撤销后回到流水成本，发货单来源自动通过
    assert (line.reasons, line.auto_passed, line.cost_total_cny) == ([], True, Decimal("8.0000"))


def test_bill_store_sku_resolves_walmart_item_id_and_local_sku_via_listing() -> None:
    # 账单 Partner Item Id 是店铺 SKU；沃尔玛 ItemID、本地 SKU、MSKU、负责人都按它经 Listing 查
    lookups = DictLookups()
    line = compute(sale_rows(), lookups)
    assert (line.item_id, line.sku, line.msku, line.owner_id) == (None, None, MSKU, "owner-a")
    lookups.item_ids["SYN-ITEM-1"] = "30000000001"
    lookups.local_skus["SYN-ITEM-1"] = "SYN-L001"
    line = compute(sale_rows(), lookups)
    assert (line.item_id, line.sku) == ("30000000001", "SYN-L001")


def test_cancelled_refund_is_pending_with_zero_cost() -> None:
    rows = sale_rows(SELLER) + [
        row("Refund", "Keep-it refund", "Product Price", "-20.00", fulfillment=SELLER),
        row("Refund", "Keep-it refund", "Commission on Product", "3.00", fulfillment=SELLER),
    ]
    line = compute(rows, DictLookups())
    assert line.line_kind == "sale"
    assert line.quantity == Decimal("0")
    assert line.reasons == ["cancelled_refund"]
    assert line.cost_total_cny == Decimal("0")
    assert line.refund_usd == Decimal("-20.00")


def test_refund_line_cost_is_always_zero() -> None:
    """Rocky 2026-12-12：退款行一律不冲回成本、按 0——找不到原销售行、原行成本不全、免退货退款，
    都一样，不待审。"""
    refund = [
        row("Refund", "Return Refund", "Product Price", "-20.00", qty=1),
        row("Refund", "Return Refund", "Commission on Product", "3.00", qty=1),
    ]
    lookups = DictLookups()
    line = compute(refund, lookups)
    assert line.line_kind == "refund"
    assert line.quantity == Decimal("-1")
    # 找不到原销售行（如 10 月前卖出 10 月退货）：不再待审
    assert line.reasons == []
    assert (line.purchase_cny, line.head_cny, line.last_leg_cny) == (
        Decimal("0"),
        Decimal("0"),
        None,
    )
    assert line.cost_total_cny == Decimal("0")
    assert line.auto_passed is True
    assert line.cost_sources == [{"kind": "refund", "returned": True, "note": "refund_cost_zero"}]

    # 找得到原销售行也不冲回
    lookups.originals[(ORDER, "1", GTIN)] = OriginalLine(
        Decimal("2"), Decimal("6"), Decimal("7"), None, True, MSKU
    )
    line = compute(refund, lookups)
    assert line.cost_total_cny == Decimal("0")
    assert line.reasons == []

    keep = [row("Refund", "Keep-it refund", "Product Price", "-20.00", qty=1)]
    line = compute(keep, lookups)
    assert line.cost_total_cny == Decimal("0")
    assert line.cost_sources[0]["returned"] is False


def test_refund_with_incomplete_original_cost_is_zero_not_pending() -> None:
    # 以前（刘云龙 11-28 P1）原行成本不全要留空待审；退款不冲回以后，原行成本全不全都不影响退款行
    refund = [row("Refund", "Return Refund", "Product Price", "-20.00", qty=1)]
    lookups = DictLookups()
    lookups.originals[(ORDER, "1", GTIN)] = OriginalLine(
        Decimal("1"), Decimal("3"), None, None, True, MSKU
    )
    line = compute(refund, lookups)
    assert line.cost_total_cny == Decimal("0")
    assert line.reasons == []
    assert line.auto_passed is True


def test_seller_refund_cost_is_zero_including_last_leg() -> None:
    refund = [row("Refund", "Return Refund", "Product Price", "-20.00", qty=1, fulfillment=SELLER)]
    lookups = DictLookups()
    lookups.originals[(ORDER, "1", GTIN)] = OriginalLine(
        Decimal("1"), Decimal("3"), Decimal("2"), Decimal("5"), True, MSKU
    )
    line = compute(refund, lookups)
    assert line.fulfillment_type == "seller"
    assert (line.purchase_cny, line.head_cny, line.last_leg_cny) == (
        Decimal("0"),
        Decimal("0"),
        Decimal("0"),
    )
    assert line.cost_total_cny == Decimal("0")
    assert line.reasons == []


def test_refund_without_sku_takes_msku_from_original_sale_line() -> None:
    refund = [row("Refund", "Return Refund", "Product Price", "-20.00", qty=1, item=None)]
    lookups = DictLookups()
    lookups.originals[(ORDER, "1", GTIN)] = OriginalLine(
        Decimal("1"), Decimal("3"), Decimal("2"), None, True, MSKU
    )
    line = compute(refund, lookups)
    assert line.msku == MSKU
    assert line.cost_total_cny == Decimal("0")


def test_mcf_line_follows_wfs_rules_not_seller() -> None:
    rows = [
        row("Other", "WFS MultiChannelFulfillmentFee", "", "-6.00", qty=None, fulfillment=""),
        row("Sale", "Purchase", "Product Price", "20.00", qty=1, fulfillment=""),
    ]
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "1234", "x")
    lookups.outbound[ORDER] = [outbound("WO1", (MSKU, 1, "30"), fee="30")]
    line = compute(rows, lookups)
    assert line.line_kind == "sale"  # 同组里有 Product Price 销售行
    mcf_only = compute(rows[:1], lookups)
    assert mcf_only.line_kind == "mcf"
    assert mcf_only.fulfillment_type == "wfs"
    assert mcf_only.mcf_fee_usd == Decimal("-6.00")
    assert "self_fulfilled" not in mcf_only.reasons
    assert mcf_only.last_leg_cny is None
    assert mcf_only.cost_sources[0]["scope_ref"] == f"shipping:{CODE}"


def test_refund_reversal_goes_to_refund_column() -> None:
    assert (
        categorize("Dispute Settlement", "Customer Return Reversal", "Fee/Reimbursement")
        == "refund"
    )
    assert (
        categorize(
            "Adjustment",
            "CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED",
            "Fee/Reimbursement",
        )
        == "refund"
    )
    assert categorize("Service Fee", "Walmart Return Shipping Charge", "Item Fees") == "return_fee"


def test_fx_missing_leaves_usd_cost_empty() -> None:
    lookups = DictLookups()
    lookups.rates = {}
    lookups.flows = [flow()]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "1234", "x")
    line = compute(sale_rows(), lookups)
    assert (line.fx_status, line.fx_rate, line.cost_total_usd) == ("missing", None, None)
    assert line.cost_total_cny == Decimal("8.0000")


def test_content_hash_ignores_nothing_business_and_changes_with_cost() -> None:
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.details[(CODE, MSKU)] = detail()
    lookups.headers[CODE] = ShipmentHeader(CODE, "1234", "x")
    first = compute(sale_rows(), lookups)
    second = compute(sale_rows(), lookups)
    assert first.content_hash == second.content_hash
    # 第 6 项（R10）：只有流水 row_hash 变 → 内容摘要不变（cost_sources 里照存）
    lookups.flows = [flow(row_hash="b" * 64)]
    moved = compute(sale_rows(), lookups)
    assert moved.cost_sources[0]["flow_row_hash"] == "b" * 64
    assert moved.content_hash == first.content_hash
    lookups.flows = [flow(purchase="-6.20")]
    third = compute(sale_rows(), lookups)
    assert third.content_hash != first.content_hash


def test_review_hash_only_follows_what_reviewers_care_about() -> None:
    """PRP §1-4：复审指纹只随件数、金额、货本、汇率、录入的值变；原因代码、成本来源明细、
    是否自动通过变了不变；库里 7.20000000 和算出的 7.2 算同一个数。"""
    lookups = DictLookups()
    lookups.flows = [flow()]
    base = compute(sale_rows(), lookups)
    same = replace(
        base,
        reasons=["cost_zero"],
        auto_passed=False,
        cost_sources=[{**base.cost_sources[0], "note": "x", "flow_row_hash": "c" * 64}],
    )
    assert review_hash(same) == review_hash(base)
    assert review_hash(replace(base, purchase_cny=Decimal("6.1"))) != review_hash(base)
    stored = {
        "quantity": Decimal("1.0000"),
        "fx_rate": Decimal("7.20000000"),
        "purchase_cny": Decimal("6.0000"),
    }
    computed = {"quantity": Decimal("1"), "fx_rate": Decimal("7.2"), "purchase_cny": Decimal("6")}
    assert review_hash_of(stored, []) == review_hash_of(computed, [])
    # 套用录入按三项值，不按录入 id：撤销后再录同样的值不该标复审
    one = [{"entry_id": "a", "purchase_cny": "4.0000", "head_cny": None, "last_leg_cny": None}]
    two = [{"entry_id": "b", "purchase_cny": "4", "head_cny": None, "last_leg_cny": None}]
    assert review_hash_of(computed, one) == review_hash_of(computed, two)
