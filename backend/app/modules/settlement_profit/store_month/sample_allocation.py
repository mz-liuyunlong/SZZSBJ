"""Apply manual sample expenses after bill reconciliation, before saving either projection."""

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.fx_rates.reader import load_usd_cny_rates, usd_cny_rate_for

from ..models import SampleFeeEntry
from .allocate import largest_remainder
from .compute import StoreMonthOut
from .fee_parts import key

SAMPLE_RULE_VERSION = 1
SNAPSHOT = "sample_fee_v1"
ZERO = Decimal("0")


def current(session: Session, store: str, month: date) -> SampleFeeEntry | None:
    return session.scalar(
        select(SampleFeeEntry)
        .where(SampleFeeEntry.store_id == store, SampleFeeEntry.bill_month == month)
        .order_by(SampleFeeEntry.version.desc())
        .limit(1)
    )


def split(
    total: Decimal, monthly: dict[str, Decimal], sales: dict[str, dict[str, Decimal]]
) -> tuple[dict, dict]:
    items = largest_remainder(-total, monthly)
    periods = {
        (product, period): value
        for product, amount in items.items()
        for period, value in largest_remainder(amount, sales[product]).items()
    }
    if sum(periods.values(), ZERO) != -total:
        raise ValueError("Sample expense allocation does not balance")
    return items, periods


def allocate(out: StoreMonthOut, entry: SampleFeeEntry, rate: Decimal | None) -> None:
    monthly = {key(item.item_id, item.msku): item.values["sales_usd"] for item in out.items}
    sales: dict[str, dict[str, Decimal]] = defaultdict(dict)
    for rec in out.reconcile:
        for row in rec.values["detail"]["period_items_v1"]:
            sales[key(row["item_id"], row["msku"])][rec.period_key] = Decimal(row["sales_usd"])
    status = "allocated"
    if entry.amount and not any(value > 0 for value in monthly.values()):
        status = "pending_sales"
    elif entry.amount and (not rate or rate <= 0):
        status = "pending_fx"
    snapshot = dict(
        version=entry.version,
        amount=str(entry.amount),
        currency_code=entry.currency_code,
        status=status,
        fx_rate=str(rate) if rate else None,
        fx_date=str(entry.bill_month),
        fx_source="lingxing.my_rate",
        rule_version=SAMPLE_RULE_VERSION,
    )
    if status != "allocated":
        out.warnings.append(status)
        for item in out.items:
            item.values["data_gaps"].append("sample_fee_pending")
        for rec in out.reconcile:
            detail = rec.values["detail"]
            detail[SNAPSHOT] = snapshot
            detail["store_profit"].setdefault("blocked", "sample_fee_pending")
            for row in detail["period_items_v1"]:
                row["data_gaps"].append("sample_fee_pending")
        return
    usd = cny = entry.amount
    if rate and entry.currency_code == "CNY":
        usd = (cny / rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    elif rate:
        cny = (usd * rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    for rec in out.reconcile:
        rec.values["detail"][SNAPSHOT] = dict(snapshot)
    for cur, total in (("usd", usd), ("cny", cny)):
        items, periods = split(total, monthly, sales)
        field = "sample_fee_" + cur
        profit = "settlement_profit_" + cur
        for item in out.items:
            amount = items.get(key(item.item_id, item.msku), ZERO)
            item.values[field] = amount
            if item.values[profit] is not None:
                item.values[profit] += amount
        for rec in out.reconcile:
            detail = rec.values["detail"]
            paid = detail["store_profit"]
            subtotal = ZERO
            for row in detail["period_items_v1"]:
                value = periods.get((key(row["item_id"], row["msku"]), rec.period_key), ZERO)
                subtotal += value
                row[field] = str(value)
                if row[profit] is not None:
                    row[profit] = str(Decimal(row[profit]) + value)
            detail[SNAPSHOT][field] = str(subtotal)
            if paid.get("profit_" + cur) is not None:
                paid["profit_" + cur] = str(Decimal(paid["profit_" + cur]) + subtotal)


def apply_samples(
    session: Session, store: str, month: date, out: StoreMonthOut, partial: bool
) -> None:
    entry = current(session, store, month)
    if entry is None or entry.revoked:
        return
    if partial:
        # A change to one period can move cents in every other period.
        from .calc import PeriodRecalcError

        raise PeriodRecalcError("STORE_MONTH_BASE_REQUIRED")
    rate = usd_cny_rate_for(load_usd_cny_rates(session), month)
    allocate(out, entry, rate)
