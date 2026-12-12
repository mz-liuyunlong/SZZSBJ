"""Read-only Listing rating input checks for the authoritative Daily Sales MART.

Never manufacture financial rows, a zero-day, a source attestation, or a grade.
Reasons describe observed evidence; absence of data does not establish zero.
"""

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any


def _money(value: object) -> bool:
    return (
        isinstance(value, (int, Decimal))
        and not isinstance(value, bool)
        and Decimal(value).is_finite()
    )


def financial_day_issues(
    row: Any,
    *,
    all_stores_ad_totals: Mapping[date, Decimal | None],
) -> tuple[str, ...]:
    """Check existing values only; no database writes or upstream requests."""
    issues: list[str] = []
    sales = getattr(row, "sales_amount", None)
    profit = getattr(row, "gross_profit_amount", None)
    sp = getattr(row, "ad_spend_amount", None)
    sem = getattr(row, "sem_ad_spend_amount", None)
    if not _money(sales) or sales < 0:
        issues.append("GRADE_SALES_AMOUNT_MISSING_OR_INVALID")
    if not _money(profit):
        issues.append("GRADE_GROSS_PROFIT_MISSING_OR_INVALID")
    if (
        getattr(row, "cost_status", None) != "complete"
        or getattr(row, "missing_cost_codes_json", None) != []
    ):
        issues.append("GRADE_COST_INCOMPLETE")
    if any(
        getattr(row, field, None) != "USD"
        for field in ("sales_currency_code", "gross_profit_currency_code", "ad_spend_currency_code")
    ):
        issues.append("GRADE_CURRENCY_NOT_CONFIRMED_USD")
    if not _money(sp) or sp < 0:
        issues.append("GRADE_SP_AMOUNT_MISSING_OR_INVALID")
    if not _money(sem) or sem < 0:
        issues.append("GRADE_SEM_AMOUNT_MISSING_OR_INVALID")
    # Daily Sales owns finance/ads ingestion. Listing validates its published
    # fields, not an independent provider-level closure certificate.
    global_spend = all_stores_ad_totals.get(row.business_date_la)
    if not _money(global_spend):
        issues.append("GRADE_ALL_STORE_AD_TOTAL_UNAVAILABLE")
    elif global_spend < 0:
        issues.append("GRADE_ALL_STORE_AD_TOTAL_INVALID")
    elif _money(sp) and sp >= 0 and _money(sem) and sem >= 0 and sp + sem > global_spend:
        issues.append("GRADE_ALL_STORE_AD_TOTAL_INCONSISTENT")
    return tuple(issues)


def financial_window_issues(
    rows: Sequence[Any],
    *,
    cutoff: date,
    medium_days: int,
    all_stores_ad_totals: Mapping[date, Decimal | None],
) -> tuple[str, ...]:
    """Return distinct reasons from the configured LA-date window only."""
    start = cutoff - timedelta(days=medium_days - 1)
    seen: set[date] = set()
    issues: set[str] = set()
    for row in rows:
        day = row.business_date_la
        if not start <= day <= cutoff:
            continue
        if day in seen:
            issues.add("DUPLICATE_FINANCIAL_DATES")
        seen.add(day)
        issues.update(financial_day_issues(row, all_stores_ad_totals=all_stores_ad_totals))
    if len(seen) < medium_days:
        issues.add("GRADE_FINANCIAL_DATES_MISSING")
    return tuple(sorted(issues))
