"""Fail closed when a cost-only replay would change booked non-cost facts.

This module owns no commit. Its caller must roll back the entire work item on
any mismatch. Local SKU membership may change; platform transaction keys may not.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

Row = Mapping[str, Any]
ERROR = "BASE_LINKAGE_RECONCILIATION_FAILED"
DAILY_KEYS = ("source_account_ref", "business_date_la", "store_id", "item_id", "msku")
PROTECTED = (
    "gross_sales_qty",
    "gross_order_count",
    "gross_sales_amount",
    "sample_order_count",
    "sample_qty",
    "sample_amount",
    "cost_quantity",
    "sales_qty",
    "order_count",
    "sales_amount",
    "sales_amount_excluding_sample",
    "sales_currency_code",
    "return_qty",
    "refund_amount",
    "refund_currency_code",
    "ad_spend_amount",
    "sem_ad_spend_amount",
    "ad_spend_currency_code",
    "purchase_cost_actual_total_usd",
    "first_leg_cost_actual_total_usd",
    "storage_fee_actual_total_amount",
    "wfs_fee_actual_total_amount",
)
ROLLUP_AMOUNTS = (
    "sales_qty",
    "order_count",
    "sales_amount",
    "return_qty",
    "refund_amount",
    "ad_spend_amount",
    "sem_ad_spend_amount",
    "commission_fee_amount",
    "wfs_fee_total_amount",
    "wfs_low_price_surcharge_amount",
    "purchase_cost_total_usd",
    "first_leg_cost_total_usd",
    "storage_fee_total_amount",
)


def _daily_map(rows: Sequence[Row]) -> dict[tuple[object, ...], Row]:
    result = {}
    for row in rows:
        key = tuple(row[name] for name in DAILY_KEYS)
        if key in result or any(value is None or value == "" for value in key):
            raise ValueError(ERROR)
        result[key] = row
    return result


def assert_protected_daily(before: Sequence[Row], after: Sequence[Row]) -> None:
    """No offsetting differences, duplicate keys, null-to-zero, or silent row loss."""
    old = _daily_map(before)
    new = _daily_map(after)
    if old.keys() != new.keys():
        raise ValueError(ERROR)
    for key, row in old.items():
        if any(name not in row or name not in new[key] for name in PROTECTED):
            raise ValueError(ERROR)
        if any(row[name] != new[key][name] for name in PROTECTED):
            raise ValueError(ERROR)


def _amount(value: object) -> Decimal:
    if value is None:
        return Decimal(0)
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError(ERROR)
    return result


def assert_profit_rollup(daily: Sequence[Row], order: Sequence[Row]) -> None:
    """Verify all additive operating amounts per current SKU, not just grand totals."""
    grouped = defaultdict(list)
    for row in _daily_map(daily).values():
        sku = row.get("local_sku") or row["item_id"]
        grouped[(row["source_account_ref"], row["business_date_la"], sku)].append(row)
    published = {}
    for row in order:
        key = (row["source_account_ref"], row["business_date_la"], row["local_sku"])
        if key in published:
            raise ValueError(ERROR)
        published[key] = row
    if grouped.keys() != published.keys():
        raise ValueError(ERROR)
    for key, rows in grouped.items():
        target = published[key]
        for name in ROLLUP_AMOUNTS:
            expected = sum((_amount(row[name]) for row in rows), Decimal(0))
            if target[name] is None or _amount(target[name]) != expected:
                raise ValueError(ERROR)
        profits = [row["gross_profit_amount"] for row in rows]
        if any(value is None for value in profits):
            if target["gross_profit_amount"] is not None:
                raise ValueError(ERROR)
        elif target["gross_profit_amount"] is None or _amount(target["gross_profit_amount"]) != sum(
            (_amount(value) for value in profits), Decimal(0)
        ):
            raise ValueError(ERROR)


def check_wfs(before, after, rates):
    from decimal import ROUND_HALF_UP

    from app.modules.warehouse_wfs.operating_rates import confirmed_nonstandard
    from app.modules.warehouse_wfs.order_surcharge import checked_extra, uses_daily_average

    old = _daily_map(before)
    tag = "wfs_anomaly_period"
    precision = Decimal("0.0001")
    for key, row in _daily_map(after).items():
        ident = (key[2], key[3], key[4].strip())
        was = old[key].get("wfs_fee_source") == tag
        now = row.get("wfs_fee_source") == tag
        if was and ident not in rates:
            raise ValueError(ERROR)
        rate = rates.get(ident)
        if now != (rate is not None):
            raise ValueError(ERROR)
        if not now:
            if not was:
                continue
            rate = row["wfs_fee_expected_unit_amount"]
            if row["wfs_fee_source"] != "product_management" or rate is None or rate <= 0:
                raise ValueError(ERROR)
        qty = row["cost_quantity"]
        extra = row["wfs_low_price_surcharge_amount"]
        if qty is None or qty < 0 or extra is None or extra < 0:
            raise ValueError(ERROR)
        expected_extra = checked_extra(row)
        if expected_extra is None:
            # Legacy rows can retain a verified booked amount, never derive a new daily average.
            expected_extra = old[key].get("wfs_low_price_surcharge_amount")
            if expected_extra is None or expected_extra > (row["sales_qty"] or 0):
                raise ValueError(ERROR)
        if now and confirmed_nonstandard(rates, ident) and not uses_daily_average(row):
            expected_extra = Decimal(0)
        if extra != expected_extra:
            raise ValueError(ERROR)
        total = rate * qty + extra
        unit = total / qty if qty else rate
        if (
            row["wfs_fee_currency_code"] != "USD"
            or row["wfs_fee_total_amount"] != total.quantize(precision, ROUND_HALF_UP)
            or row["wfs_fee_unit_amount"] != unit.quantize(precision, ROUND_HALF_UP)
        ):
            raise ValueError(ERROR)
