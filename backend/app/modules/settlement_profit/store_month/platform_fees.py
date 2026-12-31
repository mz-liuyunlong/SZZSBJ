"""其他平台费用的账期快照。与原始结算、审核和广告明细隔离。"""

from collections import Counter, defaultdict
from decimal import Decimal
from itertools import groupby
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.data_pages.models import WalmartListingDimension as Listing

from . import platform_sources
from .compute import StoreMonthOut, _item_key
from .display_sources import DisplayInputs
from .fee_parts import ZERO, key
from .income import money, shares
from .sources import SOURCE_REF

VERSION = "platform_fees_v1"
COLUMN = "other_platform_fees_usd"
PROMO = "customPromotionFee"
PACK = "packingFee"


def _packing_usd(amounts: list[Decimal], rate: Decimal) -> list[Decimal]:
    """同一张单的打包费均为扣款。尾差归最后有原币金额的商品，不生成反向收入。"""
    left = Decimal(money(sum(amounts, ZERO) / rate))
    last = max((i for i, v in enumerate(amounts) if v), default=-1)
    result = []
    for i, value in enumerate(amounts):
        part = left if i == last else max(left, Decimal(money(value / rate)))
        result.append(part)
        left -= part
    return result


def attach_platform(
    session: Session,
    inputs: DisplayInputs,
    out: StoreMonthOut,
    *,
    promotion_only: bool = False,
    booked: dict | None = None,
) -> None:
    dates = inputs.settlement_days
    data: dict[str, dict[str, Any]] = {
        r.period_key: {"items": {}, "issues": [], "sources": []} for r in out.reconcile
    }
    days = {d for d, p in dates.items() if len(p) == 1 and p <= data.keys()}

    def issue(pk: str, code: str) -> None:
        if code not in data[pk]["issues"]:
            data[pk]["issues"].append(code)

    for pk in data:
        if not any(pk in dates[d] for d in days) or any(
            pk in v and len(v) > 1 for v in dates.values()
        ):
            issue(pk, "period")
    for w in inputs.settlement_wfs:
        if w.fee_type == "InventoryDisposalOrder" and w.period_key in data:
            issue(w.period_key, "disposal")
    promos, missing = (
        platform_sources.promotions(session, inputs.store_id, days)
        if booked is None
        else ([], set())
    )
    packs, unchecked = (
        ([], set()) if promotion_only else platform_sources.packing(session, inputs.store_id, days)
    )
    for d in sorted(missing):
        issue(next(iter(dates[d])), "promotion")
    for d in sorted(unchecked):
        issue(next(iter(dates[d])), "packing")

    products: dict[str, tuple] = {}
    by_msku: dict[str, set[str]] = defaultdict(set)
    by_order: dict[str, set[str]] = defaultdict(set)
    by_pair: dict[tuple[str, str], set[str]] = defaultdict(set)
    sales: dict[str, Counter[str]] = defaultdict(Counter)
    for line in inputs.order_lines:
        msku = (line.msku or "").strip()
        product = key(*_item_key(line.item_id, line.msku, line.sku))
        products[product] = (line.item_id, msku, line.sku)
        if msku:
            by_msku[msku].add(product)
        fields = line.line_key.rsplit("|", 2)[0].split("|", 2)
        if len(fields) == 3 and fields[2]:
            by_order[fields[2]].add(product)
            by_pair[fields[2], msku].add(product)
        sales[product][line.period_key] += line.amounts.get("sales_usd", ZERO)
    wanted = {p[2] for p in promos if p[1]} | {p[1] for p in packs}
    unmatched = wanted - set(by_msku) - {""}
    if unmatched:
        for item, m, sku in session.execute(
            select(Listing.item_id, Listing.msku, Listing.local_sku).where(
                Listing.source_account_ref == SOURCE_REF,
                Listing.store_id == inputs.store_id,
                Listing.msku.in_(unmatched),
            )
        ):
            product = key(item, m)
            products[product] = (item, m, sku)
            by_msku[m].add(product)

    def resolve(order: str, m: str, sku: str | None) -> str | None:
        if order and order in by_order:
            choices = by_pair[order, m] if m else by_order[order]
        elif m:
            choices = by_msku[m]
            if not choices:
                product = key(None, m)
                products[product] = (None, m, sku)
                return product
        else:
            return None
        return next(iter(choices)) if len(choices) == 1 else None

    def add(pk: str, product: str, label: str, amount: Decimal) -> None:
        if not amount:
            return
        item, m, sku = products[product]
        details = data[pk]["items"].setdefault(
            product, {"item_id": item, "msku": m, "sku": sku, "parts": {}}
        )
        parts = details["parts"]
        parts[label] = money(Decimal(parts.get(label, "0")) + amount)

    weights = {k: sum(v.values(), ZERO) for k, v in sales.items()}
    has_sales = any(w > 0 for w in weights.values())
    unassigned = ZERO
    for day, order, m, sku, value, uid in promos:
        pk = next(iter(dates[day]))
        data[pk]["sources"].append([PROMO, uid, money(value), day.isoformat(), order, m])
        if order:
            match = resolve(order, m, sku)
            if match:
                add(pk, match, PROMO, value)
                data[pk]["items"][match].setdefault("trace", []).append(
                    {
                        "order": order,
                        "msku": m,
                        "day": day.isoformat(),
                        "usd": money(value),
                        "captured": getattr(promos, "captured", {}).get(uid, ""),
                    }
                )
            else:
                issue(pk, "match")
        else:
            if has_sales:
                unassigned += value
            else:
                issue(pk, "sales")
    # 整月只分一次，避免多笔小额逐笔舍入都落在末款。
    if unassigned:
        for product, portion in shares(unassigned, weights).items():
            for period, part in shares(portion, sales[product]).items():
                add(period, product, PROMO, part)
                if part:
                    data[period]["items"][product].setdefault("trace", []).append(
                        {
                            "order": "",
                            "msku": products[product][1] or "",
                            "day": "",
                            "usd": money(part),
                            "captured": "",
                        }
                    )

    for (day, currency, code), shipment in groupby(packs, key=lambda p: (p[0], p[4], p[5])):
        pk = next(iter(dates[day]))
        rate = inputs.bill_rate if currency == "CNY" else Decimal(1)
        rows = [(resolve("", m, sku), m, value) for _, m, sku, value, _, _ in shipment]
        if not rate or rate <= 0 or any(not product for product, _, _ in rows):
            issue(pk, "packing")
            continue
        # 原币先按数量分摊，折美元后的四位尾差同样由最后一款承接。
        portions = _packing_usd([v for _, _, v in rows], rate)
        for (product, m, value), portion in zip(rows, portions, strict=True):
            assert product is not None
            data[pk]["sources"].append([PACK, code, m, currency, money(value)])
            add(pk, product, PACK, portion)
    for rec in out.reconcile:
        payload = data[rec.period_key]
        if booked is not None:
            saved = booked.get(rec.period_key)
            if saved is None:
                issue(rec.period_key, "legacy")
            else:
                for code in saved["issues"]:
                    issue(rec.period_key, code)
                for product, entry in saved["items"].items():
                    target = payload["items"].setdefault(product, {**entry, "parts": {}})
                    target["parts"].update(entry["parts"])
                    target["trace"] = entry.get("trace", [])
        payload["issues"].sort()
        payload["sources"].sort()
        rec.values["detail"][VERSION] = payload


def merge(details: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not details or any(VERSION not in d for d in details):
        return None
    items: dict[str, Any] = {}
    issues = set()
    for d in details:
        snapshot = d[VERSION]
        issues.update(snapshot["issues"])
        for product, item in snapshot["items"].items():
            merged = items.setdefault(product, {**item, "parts": {}, "trace": []})
            merged["trace"].extend(item.get("trace", []))
            for label, value in item["parts"].items():
                parts = merged["parts"]
                parts[label] = money(Decimal(parts.get(label, "0")) + Decimal(value))
    return {"items": items, "issues": sorted(issues)}
