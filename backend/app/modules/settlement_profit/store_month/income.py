"""收入展示版本。借助原账期快照做投影，不更新订单、已审金额或店铺实收。"""

from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from ..order_review.rules import BillRow, line_key_of
from ..transaction_types import categorize
from . import bill_types
from .compute import SIGNED_COLUMNS, SPEND_COLUMNS, StoreMonthOut, _item_key
from .display_sources import DisplayInputs
from .fee_parts import SNAPSHOT, ZERO, Parts, add, key
from .schemas import ProfitRow

VERSION = "income_v1"
OTHER = "other_income_usd"
SHIPPING = "shipping_usd"
SUBSIDY = "platform_subsidy_usd"
REWARD = "Walmart Sales Rewards"
REVENUE = "sales_revenue_usd"
NEW = (OTHER, SHIPPING, REVENUE, "net_profit_usd", "company_cost_usd")
SOURCES = {
    ("Adjustment", "Business initiated discrete partner credit"): SUBSIDY,
    ("Dispute Settlement", "Customer Return Reversal"): OTHER,
    ("Dispute Settlement", "Walmart Customer Care Refund Reversal"): OTHER,
    ("Adjustment", "Walmart Return Center Refund Reversal"): OTHER,
    ("Rewards", REWARD): OTHER,
}


def source(row: BillRow) -> tuple[str, str] | None:
    tx, desc, amount = (
        (x or "").strip()
        for x in (row.transaction_type, row.transaction_description, row.amount_type)
    )
    if tx == "Sale" and amount in ("Shipping", "Extra Discount"):
        return (SHIPPING if amount == "Shipping" else SUBSIDY, "Sale / " + amount)
    if (
        tx == "Adjustment"
        and "CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED" in desc.upper().replace("_", " ")
    ):
        return OTHER, desc
    col = SOURCES.get((tx, desc))
    return (col, desc) if col else None


def shares(total: Decimal, weights: dict[str, Decimal]) -> dict[str, Decimal]:
    positive = sorted((k, v) for k, v in weights.items() if v > 0)
    base = sum((v for _, v in positive), ZERO)
    result = {}
    left = total
    for i, (k, v) in enumerate(positive):
        amount = (
            left
            if i == len(positive) - 1
            else (total * v / base).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )
        if abs(amount) > abs(left):
            amount = left
        result[k] = amount
        left -= amount
    return result


def attach_income(inputs: DisplayInputs, out: StoreMonthOut) -> None:
    details = {r.period_key: r.values["detail"] for r in out.reconcile}
    if any(SNAPSHOT not in d for d in details.values()):
        return
    lines = {}
    sales: dict[str, Counter[str]] = defaultdict(Counter)
    order_products: dict[str, set[str]] = defaultdict(set)
    orders: dict[str, set[str]] = defaultdict(set)
    for line in inputs.order_lines:
        product = key(*_item_key(line.item_id, line.msku, line.sku))
        lines[line.line_key] = product
        order_products[line.line_key.rsplit("|", 2)[0]].add(product)
        orders[line.line_key.rpartition("|")[0]].add(product)
        sales[product][line.period_key] += line.amounts.get("sales_usd", ZERO)
    weights = {k: sum(v.values(), ZERO) for k, v in sales.items()}
    data: dict[str, dict[str, Parts]] = defaultdict(lambda: defaultdict(dict))
    pending: Counter[str] = Counter()
    has_sales = any(w > 0 for w in weights.values())
    rewards = ZERO
    for period, rows in inputs.bill_rows.items():
        for row in rows:
            match = source(row)
            if not match or not row.amount:
                continue
            col, label = match
            order = (row.customer_order_no or "").strip() or (row.purchase_order_no or "").strip()
            no = (
                (row.customer_order_line_no or "").strip()
                or (row.purchase_order_line_no or "").strip()
                or "1"
            )
            gtin = (row.partner_gtin or "").strip()
            identity = line_key_of(inputs.store_id, period, order, no, gtin)
            product = lines.get(identity) if order else None
            if order and not gtin and not product:
                candidates = orders.get(identity.rpartition("|")[0], set())
                if len(candidates) == 1:
                    product = next(iter(candidates))
            category = categorize(
                row.transaction_type, row.transaction_description, row.amount_type
            )
            if (
                category == "store"
                and order
                and not (row.customer_order_line_no or row.purchase_order_line_no)
            ):
                candidates = order_products.get(identity.rsplit("|", 2)[0], set())
                product = next(iter(candidates)) if len(candidates) == 1 and not gtin else None
            if row.currency_code != "USD":
                pending[period] += 1
                continue
            if category == "refund" and order:
                if not product:
                    return
                add(data[period][product], "from_refund", label, row.amount)
                continue
            if (category != "store" and order) or bill_types.destination(
                row.transaction_description
            ) != "unassigned":
                pending[period] += 1
                continue
            if label == REWARD and has_sales:
                rewards += row.amount
            elif label != REWARD and product and product in details[period][SNAPSHOT]:
                add(data[period][product], col, label, row.amount)
            else:
                pending[period] += 1
                continue
    # 先按整月商品分，再在该商品有销售的各期拆回，月、期金额一致。
    if rewards:
        for product, amount in shares(rewards, weights).items():
            for period, value in shares(amount, sales[product]).items():
                if value:
                    add(data[period][product], OTHER, REWARD, value)
    rate = inputs.bill_rate
    for period, detail in details.items():
        detail[VERSION] = {
            "month": inputs.bill_month.isoformat(),
            "source": "fx_rates.my_rate",
            "rate": str(rate) if rate and rate > 0 else None,
            "pending": pending[period],
            "items": {
                k: {c: {n: str(v) for n, v in labels.items()} for c, labels in parts.items()}
                for k, parts in data[period].items()
            },
        }


def merge(details: list[dict[str, Any]]) -> tuple[str | None, dict[str, Parts], int] | None:
    if not details or any(VERSION not in d or SNAPSHOT not in d for d in details):
        return None
    versions = [d[VERSION] for d in details]
    if len({(v["month"], v["rate"]) for v in versions}) != 1:
        return None
    groups: dict[str, Parts] = {}
    for v in versions:
        for product, parts in v["items"].items():
            for col, entries in parts.items():
                for name, amount in entries.items():
                    add(groups.setdefault(product, {}), col, name, Decimal(amount))
    return versions[0]["rate"], groups, sum(v["pending"] for v in versions)


def money(value: Decimal) -> str:
    return format(value, ".4f")


def project(row: ProfitRow, snapshot: tuple[str | None, dict[str, Parts], int] | None) -> None:
    row.profit_margin = row.net_profit_margin = None
    row.income_status = "legacy"
    row.company_cost_usd = row.company_cost_cny = money(ZERO)
    row.net_profit_usd = row.settlement_profit_usd
    row.net_profit_cny = row.settlement_profit_cny
    if snapshot is None or row.fee_parts is None:
        return
    rate, groups, _ = snapshot
    parts = groups.get(key(row.item_id, row.msku), {})
    row.display_fx_rate = rate
    row.income_status = "current"
    for col in (OTHER, SHIPPING, SUBSIDY):
        entries = row.fee_parts.setdefault(col, {})
        for label, value in parts.get(col, {}).items():
            entries[label] = money(Decimal(entries.get(label, "0")) + value)
    for label, value in parts.get("from_refund", {}).items():
        refunds = row.fee_parts.setdefault("refund_usd", {})
        left = Decimal(refunds.get(label, "0")) - value
        if left:
            refunds[label] = money(left)
        else:
            refunds.pop(label, None)
        row.refund_usd = money(Decimal(row.refund_usd) - value)
        other = row.fee_parts[OTHER]
        other[label] = money(Decimal(other.get(label, "0")) + value)
    for col in (OTHER, SHIPPING, SUBSIDY):
        setattr(row, col, money(sum(map(Decimal, row.fee_parts[col].values()), ZERO)))
    components = {
        "销售额": row.sales_usd,
        "促销折扣": row.promotion_usd,
        "买家运费": row.shipping_usd or "0",
        "平台补贴": row.platform_subsidy_usd or "0",
        "其他收入": row.other_income_usd or "0",
    }
    row.fee_parts[REVENUE] = components
    revenue = sum(map(Decimal, components.values()), ZERO)
    row.sales_revenue_usd = money(revenue)
    if revenue and row.settlement_profit_usd is not None:
        row.profit_margin = row.net_profit_margin = format(
            Decimal(row.settlement_profit_usd) / revenue, ".10f"
        )


def profit_parts(row: ProfitRow, promotion: Decimal = ZERO) -> dict[str, dict[str, str]]:
    """仅读取拆列前原始收支，明细与原利润核对不平时不展示构成。"""
    original = {c: Decimal(getattr(row, c)) for c in SIGNED_COLUMNS}
    original["offsite"] = -sum(
        (Decimal(getattr(row, c)) for c in SPEND_COLUMNS if c != "sem_usd"), ZERO
    )
    original["sem_usd"] = -Decimal(row.sem_usd)
    original["customPromotionFee"] = promotion
    result = {}
    for currency, rate, amount, cost in (
        ("usd", "1", row.settlement_profit_usd, row.cost_total_usd),
        ("cny", row.fx_rate, row.settlement_profit_cny, row.cost_total_cny),
    ):
        if not rate or amount is None:
            continue
        items = {name: money(value * Decimal(rate)) for name, value in original.items() if value}
        if sample := Decimal(getattr(row, "sample_fee_" + currency)):
            items["sample_fee_usd"] = money(sample)
        if cost and Decimal(cost):
            items["cost"] = money(-Decimal(cost))
        if sum(map(Decimal, items.values()), ZERO) == Decimal(amount):
            result["settlement_profit_" + currency] = items
    return result
