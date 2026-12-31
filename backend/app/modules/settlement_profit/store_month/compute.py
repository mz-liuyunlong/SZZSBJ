"""层一计算（纯计算，不写库）：一家店一个账单月 → 商品行、店铺级项目、每期对平。

输入由 calc.py 从库里读好传进来（StoreMonthInputs），这里全程 Decimal、不碰数据库，
方便用合成数据测。
口径见结算利润方案 v0.8 §2、§4 与 _deploy_tmp/kickoff/code-ai-2-notes/20261214_sp1-file-plan.md。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from app.modules.settlement_profit.order_review.rules import BillRow, group_order_rows
from app.modules.settlement_profit.store_month import bill_types
from app.modules.settlement_profit.store_month.allocate import (
    PriceFormula,
    Snapshot,
    largest_remainder,
    month_snapshots,
    review_accelerator_weights,
)
from app.modules.settlement_profit.store_month.fee_periods import FeePeriods
from app.modules.settlement_profit.store_month.reserves import (
    PAYMENTS,
    RELEASED,
    RESERVE_TYPES,
    WITHHELD,
)
from app.modules.settlement_profit.transaction_types import type_code

if TYPE_CHECKING:
    from app.modules.integration_sync.ad_store_attribution import StoreSpend

ZERO = Decimal("0")
TOLERANCE = Decimal("0.01")
SIGNED_COLUMNS = (
    "sales_usd",
    "refund_usd",
    "promotion_usd",
    "commission_usd",
    "return_fee_usd",
    "tax_withheld_usd",
    "wfs_fulfillment_fee_usd",
    "mcf_fee_usd",
    "storage_fee_usd",
    "transfer_fee_usd",
    "review_accelerator_usd",
    "other_wfs_service_usd",
    "disposal_loss_usd",
)
SPEND_COLUMNS = ("ad_sp_usd", "ad_sb_usd", "ad_sv_usd", "sem_usd")  # 花费（正数），利润里减
ORDER_COLUMNS = SIGNED_COLUMNS[:8]
ALLOCATED_COLUMN = {
    "storage_fee": "storage_fee_usd",
    "transfer_fee": "transfer_fee_usd",
    "review_accelerator": "review_accelerator_usd",
}
# 没有数据源的列（方案 §9 第 5 条）：每行都记；包装费不挡结账（SP-4 用）
GAP_AD_SB = "ad_sb_no_source"
AD_GAPS = {"sp": "ad_sp", "sb": GAP_AD_SB, "sv": "ad_sv", "sem": "sem"}
GAP_DISPOSAL_VALUE = "disposal_value"
GAP_PACKING = "packing_fee"
GAP_LAYER2 = "pending_layer2"
# 终审 P2-03：非美元账单行不换算、拦下——不进任何金额，这个月记这一项（挡结账，和其他待数据一样）
GAP_NON_USD = "non_usd_bill_rows"


# --------------------------------------------------------------------------- 输入


@dataclass(frozen=True, slots=True)
class PeriodIn:
    key: str
    report_date: date
    start: date | None
    end: date | None
    rate: Decimal | None  # 该期账单日所在月的美元汇率
    walmart_payable: Decimal | None = None
    line_count: int | None = None
    reserves: tuple[Decimal, ...] | None = ()


@dataclass(frozen=True, slots=True)
class OrderLineIn:
    period_key: str
    item_id: str | None
    msku: str | None
    sku: str | None
    owner_id: str | None
    line_kind: str
    quantity: Decimal
    amounts: Mapping[str, Decimal]  # ORDER_COLUMNS
    settlement_amount_usd: Decimal
    purchase_cny: Decimal | None
    head_cny: Decimal | None
    last_leg_cny: Decimal | None
    cost_total_cny: Decimal | None
    cost_total_usd: Decimal | None
    line_key: str = ""


@dataclass(frozen=True, slots=True)
class WfsLineIn:
    id: str
    parent_id: str | None
    period_key: str
    fee_type: str
    item_id: str
    quantity: Decimal | None
    amount_usd: Decimal


@dataclass(slots=True)
class AdjustmentIn:
    """生效中的财务调整（SP-2）：指定商品（待指定 → ItemID）、备注「改按销售额分」。"""

    id: str
    line_key: str
    kind: str  # assign_item / note
    target_item_id: str | None = None
    action: str | None = None  # note 调整的动作标记（amount_field 列）；普通备注为空


# 评价加速器缺售价时财务确认「改按销售额分」：kind = note、amount_field = 这个值
# （导师回复 44 第 5 条）。
# 计算只认这个结构化字段，不看备注正文（SP-2 方案审核 P2-3）
SALES_WEIGHT_ACTION = "sales_weight"
# 财务指定过（指定商品 / 改按销售额分）的一笔，后来数据到齐、系统自己能分了：
# 仍按财务的指定算（FU-13，业务负责人 2026-12-17 定 A：以人工为准），只加这个提示，
# 由财务决定要不要撤销指定。
# 进 reasons（页面「说明」列显示）；不进审核依据，已审的不会因此回到待审。
AUTO_AVAILABLE = "auto_available"


def store_line_key(store_id: str, bill_month: date, source_kind: str, source_ref: str) -> str:
    """店铺级项目的 line_key（主方案 §8.11：店铺 + 账单月 + source_kind + source_ref）。

    调整按它引用店铺级项目。"""
    return f"{store_id}|{bill_month.isoformat()}|{source_kind}|{source_ref}"[:320]


@dataclass(slots=True)
class StoreMonthInputs:
    store_id: str
    bill_month: date
    periods: list[PeriodIn]
    order_lines: list[OrderLineIn]
    bill_rows: dict[str, list[BillRow]]  # 期 → 该期全部账单明细
    settlement_wfs: list[WfsLineIn]  # WFS 费用明细 settlement 来源（原行 + 分摊子行）
    storage_wfs: dict[str, list[WfsLineIn]]  # 期 → 当期仓储费报表行
    inbound_wfs: list[WfsLineIn]
    sem: list[tuple[date, str, Decimal]]  # (日期, ItemID, 花费)
    ads: Sequence[tuple[date, str | None, str | None, Decimal | None]] | None
    snapshots: list[Snapshot]  # 每份快照带自己快照日的售价
    price_formula: PriceFormula = field(default_factory=PriceFormula)
    adjustments: list[AdjustmentIn] = field(default_factory=list)  # 只放生效中（active）的
    ad_covered: set[tuple[date, str]] = field(default_factory=set)
    ad_issues: Counter[date] = field(default_factory=Counter)
    fee_periods: FeePeriods | None = None
    ad_store_only: list[StoreSpend] = field(default_factory=list)
    wfs_snapshots: dict[str, str] = field(default_factory=dict)
    offsite: dict[str, dict[str, Any]] = field(default_factory=dict)


# --------------------------------------------------------------------------- 输出


@dataclass(slots=True)
class ItemOut:
    item_id: str | None
    msku: str | None
    values: dict[str, Any]


@dataclass(slots=True)
class StoreItemOut:
    source_kind: str
    source_ref: str
    period_key: str | None
    transaction_type: str | None
    amount_usd: Decimal
    amount_cny: Decimal | None
    fx_rate: Decimal | None
    allocation_method: str | None
    allocation: dict[str, str]
    reasons: list[str]
    notes: list[str]
    assign_status: str


@dataclass(slots=True)
class ReconcileOut:
    period_key: str
    values: dict[str, Any]


@dataclass(slots=True)
class StoreMonthOut:
    items: list[ItemOut]
    store_items: list[StoreItemOut]
    reconcile: list[ReconcileOut]
    warnings: list[str]


# --------------------------------------------------------------------------- 计算


@dataclass(slots=True)
class _Acc:
    """一个商品一期的累计。"""

    amounts: dict[str, Decimal] = field(default_factory=lambda: defaultdict(lambda: ZERO))
    quantity: Decimal = ZERO
    purchase_cny: Decimal = ZERO
    head_cny: Decimal = ZERO
    last_leg_cny: Decimal = ZERO
    cost_total_cny: Decimal = ZERO
    cost_total_usd: Decimal = ZERO
    cost_seen: bool = False
    incomplete: int = 0
    active: bool = False
    offsite: Decimal = ZERO


def _item_key(
    item_id: str | None, msku: str | None, sku: str | None
) -> tuple[str | None, str | None]:
    item = (item_id or "").strip() or None
    if item is not None:
        return item, None
    # 没有 ItemID：按 MSKU 落一行（方案 §9 第 2 条）；MSKU 也没有时用 SKU，再没有记「未知」
    return None, (msku or "").strip() or (sku or "").strip() or "未知"


STORE_PROFIT_VERSION = "walmart_paid_v2"
# 领星与 WFS 对同一种退货中心弃置费的两种记法。仍参与现金对账。
RC_DISPOSAL = {"WFS RC_InventoryDisposalFee", "WFS Returned Item Disposal Fee"}


def _store_profit(
    period: PeriodIn,
    rows: list[BillRow],
    orders: list[OrderLineIn],
    bill: Decimal,
    destinations: Mapping[str, Decimal],
    failed: bool,
    unknown: bool,
    offsite: Decimal = ZERO,
) -> dict[str, Any]:
    """店铺实扣独立于商品归属。先核原始应付，再排除公司项和已含在头程的入仓费。"""
    ads = destinations.get("ad_diff", ZERO)
    inbound = destinations.get("inbound_diff", ZERO)
    company = destinations.get("company_income", ZERO)
    rc = sum(
        (r.amount for r in rows if (r.transaction_description or "").strip() in RC_DISPOSAL), ZERO
    )
    net = bill + ads - rc
    snapshot = {
        "version": STORE_PROFIT_VERSION,
        "line_count": len(rows),
        "ads_charged_usd": str(-ads),
        "net_usd": str(net),
        "offsite_promotion_usd": str(offsite),
        "excluded_rc_disposal_usd": str(rc),
    }
    if not rows or period.line_count != len(rows):
        return {**snapshot, "blocked": "bill_lines"}
    # 账单经营金额与平台打款之间只允许有凭证的资金变动，绝不加到利润 net。
    if period.walmart_payable is None or period.reserves is None:
        return {**snapshot, "blocked": "payable"}
    # 领星若也返回预留金，已在经营明细中排除，必须能逐笔对应平台凭证。
    reported = Counter(
        ((r.transaction_description or "").strip(), r.amount)
        for r in rows
        if (r.transaction_description or "").strip() in RESERVE_TYPES
    )
    evidence = Counter((WITHHELD if a < 0 else RELEASED, a) for a in period.reserves)
    if reported - evidence:
        return {**snapshot, "blocked": "payable"}
    reserve = sum(period.reserves, ZERO)
    if period.reserves:
        snapshot["reserve_delta_usd"] = str(reserve)
    if net + rc + inbound + company + reserve != period.walmart_payable:
        return {**snapshot, "blocked": "payable"}
    if failed or unknown or any((r.currency_code or "").upper() != "USD" for r in rows):
        return {**snapshot, "blocked": "reconcile"}
    # 正负订单可能互抵，即使金额对平也必须检查成本来源的订单组数。
    if len(group_order_rows(rows)) != len(orders):
        return {**snapshot, "blocked": "orders"}
    if period.rate is None or period.rate <= ZERO:
        return {**snapshot, "blocked": "fx"}
    usd = cny = ZERO
    for line in orders:
        if line.cost_total_usd is None or line.cost_total_cny is None:
            return {**snapshot, "blocked": "cost"}
        usd += line.cost_total_usd
        cny += line.cost_total_cny
    return {
        **snapshot,
        "cost_usd": str(usd),
        "cost_cny": str(cny),
        "rate": str(period.rate),
        "profit_usd": str(net - usd + offsite),
        "profit_cny": str((net + offsite) * period.rate - cny),
    }


def _storage_weights(
    lines: Iterable[WfsLineIn], report_key: str
) -> tuple[dict[str, Decimal], str | None]:
    report = [row for row in lines if row.period_key == report_key and row.fee_type == "StorageFee"]
    if not report:
        return {}, "no_storage_report"

    # WFS preserves both the original fee and its split rows. Count its item attribution once.
    parent_amounts = {row.id: row.amount_usd for row in report if not row.parent_id}
    child_totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for row in report:
        if row.parent_id:
            child_totals[row.parent_id] += row.amount_usd
    if any(parent_amounts.get(key) != amount for key, amount in child_totals.items()):
        return {}, "storage_split_incomplete"

    net: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for row in report:
        if row.id in child_totals or not row.amount_usd:
            continue
        if not row.item_id:
            return {}, "storage_item_missing"
        net[row.item_id] += row.amount_usd

    # Net reversals on the same item before computing its share. Opposite net signs
    # across items cannot be expressed by the existing non-negative allocation weights.
    if any(v > 0 for v in net.values()) and any(v < 0 for v in net.values()):
        return {}, "storage_mixed_sign_basis"
    weights = {item: abs(value) for item, value in net.items() if value}
    return weights, None if weights else "storage_zero_basis"


def _in_period(day: date, period: PeriodIn) -> bool:
    return period.start is not None and period.end is not None and period.start <= day <= period.end


def compute(inputs: StoreMonthInputs) -> StoreMonthOut:
    periods = {p.key: p for p in inputs.periods}
    acc: dict[tuple[str | None, str | None], dict[str, _Acc]] = defaultdict(
        lambda: defaultdict(_Acc)
    )
    meta: dict[tuple[str | None, str | None], dict[str, Counter[str]]] = defaultdict(
        lambda: {"sku": Counter(), "owner": Counter(), "msku": Counter()}
    )
    period_meta = defaultdict(lambda: {"sku": Counter(), "owner": Counter(), "msku": Counter()})
    warnings: list[str] = []

    # 1. 订单行汇总（货本为空不当 0 加，计入货本不全行数）
    sales_qty: dict[str, Counter[str]] = defaultdict(Counter)  # 期 → ItemID → 销售件数
    sales_amount: Counter[str] = Counter()  # ItemID → 本月销售额
    order_total: Counter[str] = Counter()  # 期 → 订单行结算金额
    order_costs: dict[str, list[OrderLineIn]] = defaultdict(list)
    for line in inputs.order_lines:
        order_costs[line.period_key].append(line)
        key = _item_key(line.item_id, line.msku, line.sku)
        a = acc[key][line.period_key]
        a.active = True
        a.quantity += line.quantity
        for column in ORDER_COLUMNS:
            a.amounts[column] += line.amounts.get(column, ZERO)
        if line.cost_total_usd is None:
            a.incomplete += 1
        else:
            a.cost_total_usd += line.cost_total_usd
            a.cost_seen = True
        for name in ("purchase_cny", "head_cny", "last_leg_cny", "cost_total_cny"):
            value = getattr(line, name)
            if value is not None:
                setattr(a, name, getattr(a, name) + value)
        order_total[line.period_key] += line.settlement_amount_usd
        for m in (meta[key], period_meta[line.period_key, key]):
            if line.sku:
                m["sku"][line.sku] += 1
            if line.owner_id:
                m["owner"][line.owner_id] += 1
            if line.msku:
                m["msku"][line.msku] += 1
        if key[0] is not None:
            if line.line_kind == "sale" and line.quantity > 0:
                sales_qty[line.period_key][key[0]] += line.quantity
            sales_amount[key[0]] += line.amounts.get("sales_usd", ZERO)

    store_items: list[StoreItemOut] = []
    allocated_total: Counter[str] = Counter()
    pending_total: Counter[str] = Counter()
    by_dest: dict[str, Counter[str]] = defaultdict(Counter)  # 期 → 去向 → 金额
    unknown: dict[str, list[BillRow]] = defaultdict(list)
    pending_count: Counter[str] = Counter()
    non_usd: Counter[str] = Counter()
    bill_total: Counter[str] = Counter()

    # 2. 店铺级账单行归类
    from app.modules.settlement_profit.store_month.sources import store_level_rows

    sem_refunds: dict[str, Decimal] = defaultdict(Decimal)
    sem_bill_charges: dict[str, Decimal] = defaultdict(Decimal)
    for period_key, all_rows in inputs.bill_rows.items():
        # 非美元行拦下（终审 P2-03）：不进商品行、店铺级、对平合计，只计行数
        rows = []
        for row in all_rows:
            if (row.currency_code or "USD").upper() == "USD":
                rows.append(row)
            else:
                non_usd[period_key] += 1
        store_rows = {id(r) for r in store_level_rows(rows)}
        for row in rows:
            desc = (row.transaction_description or "").strip()
            if desc in PAYMENTS or desc in RESERVE_TYPES:
                continue
            if id(row) not in store_rows:
                bill_total[period_key] += row.amount  # 订单行部分
                continue
            dest = bill_types.destination(row.transaction_description)
            if (
                row.transaction_type == "Campaigns"
                and row.transaction_description == "SEM Marketing"
                and row.amount_type == "SEM Marketing Fee"
                and row.amount > 0
            ):
                # SEM 账单的正数返还是公司收入，只在本期另列。
                dest = "company_income"
                sem_refunds[period_key] += row.amount
            elif dest == "ad_diff" and row.transaction_description == "SEM Marketing":
                sem_bill_charges[period_key] += row.amount
            by_dest[period_key][dest] += row.amount
            if dest not in bill_types.OUTSIDE_TOTAL:
                bill_total[period_key] += row.amount
            if dest == "unassigned":
                unknown[period_key].append(row)
    unknown_types = {
        key: sorted({(r.transaction_description or "").strip() or "（空）" for r in rows})
        for key, rows in unknown.items()
    }
    for period_key, descs in unknown_types.items():
        warnings.append(f"unknown_bill_types:{period_key}:{','.join(descs)}")
    for period_key, count in sorted(non_usd.items()):
        warnings.append(f"non_usd_bill_rows:{period_key}:{count}")

    # 3. 评价加速器权重（按月：快照日落在本月各期窗口内）
    windows = [(p.start, p.end) for p in inputs.periods if p.start and p.end]
    chosen = month_snapshots(inputs.snapshots, windows)  # type: ignore[arg-type]
    enrolled = {s.item_id for s in chosen}
    enrolled_sales = {item: sales_amount[item] for item in enrolled}
    ra = review_accelerator_weights(chosen, enrolled_sales, inputs.price_formula)

    def store_item(
        kind: str,
        period: PeriodIn,
        amount: Decimal,
        *,
        suffix: str = "",
        description: str | None = None,
        method: str | None = None,
        allocation: Mapping[str, Decimal] | None = None,
        reasons: Iterable[str] = (),
        notes: Iterable[str] = (),
        assign_status: str = "assigned",
        pending_units: int = 1,
    ) -> None:
        if assign_status == "pending":
            pending_total[period.key] += amount
            pending_count[period.key] += pending_units
        rate = period.rate
        store_items.append(
            StoreItemOut(
                source_kind=kind,
                source_ref=period.key + suffix,
                period_key=period.key,
                transaction_type=description,
                amount_usd=amount,
                amount_cny=None if rate is None else (amount * rate).quantize(Decimal("0.0001")),
                fx_rate=rate,
                allocation_method=method,
                allocation={k: str(v) for k, v in sorted((allocation or {}).items())},
                reasons=sorted(set(reasons)),
                notes=list(notes),
                assign_status=assign_status,
            )
        )

    # 生效中的调整（SP-2）：按店铺级项目的 line_key 找
    assigns = {
        a.line_key: a for a in inputs.adjustments if a.kind == "assign_item" and a.target_item_id
    }
    sales_basis = {
        a.line_key: a
        for a in inputs.adjustments
        if a.kind == "note" and a.action == SALES_WEIGHT_ACTION
    }

    def pending_key(kind: str, period: PeriodIn) -> str:
        return store_line_key(
            inputs.store_id, inputs.bill_month, "unassigned_bill", f"{period.key}:{kind}"
        )

    def allocate(
        kind: str,
        period: PeriodIn,
        amount: Decimal,
        weights: Mapping[str, Decimal],
        method: str,
        notes: list[str],
        reasons: Iterable[str] = (),
        confirmed: AdjustmentIn | None = None,
        auto_available: bool = False,
    ) -> None:
        shares = largest_remainder(amount, weights) if amount else {}
        if confirmed is not None and amount:
            # 财务确认「改按销售额分」（终审第 4 轮 P1-01）：行的身份不变，仍是这一笔待指定
            # （unassigned_bill + 后缀，同一个 line_key），调整一直挂在原来那一行上。
            # 分出来了 → assigned + 分摊结果；按销售额也分不出 → 仍待指定、调整照样生效。
            tag = f"adjustment:{confirmed.id}"
            if auto_available:
                reasons = [*reasons, AUTO_AVAILABLE]
            if shares:
                for item, share in shares.items():
                    acc[(item, None)][period.key].amounts[ALLOCATED_COLUMN[kind]] += share
                    acc[(item, None)][period.key].active = True
                store_item(
                    "unassigned_bill",
                    period,
                    amount,
                    suffix=f":{kind}",
                    description=kind,
                    method=method,
                    allocation=shares,
                    reasons=reasons,
                    notes=[*notes, tag],
                    assign_status="assigned",
                )
                allocated_total[period.key] += amount
            else:
                store_item(
                    "unassigned_bill",
                    period,
                    amount,
                    suffix=f":{kind}",
                    description=kind,
                    reasons=reasons,
                    notes=[*notes, tag, "sales_weight_no_sales"],
                    assign_status="pending",
                )
            return
        assign = assigns.get(pending_key(kind, period)) if amount else None
        if assign is not None:
            # 财务指定了商品（调整立刻进计算，调整本身走初审 / 终审）：整笔进那个商品。
            # 后来数据到齐、系统能自己分了（shares 不空）也照指定算、行身份不变，只加提示
            # （FU-13 A：以人工为准；要改自动由财务撤销指定）
            target = assign.target_item_id or ""
            if shares:
                reasons = [*reasons, AUTO_AVAILABLE]
            acc[(target, None)][period.key].amounts[ALLOCATED_COLUMN[kind]] += amount
            acc[(target, None)][period.key].active = True
            store_item(
                "unassigned_bill",
                period,
                amount,
                suffix=f":{kind}",
                description=kind,
                method="assigned_item",
                allocation={target: amount},
                reasons=reasons,
                notes=[*notes, f"adjustment:{assign.id}"],
                assign_status="assigned",
            )
            allocated_total[period.key] += amount
            return
        if shares:
            for item, share in shares.items():
                acc[(item, None)][period.key].amounts[ALLOCATED_COLUMN[kind]] += share
                acc[(item, None)][period.key].active = True
            store_item(kind, period, amount, method=method, allocation=shares, notes=notes)
            allocated_total[period.key] += amount
        elif amount:
            # 分不出 → 待指定（来自结算单，参与对平）
            store_item(
                "unassigned_bill",
                period,
                amount,
                suffix=f":{kind}",
                description=kind,
                reasons=reasons,
                notes=notes,
                assign_status="pending",
            )

    for period in inputs.periods:
        dests = by_dest.get(period.key, Counter())
        # 仓储费：按当期明细分摊，不借其他账期的商品权重
        storage_weights, gap = _storage_weights(inputs.storage_wfs.get(period.key, []), period.key)
        notes = [gap] if gap and dests.get("storage_fee") else []
        allocate(
            "storage_fee",
            period,
            dests.get("storage_fee", ZERO),
            storage_weights,
            "storage_report_amount",
            notes,
        )

        # 调拨费：WFS 明细同类型行件数；没有 → 该店当期各 ItemID 销售件数并标注
        transfer_weights: Counter[str] = Counter()
        for line in inputs.settlement_wfs:
            if (
                line.period_key == period.key
                and line.fee_type == "InventoryTransferFee"
                and line.item_id
                and line.quantity
            ):
                transfer_weights[line.item_id] += abs(line.quantity)
        method, notes = "transfer_detail_qty", []
        if not transfer_weights:
            transfer_weights = Counter(sales_qty.get(period.key, {}))
            method, notes = "sales_qty", ["by_sales_qty"]
        allocate(
            "transfer_fee", period, dests.get("transfer_fee", ZERO), transfer_weights, method, notes
        )

        # 评价加速器
        ra_reasons = ["price_missing"] if ra.price_missing else []
        ra_notes = [f"basis:{ra.basis}"] + [f"price_missing:{i}" for i in ra.price_missing]
        ra_weights, ra_method = ra.weights, f"review_{ra.basis}"
        confirmed = sales_basis.get(pending_key("review_accelerator", period))
        ra_auto_available = False
        if confirmed is not None:
            # 财务确认过「改按销售额分」：这笔按报名商品当月销售额分（导师回复 44 第 5 条）。
            # 后来售价补上了也照确认算（FU-13 A：以人工为准），系统自己能分时只加提示
            ra_amount = dests.get("review_accelerator", ZERO)
            ra_auto_available = (
                not ra.price_missing
                and bool(ra_amount)
                and bool(largest_remainder(ra_amount, ra.weights))
            )
            ra_weights = {i: v for i, v in enrolled_sales.items() if v > 0}
            ra_method = "review_sales_confirmed"
        allocate(
            "review_accelerator",
            period,
            dests.get("review_accelerator", ZERO),
            ra_weights,
            ra_method,
            ra_notes,
            ra_reasons,
            confirmed=confirmed,
            auto_available=ra_auto_available,
        )

        if dests.get("discount_back"):
            store_item(
                "discount_back", period, dests["discount_back"], assign_status="not_applicable"
            )
        if dests.get("mcf_store"):
            # 没有订单号的多渠道配送费：店铺合计单列、待审（导师回复 44）
            store_item("mcf", period, dests["mcf_store"], assign_status="not_applicable")
        if unknown_rows := unknown.get(period.key):
            # 沿用期级 :unknown 的审核身份，逐行保留类型、方向和金额，包括完全相同的重复行。
            notes = sorted(
                f"{type_code(r.transaction_type, r.transaction_description, r.amount_type)} "
                f"{r.amount} USD"
                for r in unknown_rows
            )
            store_item(
                "unassigned_bill",
                period,
                sum((r.amount for r in unknown_rows), ZERO),
                suffix=":unknown",
                notes=notes,
                pending_units=len(unknown_rows),
                assign_status="pending",
            )

    # 4. 利润账：WFS 费用明细（不进对平）。有分摊子行的原行用子行；没有 ItemID 的进店铺合计
    children: dict[str, list[WfsLineIn]] = defaultdict(list)
    for line in inputs.settlement_wfs:
        if line.parent_id:
            children[line.parent_id].append(line)
    wfs_detail_total: Counter[str] = Counter()
    unallocated_wfs: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for line in inputs.settlement_wfs:
        if line.parent_id or line.fee_type in bill_types_not_other():
            continue
        column = (
            "disposal_loss_usd" if line.fee_type in disposal_types() else "other_wfs_service_usd"
        )
        wfs_detail_total[line.period_key] += line.amount_usd
        if line.fee_type in {"RC_InventoryDisposalFee", "Returned Item Disposal Fee"}:
            continue
        parts = children.get(line.id) or [line]
        for part in parts:
            if part.item_id:
                a = acc[(part.item_id, None)][line.period_key]
                a.amounts[column] += part.amount_usd
                a.active = True
            else:
                unallocated_wfs[line.period_key] += part.amount_usd
    for period in inputs.periods:
        if unallocated_wfs.get(period.key):
            store_item(
                "other_wfs_service",
                period,
                unallocated_wfs[period.key],
                notes=["not_in_reconcile"],
                assign_status="not_applicable",
            )

    # 5. 广告按实际业务日归期。只扣能定位商品、类型与 USD 金额的日报行。
    ad_totals: dict[str, dict[str, Decimal]] = defaultdict(dict)
    seen_days: dict[tuple[str, str], set[date]] = defaultdict(set)
    period_seen: dict[tuple[str, str], set[str]] = defaultdict(set)
    seen_items: dict[str, set[str]] = defaultdict(set)
    unresolved: Counter[str] = Counter()
    outside: dict[str, set[date]] = defaultdict(set)
    overlapping: set[date] = set()

    plan = inputs.fee_periods
    disputed: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))

    def owners(day: date, kind: str | None) -> set[str]:
        if plan is None:
            return {p.key for p in inputs.periods if _in_period(day, p)}
        if kind == "sem":
            return {plan.sem[day]} if day in plan.sem else set()
        return plan.offsite.get(day, set())

    def add_spend(day: date, item: str | None, kind: str | None, spend: Decimal | None) -> None:
        matches = owners(day, kind)
        if not matches:
            outside["sem" if kind == "sem" else "ads"].add(day)
            return
        if len(matches) > 1:
            if spend == ZERO:
                return
            overlapping.add(day)
            for key in matches.intersection(periods):
                unresolved[key] += 1
                if spend is not None:
                    disputed[key][f"{day}:{kind}"] += spend
            return
        period = periods[next(iter(matches))]
        item = (item or "").strip()
        if not item:
            unresolved[period.key] += 1
            return
        a = acc[(item, None)][period.key]
        a.active = True
        if kind is None or kind not in AD_GAPS or spend is None:
            unresolved[period.key] += 1
            return
        column = "sem_usd" if kind == "sem" else f"ad_{kind}_usd"
        a.amounts[column] += spend
        totals = ad_totals[period.key]
        totals[kind] = totals.get(kind, ZERO) + spend
        if kind == "sem":
            seen_days[(period.key, kind)].add(day)
        seen_items[item].add(kind)
        period_seen[period.key, item].add(kind)

    # 广告核对旁列，绝不写入商品花费、账单实扣或利润。跨期仍归待核。
    store_only: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for entry in inputs.ad_store_only:
        if entry.store_id != inputs.store_id:
            raise ValueError("ad store scope mismatch")
        matches = owners(entry.day, entry.channel)
        if len(matches) == 1:
            key = next(iter(matches))
            store_only[key][entry.channel] += entry.amount
            totals = ad_totals[key]
            totals[entry.channel] = totals.get(entry.channel, ZERO) + entry.amount
        elif matches:
            overlapping.add(entry.day)
            for key in matches.intersection(periods):
                disputed[key][f"{entry.day}:{entry.channel}"] += entry.amount
                unresolved[key] += 1
        else:
            outside["ads"].add(entry.day)

    for day, item, spend in inputs.sem:
        add_spend(day, item, "sem", spend)
    for day, ad_item, kind, ad_spend in inputs.ads or []:
        add_spend(day, ad_item, kind, ad_spend)

    # 站外日报是否收齐与费用能否归期独立。已发布零报表在重叠日仍能证明零消耗。
    for covered_day, channel in inputs.ad_covered:
        matched = owners(covered_day, channel)
        for period_key in matched.intersection(periods):
            seen_days[period_key, channel].add(covered_day)
    for issue_day, count in inputs.ad_issues.items():
        for issue_key in owners(issue_day, None).intersection(periods):
            unresolved[issue_key] += count
    complete_channels = {"sp", "sb", "sv"} if inputs.periods else set()
    covered_by_period: dict[str, set[str]] = defaultdict(set)
    missing_days: dict[str, list[str]] = {}
    for period in inputs.periods:
        days = (period.end - period.start).days + 1 if period.start and period.end else None
        if plan is None:
            missing_days[period.key] = [
                kind for kind in AD_GAPS if days != len(seen_days[(period.key, kind)])
            ]
        else:
            if plan.billing:
                billing = plan.billing
                missing_days[period.key] = sorted(billing.gaps.get(period.key, set()))
                if billing.pending[period.key]:
                    unresolved[period.key] += billing.pending[period.key]
                    complete_channels.clear()
            else:
                expected = {day for day, keys in plan.offsite.items() if period.key in keys}
                missing_days[period.key] = [
                    k
                    for k in ("sp", "sb", "sv")
                    if not expected or expected != seen_days[period.key, k]
                ]
            pending_sem = plan.sem_pending.get(period.key, [])
            if pending_sem or not seen_days[period.key, "sem"]:
                missing_days[period.key].append("sem")
            if pending_sem:
                unresolved[period.key] += len(pending_sem)
        complete_channels.difference_update(missing_days[period.key])
        # 有金额待核的渠道不能把未分到商品的部分显示成确认的零。
        pending_channels = {k.split(":")[-1] for k, value in disputed[period.key].items() if value}
        complete_channels.difference_update(pending_channels)
        for channel in ("sp", "sb", "sv"):
            if plan and plan.billing and plan.billing.pending[period.key]:
                continue
            if channel not in missing_days[period.key] and channel not in pending_channels:
                covered_by_period[period.key].add(channel)
                ad_totals[period.key].setdefault(channel, ZERO)

    # 独立费用只调整利润，不改变沃尔玛打款、销售占比或货本。
    offsite_total: Counter[str] = Counter()
    for pk, saved in inputs.offsite.items():
        for entry in saved["items"].values():
            value = Decimal(entry["parts"]["customPromotionFee"])
            key = _item_key(entry["item_id"], entry["msku"], entry["sku"])
            part = acc[key][pk]
            part.active = True
            part.offsite += value
            offsite_total[pk] += value
            for counts in (meta[key], period_meta[pk, key]):
                for field_name in ("msku", "sku"):
                    if not counts[field_name] and entry[field_name]:
                        counts[field_name][entry[field_name]] += 1

    # 6. 商品行
    gaps_base = [GAP_DISPOSAL_VALUE, GAP_PACKING, GAP_LAYER2]
    if any(missing_days.values()) or unresolved:
        gaps_base.append("ad_coverage_incomplete")
    gaps_base.extend(f"{source}_outside_periods" for source in outside)
    if non_usd:
        gaps_base.append(GAP_NON_USD)
    period_items: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rollup_meta: dict[str, list[dict[str, Any]]] = defaultdict(list)
    items: list[ItemOut] = []
    for key in sorted(acc, key=lambda k: (k[0] is None, k[0] or "", k[1] or "")):
        per = acc[key]
        if not any(a.active for a in per.values()):
            continue
        seen = seen_items.get(key[0] or "", set()) | complete_channels
        gaps = gaps_base + [gap for kind, gap in AD_GAPS.items() if kind not in seen]
        items.append(_item_out(key, per, periods, meta.get(key), sorted(gaps)))

        # 在整月归期、分摊完成后取单期结果，不能单独重跑某一期的分摊。
        for pk, part in sorted(per.items()):
            if not part.active or pk not in periods:
                continue
            known = period_seen[pk, key[0] or ""] | covered_by_period[pk]
            local_gaps = [GAP_DISPOSAL_VALUE, GAP_PACKING, GAP_LAYER2]
            local_gaps.extend(g for g in gaps_base if g.endswith("_outside_periods"))
            if non_usd.get(pk):
                local_gaps.append(GAP_NON_USD)
            if missing_days[pk] or unresolved.get(pk):
                local_gaps.append("ad_coverage_incomplete")
            local_gaps.extend(g for k, g in AD_GAPS.items() if k not in known)
            single = _item_out(
                key,
                {pk: part},
                periods,
                period_meta.get((pk, key), meta.get(key)),
                sorted(local_gaps),
            )
            # 保留各期元数据的票数和已投放渠道，单期更新后按相同规则合并。
            rollup_meta[pk].append(
                {
                    "offsite_usd": str(part.offsite),
                    "counts": {
                        k: list(v.items()) for k, v in period_meta.get((pk, key), {}).items()
                    },
                    "seen": sorted(period_seen[pk, key[0] or ""]),
                }
            )
            period_items[pk].append(
                {
                    "item_id": single.item_id,
                    "msku": single.msku,
                    **{
                        k: str(v) if isinstance(v, (date, Decimal)) else v
                        for k, v in single.values.items()
                    },
                }
            )

    # 7. 每期对平
    reconcile: list[ReconcileOut] = []
    for period in inputs.periods:
        dests = by_dest.get(period.key, Counter())
        bill = bill_total[period.key]
        order = order_total[period.key]
        allocated = allocated_total[period.key]
        store_columns = (
            dests.get("discount_back", ZERO)
            + dests.get("wfs_service_bill", ZERO)
            + dests.get("mcf_store", ZERO)
        )
        pending = pending_total[period.key]
        diff = bill - (order + allocated + store_columns + pending)
        if non_usd.get(period.key):
            # 有非美元账单行：这期不能算平（金额里没有它们）
            status = "reconcile_failed"
        elif abs(diff) > TOLERANCE:
            status = "reconcile_failed"
        elif pending_count[period.key]:
            status = "unassigned_pending"
        else:
            status = "ok"
        detail: dict[str, Any] = {
            "period_rollup_v1": {
                "meta": rollup_meta[period.key],
                "outside": sorted(outside),
                "covered": sorted(covered_by_period[period.key]),
                "rate": str(period.rate) if period.rate is not None else None,
                "sem_days": sorted(str(d) for d, k in plan.sem.items() if k == period.key)
                if plan
                else [],
                "ad_days": sorted(str(d) for d, keys in plan.offsite.items() if period.key in keys)
                if plan
                else [],
            },
            "period_items_v1": period_items[period.key],
            "period_dates": [
                d.isoformat() if d else None for d in (period.report_date, period.start, period.end)
            ],
            "store_profit": _store_profit(
                period,
                inputs.bill_rows.get(period.key, []),
                order_costs[period.key],
                bill,
                dests,
                status == "reconcile_failed",
                period.key in unknown_types,
                offsite_total[period.key],
            ),
            "offsite_v1": inputs.offsite.get(period.key),
            "pending_count": pending_count[period.key],
            "by_destination": {k: str(v) for k, v in sorted(dests.items())},
            # 沃尔玛实际打款额：另用于店铺实扣核验，不改变原商品对平（方案 §9 第 4 条，做法乙）
            "walmart_payable": None
            if period.walmart_payable is None
            else str(period.walmart_payable),
            "sem_spend": (
                str(ad_totals[period.key]["sem"]) if "sem" in ad_totals[period.key] else None
            ),
            "sem_refund_usd": str(sem_refunds[period.key]),
            "sem_bill_usd": str(sem_bill_charges[period.key]),
            "offsite_ad_bill_usd": str(dests.get("ad_diff", ZERO) - sem_bill_charges[period.key]),
            # 保留旧客户端读取的字段，两个名称指向同一笔账单金额。
            "onsite_ad_bill_usd": str(dests.get("ad_diff", ZERO) - sem_bill_charges[period.key]),
            "ad_spend_by_type": {k: str(v) for k, v in sorted(ad_totals[period.key].items())},
            "ad_period_coverage_gaps": missing_days[period.key],
            "ad_unresolved_rows": unresolved[period.key],
            "ads": (
                "pending_data"
                if not any(k != "sem" for k in ad_totals[period.key])
                else "partial"
                if any(k != "sem" for k in missing_days[period.key]) or unresolved[period.key]
                else "observed"
            ),
        }
        if period.key in store_only:
            detail["ad_store_only_usd"] = {
                k: str(v) for k, v in sorted(store_only[period.key].items())
            }
        if plan is not None:
            if plan.billing:
                billing = plan.billing
                detail["offsite_matched_cycles"] = billing.matched.get(period.key, [])
                detail["offsite_pending_debits"] = billing.pending[period.key]
                detail["offsite_unmatched_usd"] = {
                    kind: str(amount)
                    for kind, amount in billing.unmatched.get(period.key, {}).items()
                }
            detail["ad_ambiguous_usd"] = {
                k: str(v) for k, v in sorted(disputed[period.key].items())
            }
            detail["sem_corrected_dates"] = [
                day.isoformat() for day in sorted(plan.sem_corrected.get(period.key, []))
            ]
            detail["sem_pending_charges"] = [
                {"posted_date": day.isoformat(), "amount_usd": str(amount)}
                for day, amount in plan.sem_pending.get(period.key, [])
            ]
        if period.key in unknown_types:
            detail["unknown_types"] = unknown_types[period.key]
        if non_usd.get(period.key):
            detail["non_usd_rows"] = non_usd[period.key]
            detail["blocked"] = GAP_NON_USD
        inbound_detail = sum(
            (
                w.amount_usd
                for w in inputs.inbound_wfs
                if w.period_key == period.key and not w.parent_id
            ),
            ZERO,
        )
        reconcile.append(
            ReconcileOut(
                period.key,
                {
                    "bill_total_usd": bill,
                    "order_lines_usd": order,
                    "item_allocated_usd": allocated,
                    "store_items_usd": ZERO,
                    "store_columns_usd": store_columns,
                    "pending_usd": pending,
                    "diff_usd": diff,
                    "wfs_detail_vs_bill_usd": wfs_detail_total[period.key]
                    - dests.get("wfs_service_bill", ZERO),
                    "inbound_vs_bill_usd": inbound_detail - dests.get("inbound_diff", ZERO),
                    "ad_vs_bill_usd": dests.get("ad_diff", ZERO)
                    + sum(ad_totals[period.key].values(), ZERO),
                    "company_income_usd": dests.get("company_income", ZERO),
                    "status": status,
                    "detail": detail,
                },
            )
        )
    if overlapping:
        warnings.append(f"ads_overlapping_periods:{len(overlapping)}")
    for source, dates in sorted(outside.items()):
        warnings.append(f"{source}_outside_periods:{len(dates)}")
    return StoreMonthOut(items, store_items, reconcile, warnings)


def bill_types_not_other() -> frozenset[str]:
    from app.modules.settlement_profit.store_month.sources import NOT_OTHER_WFS

    return NOT_OTHER_WFS


def disposal_types() -> frozenset[str]:
    from app.modules.settlement_profit.store_month.sources import DISPOSAL_TYPES

    return DISPOSAL_TYPES


def _item_out(
    key: tuple[str | None, str | None],
    per: Mapping[str, _Acc],
    periods: Mapping[str, PeriodIn],
    meta: Mapping[str, Counter[str]] | None,
    gaps: list[str],
) -> ItemOut:
    values: dict[str, Any] = {column: ZERO for column in (*SIGNED_COLUMNS, *SPEND_COLUMNS)}
    quantity = ZERO
    cost = {
        "purchase_cny": ZERO,
        "head_cny": ZERO,
        "last_leg_cny": ZERO,
        "cost_total_cny": ZERO,
        "cost_total_usd": ZERO,
    }
    cost_seen = False
    incomplete = 0
    profit_usd = ZERO
    profit_cny: Decimal | None = ZERO
    rates: set[Decimal | None] = set()
    used = [periods[k] for k in per if k in periods and per[k].active]
    for period_key, a in per.items():
        if not a.active:
            continue
        period = periods.get(period_key)
        rate = period.rate if period else None
        rates.add(rate)
        quantity += a.quantity
        for column, value in a.amounts.items():
            values[column] = values.get(column, ZERO) + value
        for name in cost:
            cost[name] += getattr(a, name)
        cost_seen = cost_seen or a.cost_seen
        incomplete += a.incomplete
        signed = sum((a.amounts.get(c, ZERO) for c in SIGNED_COLUMNS), ZERO)
        spend = sum((a.amounts.get(c, ZERO) for c in SPEND_COLUMNS), ZERO)
        profit_usd += signed - spend - a.cost_total_usd + a.offsite
        if profit_cny is not None:
            profit_cny = (
                None
                if rate is None
                else profit_cny + (signed - spend + a.offsite) * rate - a.cost_total_cny
            )
    real_rates = {r for r in rates if r is not None}
    if None in rates or not real_rates:
        fx_status, fx_rate = "missing", None
    elif len(real_rates) > 1:
        fx_status, fx_rate = "mixed", None
    else:
        fx_status, fx_rate = "final", next(iter(real_rates))
    fx_month = None
    if fx_status == "final" and used:
        first = min(used, key=lambda p: p.report_date)
        fx_month = first.report_date.replace(day=1)
    flags = []
    if incomplete:
        flags.append("cost_incomplete")
    if key[0] is None:
        flags.append("unmatched_item")
    m = meta or {"sku": Counter(), "owner": Counter(), "msku": Counter()}
    starts = [p.start for p in used if p.start]
    ends = [p.end for p in used if p.end]
    values.update(
        {
            "quantity": quantity,
            "purchase_cny": cost["purchase_cny"] if cost_seen or cost["purchase_cny"] else None,
            "head_cny": cost["head_cny"] if cost_seen or cost["head_cny"] else None,
            "last_leg_cny": cost["last_leg_cny"] if cost_seen or cost["last_leg_cny"] else None,
            "cost_total_cny": cost["cost_total_cny"] if cost_seen else None,
            "cost_total_usd": cost["cost_total_usd"] if cost_seen else None,
            "cost_incomplete_lines": incomplete,
            "settlement_profit_usd": profit_usd,
            "settlement_profit_cny": profit_cny,
            "company_cost_cny": None,
            "net_profit_cny": None,
            "fx_status": fx_status,
            "fx_rate": fx_rate,
            "fx_month": fx_month,
            "packing_fee_usd": None,
            "period_start": min(starts) if starts else None,
            "period_end": max(ends) if ends else None,
            "sku": m["sku"].most_common(1)[0][0] if m["sku"] else None,
            "owner_id": m["owner"].most_common(1)[0][0] if m["owner"] else None,
            "data_gaps": gaps,
            "flags": flags,
        }
    )
    msku = key[1] if key[0] is None else (m["msku"].most_common(1)[0][0] if m["msku"] else None)
    return ItemOut(item_id=key[0], msku=msku, values=values)


def merge_period_items(
    periods: list[PeriodIn], details: Mapping[str, dict[str, Any]]
) -> list[ItemOut]:
    """只使用已选定的各期快照重建月行，不把其他期新到的数据带入本次更新。"""
    by_item = defaultdict(dict)
    meta = defaultdict(lambda: {"sku": Counter(), "msku": Counter(), "owner": Counter()})
    seen = defaultdict(set)
    covered = {"sp", "sb", "sv"}
    gaps = {GAP_DISPOSAL_VALUE, GAP_PACKING, GAP_LAYER2}
    saved_periods = {}
    for period in periods:
        pk = period.key
        detail = details[pk]
        rollup = detail["period_rollup_v1"]
        rate = rollup["rate"]
        saved_periods[pk] = replace(period, rate=None if rate is None else Decimal(rate))
        covered.intersection_update(rollup["covered"])
        gaps.update(f"{source}_outside_periods" for source in rollup["outside"])
        if detail.get("ad_period_coverage_gaps") or detail.get("ad_unresolved_rows"):
            gaps.add("ad_coverage_incomplete")
        if detail.get("non_usd_rows"):
            gaps.add(GAP_NON_USD)
        for row, info in zip(detail["period_items_v1"], rollup["meta"], strict=True):
            key = _item_key(row["item_id"], row["msku"], row["sku"])
            seen[key].update(info["seen"])
            for field_name, counts in info["counts"].items():
                meta[key][field_name].update(dict(counts))
            by_item[key][pk] = _Acc(
                active=True,
                amounts={c: Decimal(row[c]) for c in (*SIGNED_COLUMNS, *SPEND_COLUMNS)},
                offsite=Decimal(info.get("offsite_usd", "0")),
                quantity=Decimal(row["quantity"]),
                purchase_cny=Decimal(row["purchase_cny"] or 0),
                head_cny=Decimal(row["head_cny"] or 0),
                last_leg_cny=Decimal(row["last_leg_cny"] or 0),
                cost_total_cny=Decimal(row["cost_total_cny"] or 0),
                cost_total_usd=Decimal(row["cost_total_usd"] or 0),
                cost_seen=row["cost_total_usd"] is not None,
                incomplete=row["cost_incomplete_lines"],
            )
    items = []
    for key, parts in by_item.items():
        missing = {g for k, g in AD_GAPS.items() if k not in (covered | seen[key])}
        items.append(_item_out(key, parts, saved_periods, meta[key], sorted(gaps | missing)))
    return items
