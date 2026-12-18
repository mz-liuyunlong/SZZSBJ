"""Read model contract for complete Walmart storage-fee reports from the gateway."""

from __future__ import annotations

import calendar
import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_BYTES = 32 * 1024 * 1024
SOURCE = "verified_walmart_storage_fee_monthly"
FIELDS = (
    "gtin",
    "sku",
    "item_id",
    "item_name",
    "length_in",
    "width_in",
    "height_in",
    "weight_lb",
    "standard_daily_fee",
    "peak_daily_fee",
    "long_term_366_450_daily_fee",
    "long_term_450_plus_daily_fee",
    "standard_avg_units",
    "peak_avg_units",
    "long_term_366_450_avg_units",
    "long_term_450_plus_avg_units",
    "days_in_period",
    "final_storage_fee",
    "original_amount",
    "discount_savings",
)
META = ("row_id", "store", "month", "period_start", "period_end")
REQUIRED_NUMERIC = {"days_in_period", "final_storage_fee", "original_amount", "discount_savings"}


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("INVALID_STORAGE_SNAPSHOT")


def _period(month: str) -> tuple[str, str, int]:
    _require(isinstance(month, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}", month) is not None)
    start = date.fromisoformat(month + "-01")
    days = calendar.monthrange(start.year, start.month)[1]
    return start.isoformat(), start.replace(day=days).isoformat(), days


def validate_snapshot(data: Any) -> dict[str, Any]:
    _require(
        isinstance(data, dict) and set(data) == {"rows", "reports", "rejected", "stores", "source"}
    )
    _require(data["source"] == SOURCE)
    _require(all(isinstance(data[k], list) for k in ("rows", "reports", "rejected", "stores")))
    stores = data["stores"]
    _require(
        all(
            isinstance(x, str) and re.fullmatch(r"(?:CN|HK)[0-9]{4}", x) is not None for x in stores
        )
    )
    _require(len(stores) == len(set(stores)))
    store_set = set(stores)
    coverage: dict[tuple[str, str], int] = {}
    for report in data["reports"]:
        _require(isinstance(report, dict) and set(report) == {"store", "month", "rows"})
        store, month, count = report["store"], report["month"], report["rows"]
        _period(month)
        _require(
            isinstance(store, str) and store in store_set and type(count) is int and count >= 0
        )
        _require((store, month) not in coverage)
        coverage[(store, month)] = count
    seen_rejected = set()
    for report in data["rejected"]:
        _require(isinstance(report, dict) and set(report) == {"store", "month"})
        store, month = report["store"], report["month"]
        _period(month)
        _require(
            isinstance(store, str)
            and store in store_set
            and (store, month) not in coverage
            and (store, month) not in seen_rejected
        )
        seen_rejected.add((store, month))
    counts: Counter[tuple[str, str]] = Counter()
    ids = set()
    for row in data["rows"]:
        _require(isinstance(row, dict) and set(row) == set(FIELDS + META))
        _require(all(isinstance(v, str) for v in row.values()))
        key = (row["store"], row["month"])
        _require(key in coverage)
        start, end, days = _period(row["month"])
        _require(row["period_start"] == start and row["period_end"] == end)
        _require(
            bool(row["sku"])
            and row["gtin"].isascii()
            and row["gtin"].isdigit()
            and row["item_id"].isascii()
            and row["item_id"].isdigit()
        )
        identity = (row["store"], row["month"], row["gtin"], row["sku"], row["item_id"])
        _require(identity not in ids)
        _require(
            row["row_id"]
            == json.dumps(
                [
                    row["store"],
                    row["month"].replace("-", ""),
                    row["gtin"],
                    row["sku"],
                    row["item_id"],
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        ids.add(identity)
        for field in FIELDS[4:]:
            value = row[field]
            if not value:
                _require(field not in REQUIRED_NUMERIC)
                continue
            _require(
                len(value) <= 100 and re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value) is not None
            )
            try:
                number = Decimal(value)
            except InvalidOperation as exc:
                raise ValueError("INVALID_STORAGE_SNAPSHOT") from exc
            _require(number.is_finite())
            if field == "days_in_period":
                _require(number == days)
        counts[key] += 1
    _require(all(counts[k] == v for k, v in coverage.items()))
    return data


HEADERS = {
    "gtin": "GTIN",
    "sku": "SKU",
    "item_id": "Item ID",
    "item_name": "Item Name",
    "length_in": "Length (in)",
    "width_in": "Width (in)",
    "height_in": "Height (in)",
    "weight_lb": "Weight (lb)",
    "standard_daily_fee": "Standard: daily storage fee per unit",
    "peak_daily_fee": "Peak: daily storage fee per unit",
    "long_term_366_450_daily_fee": "Long-term (366-450 days): daily storage fee per unit",
    "long_term_450_plus_daily_fee": "Long-term (450+ days): daily storage fee per unit",
    "standard_avg_units": "Standard: average daily units available",
    "peak_avg_units": "Peak: average daily units available",
    "long_term_366_450_avg_units": "Long-term (366-450 days): average daily units available",
    "long_term_450_plus_avg_units": "Long-term (450+ days): average daily units available",
    "days_in_period": "Days in report period",
    "original_amount": "Original Amount",
    "discount_savings": "Discount Savings",
    "final_storage_fee": "Final storage fee",
}
