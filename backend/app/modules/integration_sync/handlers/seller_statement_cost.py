"""把海外仓已完成的销售出库流水匹配到同一张出库单的商品，不写国内仓快照。"""

from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from app.modules.integration_sync.handlers.lingxing_fin_sync_base import (
    SHANGHAI,
    decimal_or_none,
    lx_datetime,
)
from app.modules.settlement_profit.order_review.rules import OUTBOUND_SHIPPED_STATUSES

type Row = dict[str, Any]
type Window = tuple[str, date, date]
type Index = dict[tuple[str, str], list[Row]]

# 不采集操作员、备注等与订单成本无关的字段。
FIELDS = (
    "statement_id",
    "wid",
    "order_sn",
    "sku",
    "sub_type",
    "sub_type_text",
    "opt_time",
    "product_total",
    "single_cg_price",
    "head_stock_price",
    "product_amounts",
    "head_stock_cost",
    "fee_cost",
    "stock_cost",
)


def clean(value: object) -> str:
    return str(value).strip() if value is not None else ""


def window(order: Row, today: date) -> Window | None:
    raw = order["raw_row"]
    if (
        clean(raw.get("warehouse_type")) != "3"
        or order["order_status"] not in OUTBOUND_SHIPPED_STATUSES
    ):
        return None
    wid = clean(raw.get("wid"))
    # 操作时间以仓库实际扣库存为准，不能按结算日查。
    when = lx_datetime(raw.get("stock_delivered_at")) or order["outbound_at"]
    if not when or not wid.isdecimal() or not order["items"]:
        return None
    day = when.astimezone(SHANGHAI).date()
    start = day - timedelta(days=day.weekday())
    end = min(start + timedelta(days=7), today + timedelta(days=1))
    return (wid, start, end) if day < end else None


def index_statements(rows: list[Row]) -> Index:
    result: Index = defaultdict(list)
    for row in rows:
        if clean(row.get("sub_type")) != "3801" and not (
            not clean(row.get("sub_type"))
            and clean(row.get("sub_type_text")) == "FBM出库-销售出库单"
        ):
            continue
        result[clean(row.get("order_sn")), clean(row.get("sku"))].append(row)
    return result


def attach(order: Row, wid: str, index: Index) -> None:
    """同一 SKU 的明细先合计件数再核对。不能把一份流水重复分给多个销售商品。"""
    by_sku: dict[str, list[Row]] = defaultdict(list)
    for item in order["items"]:
        sku = clean(item.get("sku"))
        if sku:
            by_sku[sku].append(item)
    for sku, items in by_sku.items():
        entries = index.get((order["outbound_order_no"], sku), [])
        if not entries or len({clean(i.get("seller_sku")) for i in items}) != 1:
            continue
        counts = [decimal_or_none(i.get("count")) for i in items]
        units = [decimal_or_none(r.get("product_total")) for r in entries]
        if any(q is None or q <= 0 for q in counts) or any(q is None or q >= 0 for q in units):
            continue
        qty = sum(q for q in counts if q is not None)
        if qty != -sum(q for q in units if q is not None):
            continue
        cost: Row = {
            "wid": wid,
            "sku": sku,
            "currency_code": "CNY",
            "statement_ids": sorted(clean(r["statement_id"]) for r in entries),
        }
        for key in ("single_cg_price", "head_stock_price"):
            prices = [decimal_or_none(r.get(key)) for r in entries]
            if any(p is None or p < 0 for p in prices):
                continue
            amount = sum(
                -q * p
                for q, p in zip(units, prices, strict=True)
                if q is not None and p is not None
            )
            cost[key] = format((amount / qty).normalize(), "f")
        for item in items:
            item["seller_statement"] = cost
