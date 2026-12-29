"""Validate the reconciliation v1 export without rewriting the provider bytes."""

import csv
import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field


class Details(BaseModel):
    start: date | None = None
    end: date
    currency: str = Field(pattern="^[A-Z]{3}$")
    total: Decimal = Field(allow_inf_nan=False)
    transactions: int
    net_gap: Decimal = Decimal(0)
    accounts: dict[str, Decimal]
    types: dict[str, Decimal]


def amount(value: str) -> Decimal:
    n = Decimal(value.replace(",", "").strip())
    if not n.is_finite():
        raise ValueError("INVALID_AMOUNT")
    return n


def summarize(
    day: date,
    summary: dict[str, Any],
    lines: Any,
    expected: int | None,
    dated: bool = False,
    verified_net: Decimal | None = None,
) -> Details:
    end = datetime.strptime(summary["Period End Date"][:10], "%m/%d/%Y").date()
    start = summary.get("Period Start Date")
    begin = datetime.strptime(start[:10], "%m/%d/%Y").date() if start else None
    # Early reports may have been posted long after the period ended.
    if end > day or (begin and begin > end) or (not dated and (day - end).days > 14):
        raise ValueError("REPORT_DATE_MISMATCH")
    total = amount(summary["Total Payable"])
    currency = summary["Currency"]
    accounts: dict[str, Decimal] = defaultdict(Decimal)
    types: dict[str, Decimal] = defaultdict(Decimal)
    count = 0
    for kind, value, account in lines:
        if not kind or kind == "PaymentSummary" or not isinstance(account, bool):
            raise ValueError("INVALID_TRANSACTION")
        v = amount(value)
        count += 1
        types[kind] += v
        if account:
            accounts[kind] += v
    if expected is not None and count + 1 != expected:
        raise ValueError("LINE_COUNT_MISMATCH")
    net = sum(types.values(), Decimal(0))
    # Historical JSON pages can show a carried balance. Preserve both observed totals.
    if net != (verified_net if verified_net is not None else total):
        raise ValueError("NET_MISMATCH")
    return Details(
        start=begin,
        end=end,
        currency=currency,
        total=total,
        transactions=count,
        net_gap=total - net,
        accounts=dict(accounts),
        types=dict(types),
    )


def parse_csv(day: date, content: bytes, filename: str = "") -> Details:
    marker = re.search(r"_MP_(\d{8})_reconciliationreport_v1\.csv$", filename, re.I)
    if marker and marker[1] != day.strftime("%m%d%Y"):
        raise ValueError("REPORT_DATE_MISMATCH")
    reader = csv.reader(
        io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", newline=""), strict=True
    )
    header = next(reader, [])
    first = next(reader, [])
    expected = None
    if len(first) == 1 and (m := re.fullmatch(r"Number of Lines in file\s+(\d+)\s*", first[0])):
        expected = int(m[1])
        first = next(reader, [])
    # Walmart omits trailing product fields on its single summary line.
    summary = dict(zip(header, first, strict=False))
    if (
        len(first) > len(header)
        or len(set(header)) != len(header)
        or summary.get("Transaction Type") != "PaymentSummary"
        or not all(summary.get(k) for k in ("Total Payable", "Period End Date", "Currency"))
    ):
        raise ValueError("SUMMARY_MISSING")
    if not {
        "Customer Order #",
        "Purchase Order #",
        "Partner GTIN",
        "Amount",
    } <= set(header):
        raise ValueError("INVALID_HEADER")

    def lines():
        for raw in reader:
            if len(raw) != len(header):
                raise ValueError("INVALID_REPORT")
            row = dict(zip(header, raw, strict=True))
            if row.get("Currency") not in ("", summary["Currency"]):
                raise ValueError("INVALID_CURRENCY")
            kind = row["Transaction Type"]
            if (
                not kind
                and row.get("Transaction Description", "").strip()
                and row.get("Transaction Posted Timestamp")
            ):
                # Some historical WFS service rows have a description but no type.
                kind = "未分类"
            yield (
                kind,
                row["Amount"],
                not any(
                    row[k].strip() for k in ("Customer Order #", "Purchase Order #", "Partner GTIN")
                ),
            )

    return summarize(day, summary, lines(), expected, marker is not None)
