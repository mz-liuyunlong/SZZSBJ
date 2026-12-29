"""同一计算批次的列拆分。只保存原列的组成，不改变入账金额、货本或审核数据。"""

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from ..order_review.rules import group_order_rows, line_key_of
from ..transaction_types import categorize
from .compute import StoreMonthOut, _item_key, bill_types_not_other
from .display_sources import DisplayInputs
from .schemas import ProfitRow

SNAPSHOT = "fee_parts_v1"
ZERO = Decimal(0)
TAX = "tax_withheld_usd"
ORDER_PARTS = ("promotion_usd", "commission_usd", "refund_usd", "return_fee_usd", TAX)
ORIGINAL = (*ORDER_PARTS, "other_wfs_service_usd")
SUBSIDY = "platform_subsidy_usd"
CHANGED = (*ORIGINAL, "disposal_loss_usd", SUBSIDY)
type Parts = dict[str, dict[str, Decimal]]


def key(item: str | None, msku: str | None) -> str:
    return "i:" + item if item else "m:" + (msku or "")


def add(parts: Parts, col: str, label: str, value: Decimal) -> None:
    bucket = parts.setdefault(col, {})
    bucket[label] = bucket.get(label, ZERO) + value


def _total(parts: Parts, col: str) -> Decimal:
    return sum(parts.get(col, {}).values(), ZERO)


def attach(inputs: DisplayInputs, out: StoreMonthOut) -> None:
    """逐订单核对，无法还原时不发布该期拆分。单期重算不更新其他期。"""
    data: dict[str, dict[str, Parts]] = defaultdict(lambda: defaultdict(dict))
    invalid: set[str] = set()
    lines = {}
    for line in inputs.order_lines:
        if line.line_key in lines:
            invalid.add(line.period_key)
        lines[line.line_key] = line
    seen = set()
    for period, rows in inputs.bill_rows.items():
        for group in group_order_rows(rows):
            identity = line_key_of(
                inputs.store_id, period, group.order_no, group.line_no, group.gtin
            )
            line = lines.get(identity)
            raw: Parts = {}
            for r in group.rows:
                if r.currency_code != "USD":
                    invalid.add(period)
                    continue
                category = categorize(r.transaction_type, r.transaction_description, r.amount_type)
                if category + "_usd" not in ORDER_PARTS:
                    continue
                label = (r.transaction_type or "").strip() + " / " + (r.amount_type or "").strip()
                if category == "tax_withheld":
                    label = (
                        "平台扣税"
                        if (r.amount_type or "").strip().endswith(" withheld")
                        else "买家支付税费"
                    )
                if category == "return_fee" or (
                    category == "refund" and r.transaction_type != "Refund"
                ):
                    label = (r.transaction_description or "").strip() or label
                add(raw, category + "_usd", label, r.amount)
            if not raw:
                continue
            if (
                not line
                or line.period_key != period
                or identity in seen
                or any(_total(raw, col) != line.amounts.get(col, ZERO) for col in ORDER_PARTS)
            ):
                invalid.add(period)
                continue
            seen.add(identity)
            product = key(*_item_key(line.item_id, line.msku, line.sku))
            for col, components in raw.items():
                for label, value in components.items():
                    add(data[period][product], col, label, value)
    for line in inputs.order_lines:
        if line.line_key not in seen and any(line.amounts.get(c) for c in ORDER_PARTS):
            invalid.add(line.period_key)

    children = defaultdict(list)
    for part in inputs.settlement_wfs:
        if part.parent_id:
            children[part.parent_id].append(part)
    roots = {line.id for line in inputs.settlement_wfs if not line.parent_id}
    for orphan in children.keys() - roots:
        invalid.update(child.period_key for child in children[orphan])
    for root in inputs.settlement_wfs:
        if (
            root.parent_id
            or root.fee_type in bill_types_not_other()
            or root.fee_type
            in {"InventoryDisposalOrder", "RC_InventoryDisposalFee", "Returned Item Disposal Fee"}
        ):
            continue
        parts = children.get(root.id) or [root]
        if sum((p.amount_usd for p in parts), ZERO) != root.amount_usd:
            invalid.add(root.period_key)
        for part in parts:
            if part.period_key != root.period_key or part.fee_type != root.fee_type:
                invalid.update((root.period_key, part.period_key))
            if part.item_id:
                add(
                    data[root.period_key][key(part.item_id, None)],
                    "other_wfs_service_usd",
                    root.fee_type,
                    part.amount_usd,
                )

    for rec in out.reconcile:
        period = rec.period_key
        detail = rec.values["detail"]
        if period in invalid:
            continue
        groups = data[period]
        saved = {}
        for row in detail["period_items_v1"]:
            product = key(row["item_id"], row["msku"])
            parts = groups.get(product, {})
            if any(_total(parts, c) != Decimal(row[c]) for c in ORIGINAL):
                break
            saved[product] = {
                col: {label: format(amount, "f") for label, amount in values.items()}
                for col, values in parts.items()
            }
        else:
            if groups.keys() <= saved.keys():
                detail[SNAPSHOT] = saved


def merge(details: Iterable[dict[str, Any]]) -> dict[str, Parts] | None:
    """整月只能组合相同版本。缺旧期快照时整店沿用原列。"""
    merged: dict[str, Parts] = {}
    for detail in details:
        payload = detail.get(SNAPSHOT)
        if not isinstance(payload, dict):
            return None
        try:
            for product, parts in payload.items():
                dest = merged.setdefault(product, {})
                for col, entries in parts.items():
                    if col not in ORIGINAL:
                        return None
                    for label, amount in entries.items():
                        number = Decimal(amount)
                        if not number.is_finite():
                            return None
                        add(dest, col, label, number)
        except (AttributeError, InvalidOperation, TypeError, ValueError):
            return None
    return merged


def project(row: ProfitRow, groups: dict[str, Parts] | None) -> None:
    """只更新响应副本。核对旧明细与商品金额后，按唯一去向重新归列。"""
    parts = groups.get(key(row.item_id, row.msku)) if groups else None
    # 早期快照没有拆税，保留已入账的税额，不影响其他费用的展示。
    if parts is not None and _total(parts, TAX) != Decimal(row.tax_withheld_usd):
        parts = {**parts, TAX: {"原账单税额（未拆分）": Decimal(row.tax_withheld_usd)}}
    if parts is None or any(_total(parts, c) != Decimal(getattr(row, c)) for c in ORIGINAL):
        return
    result: Parts = {}
    add(result, "disposal_loss_usd", "InventoryDisposalOrder", Decimal(row.disposal_loss_usd))
    for col, entries in parts.items():
        for label, amount in entries.items():
            dest = col
            if col == "other_wfs_service_usd":
                dest = {
                    "InventoryRemovalOrder": "disposal_loss_usd",
                    "ReturnProcessingFee": "return_fee_usd",
                }.get(label, col)
            elif col in {"commission_usd", "promotion_usd"} and label.startswith("Refund / "):
                dest = "refund_usd"
            elif col == "promotion_usd" and label != "Sale / Promo Code":
                if label not in {"Sale / Extra Savings", "Sale / Total Walmart Funded Savings"}:
                    return
                dest = SUBSIDY
            add(result, dest, label, amount)

    before = sum(Decimal(getattr(row, c)) for c in CHANGED if c != SUBSIDY)
    if before != sum(_total(result, c) for c in CHANGED):
        return
    for col in CHANGED:
        setattr(row, col, format(_total(result, col), ".4f"))
    row.fee_parts = {
        col: {name: format(amount, ".4f") for name, amount in values.items() if amount}
        for col, values in result.items()
    }
