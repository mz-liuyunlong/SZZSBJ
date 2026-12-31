"""Optional read-only presentation of the existing monthly and period projections."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .schemas import DisplayPart, PageStats, ProfitRow, RowDisplay

AMOUNTS = {
    "sales": "sales_usd",
    "revenue": "sales_revenue_usd",
    "income": "other_income_usd",
    "refund": "refund_usd",
    "promotion": "promotion_usd",
    "subsidy": "platform_subsidy_usd",
    "commission": "commission_usd",
    "wfs_fee": "wfs_fulfillment_fee_usd",
    "return_fee": "return_fee_usd",
    "tax": "tax_withheld_usd",
    "mcf": "mcf_fee_usd",
    "storage": "storage_fee_usd",
    "transfer": "transfer_fee_usd",
    "sample": "sample_fee_usd",
    "review": "review_accelerator_usd",
    "other_wfs": "other_wfs_service_usd",
    "disposal": "disposal_loss_usd",
    "sem": "sem_usd",
    "platform": "other_platform_fees_usd",
}
NATIVE = {
    "cost_usd": "cost_total",
    "company": "company_cost",
    "net": "net_profit",
    "profit_usd": "settlement_profit",
}
ADS = {"ad_sp_usd": "ad_sp", "ad_sb_usd": "ad_sb_no_source", "ad_sv_usd": "ad_sv"}
SORT_KEYS = (
    set(AMOUNTS)
    | set(NATIVE)
    | {"store", "item", "sku", "quantity", "margin", "net_margin", "offsite"}
)


@dataclass(frozen=True)
class PageRequest:
    currency: str
    sort: str | None = None
    descending: bool = False
    detail: str | None = None


def converted(value: str | Decimal | None, rate: Decimal | None) -> Decimal | None:
    return None if value is None or rate is None else Decimal(value) * rate


def rate_for(row: ProfitRow, currency: str) -> Decimal | None:
    if currency == "USD":
        return Decimal(1)
    rate = Decimal(row.display_fx_rate or 0)
    return rate if row.income_status == "current" and rate > 0 else None


def ads(row: ProfitRow) -> list[Decimal]:
    return [
        Decimal(getattr(row, k))
        for k, gap in ADS.items()
        if gap not in row.data_gaps and getattr(row, k) is not None
    ]


def sort_value(row: ProfitRow, key: str, currency: str) -> Any:
    if key in {"store", "item", "sku"}:
        text = {
            "store": row.store_name or row.store_id,
            "item": row.item_id or row.msku,
            "sku": row.sku,
        }[key]
        return (
            None
            if text is None
            else tuple(
                int(s) if i % 2 else s.casefold() for i, s in enumerate(re.split(r"(\d+)", text))
            )
        )
    if key == "sample":
        return Decimal(getattr(row, "sample_fee_" + currency.lower()))
    if key == "quantity":
        return Decimal(row.quantity)
    if key in NATIVE:
        value = getattr(row, NATIVE[key] + "_" + currency.lower())
        return Decimal(value) if value is not None else None
    if key in {"margin", "net_margin"}:
        value = row.profit_margin if key == "margin" else row.net_profit_margin
        return Decimal(value) if row.sales_revenue_usd is not None and value is not None else None
    if key == "offsite":
        known = ads(row)
        return converted(sum(known, Decimal(0)), rate_for(row, currency)) if known else None
    if (key == "sem" and "sem" in row.data_gaps) or (key == "subsidy" and row.fee_parts is None):
        return None
    return converted(getattr(row, AMOUNTS[key]), rate_for(row, currency))


def money(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def parts_for(
    values: dict[str, Decimal | None], incomplete: bool = False
) -> dict[str, DisplayPart]:
    total = sum((abs(v) for v in values.values() if v is not None), Decimal(0))
    complete = not incomplete and None not in values.values()
    return {
        key: DisplayPart(
            amount=money(v),
            percent=format(abs(v) * 100 / total, ".2f")
            if complete and total and v is not None
            else None,
        )
        for key, v in values.items()
    }


def components(
    row: ProfitRow, currency: str, rate: Decimal | None, detail: bool
) -> tuple[dict[str, dict[str, DisplayPart]], bool]:
    fx = rate_for(row, "CNY")
    costs = {}
    for field in ("purchase_cny", "head_cny", "last_leg_cny"):
        raw = getattr(row, field)
        costs[field] = (
            None
            if raw is None
            else Decimal(raw)
            if currency == "CNY"
            else Decimal(raw) / fx
            if fx
            else None
        )
    differs = (
        currency == "USD"
        and row.cost_total_usd is not None
        and None not in costs.values()
        and abs(
            sum((v for v in costs.values() if v is not None), Decimal(0))
            - Decimal(row.cost_total_usd)
        )
        >= Decimal("0.005")
    )
    company = getattr(row, "company_cost_" + currency.lower())
    profit = getattr(row, "settlement_profit_" + currency.lower())
    groups = {
        "cost": parts_for(costs, bool(row.cost_incomplete_lines)),
        "offsite": parts_for(
            {
                key: None if gap in row.data_gaps else converted(getattr(row, key), rate)
                for key, gap in ADS.items()
            }
        ),
        "net": parts_for(
            {
                "profit": Decimal(profit) if profit is not None else None,
                "company": -Decimal(company) if company is not None else None,
            }
        ),
    }
    if detail:
        for field, entries in (row.fee_parts or {}).items():
            native = field.startswith("settlement_profit_")
            incomplete = field == "other_platform_fees_usd" and bool(
                set(row.platform_fee_issues)
                & {"legacy", "match", "unlisted", "period", "sales", "packing", "promotion"}
            )
            groups[field] = parts_for(
                {k: Decimal(v) if native else converted(v, rate) for k, v in entries.items()},
                incomplete,
            )
    return groups, differs


def project_row(row: ProfitRow, request: PageRequest) -> ProfitRow:
    rate = rate_for(row, request.currency)
    known = ads(row)
    values = {k: money(converted(getattr(row, k), rate)) for k in AMOUNTS.values()}
    values["sample_fee_usd"] = money(
        Decimal(getattr(row, "sample_fee_" + request.currency.lower()))
    )
    values["offsite"] = money(converted(sum(known, Decimal(0)), rate)) if known else None
    parts = row.fee_parts
    fields = [k for k, v in (parts or {}).items() if v]
    version = hashlib.sha256(row.model_dump_json().encode()).hexdigest() if fields else None
    include = bool(request.detail and request.detail == version)
    groups, differs = components(row, request.currency, rate, include)
    display = RowDisplay(
        components=groups,
        cost_difference=differs,
        values=values,
        ad_count=len(known),
        fields=fields,
        version=version,
        split=parts is not None,
    )
    return row.model_copy(
        update={
            "display": display,
            "fee_parts": parts if include else None,
            "offsite_details": row.offsite_details if include else [],
        }
    )


class Projection:
    """Track distinct values and missing flags before pagination. Default order streams."""

    def __init__(self, request: PageRequest):
        self.request = request
        self.ids: set[str] = set()
        self.skus: set[str] = set()
        self.missing: Counter[str] = Counter()
        self.native = [name + "_" + request.currency.lower() for name in NATIVE.values()]
        self.ordered: list[tuple[Any, ProfitRow]] = []
        self.unknown: list[ProfitRow] = []

    def add(self, row: ProfitRow) -> None:
        if row.item_id:
            self.ids.add(row.item_id)
        if row.sku:
            self.skus.add(row.sku)
        for field in self.native:
            if getattr(row, field) is None:
                self.missing[field] += 1
        if row.settlement_profit_usd is None:
            self.missing["margin"] += 1
        if row.other_platform_fees_usd is None:
            self.missing["platform"] += 1
        if "sample_fee_pending" in row.data_gaps:
            self.missing["sample"] += 1
        if "sem" in row.data_gaps:
            self.missing["sem"] += 1
        if any(gap in row.data_gaps or getattr(row, k) is None for k, gap in ADS.items()):
            self.missing["offsite"] += 1
        if self.request.sort:
            value = sort_value(row, self.request.sort, self.request.currency)
            if value is None:
                self.unknown.append(row)
            else:
                self.ordered.append((value, row))

    def finish(
        self, items: list[ProfitRow], start: int, size: int, totals: dict, extra: dict
    ) -> tuple[list[ProfitRow], PageStats]:
        if self.request.sort:
            self.ordered.sort(key=lambda pair: pair[0], reverse=self.request.descending)
            items = [r for _, r in self.ordered[start : start + size]]
            offset = max(0, start - len(self.ordered))
            items.extend(self.unknown[offset : offset + size - len(items)])
        rate: Decimal | None = Decimal(1)
        if self.request.currency == "CNY":
            rate = Decimal(extra.get("bill_fx_rate") or 0)
            if (
                extra.get("bill_fx_status") != "final"
                or extra.get("income_legacy_rows")
                or rate <= 0
            ):
                rate = None
        values = {k: money(converted(totals.get(k), rate)) for k in AMOUNTS.values()}
        values["sample_fee_usd"] = money(
            Decimal(totals.get("sample_fee_" + self.request.currency.lower()) or "0")
        )
        if any(totals.get(k) is None for k in ADS):
            self.missing["offsite"] = max(1, self.missing["offsite"])
        if not self.missing["offsite"]:
            values["offsite"] = money(
                converted(sum((Decimal(totals[k]) for k in ADS), Decimal(0)), rate)
            )
        return [project_row(row, self.request) for row in items], PageStats(
            item_count=len(self.ids),
            sku_count=len(self.skus),
            missing=dict(self.missing),
            values=values,
        )
