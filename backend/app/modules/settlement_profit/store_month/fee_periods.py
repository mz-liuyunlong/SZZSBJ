"""结算利润的费用归期。查询限定同账号同店，归期证据跨月，金额仍来自原明细。"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.sem_ads.models import WalmartSemBillingRecord as Invoice
from app.modules.settlement_profit.order_review.rules import BillRow
from app.modules.settlement_profit.store_month import sources
from app.modules.walmart_bills.models import WalmartBillLine as Bill
from app.modules.walmart_bills.models import WalmartBillPeriod as Period
from app.modules.wfs_fees.models import WalmartWfsFeeLine

SEM = "SEM Marketing"
INBOUND = "WFS InboundTransportationFee"


@dataclass
class FeePeriods:
    # 同日可能跨两个账单月。只加载当月的期会让两个重算各扣一次。
    onsite: dict[date, set[str]] = field(default_factory=dict)
    sem: dict[date, str] = field(default_factory=dict)
    sem_pending: dict[str, list[tuple[date, Decimal]]] = field(default_factory=dict)
    inbound: dict[date, set[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Charge:
    key: str
    day: date
    amount: Decimal


@dataclass(frozen=True)
class Receipt:
    issued: date
    start: date
    end: date
    amount: Decimal


def onsite_days(
    windows: list[tuple[str, date | None, date | None]], keys: set[str]
) -> dict[date, set[str]]:
    days: dict[date, set[str]] = {}
    for key, start, end in windows:
        if key in keys and start and end:
            for i in range((end - start).days + 1):
                days[start + timedelta(days=i)] = set()
    for key, start, end in windows:
        if start and end:
            for day, candidates in days.items():
                if start <= day <= end:
                    candidates.add(key)
    return days


def match_sem(
    plan: FeePeriods,
    keys: set[str],
    charges: list[Charge],
    receipts: list[Receipt],
    daily: list[tuple[date, str, Decimal]],
) -> None:
    """只凭唯一扣费、唯一单日发票和对应日报总额三方一致入账。"""
    by_invoice: dict[tuple[date, Decimal], list[Receipt]] = defaultdict(list)
    billed: Counter[date] = Counter()
    daily_days = {day for day, _, _ in daily}
    for r in receipts:
        by_invoice[r.issued, r.amount].append(r)
        billed[r.end] += 1
        # 多日或异常发票与单日发票有日期交集时，不能只凭单日金额相同就认领。
        if r.start != r.end:
            for d in daily_days:
                if min(r.start, r.end) <= d <= max(r.start, r.end) and d != r.end:
                    billed[d] += 1
    signatures = Counter((c.day, c.amount) for c in charges)
    totals: dict[date, Decimal] = defaultdict(Decimal)
    for day, _, amount in daily:
        totals[day] += amount
    for c in charges:
        if c.key not in keys:
            continue
        signature = (c.day, c.amount)
        rows = by_invoice[signature]
        if len(rows) == signatures[signature] == 1:
            r = rows[0]
            if r.start == r.end and billed[r.end] == 1 and totals.get(r.end) == -c.amount:
                plan.sem[r.end] = c.key
                continue
        plan.sem_pending.setdefault(c.key, []).append((c.day, c.amount))


def inbound_lines(settlement: list[WalmartWfsFeeLine], plan: FeePeriods) -> list[WalmartWfsFeeLine]:
    """同店有效结算原行须与实际扣款的费用、日期和唯一账单键一致。"""
    return [
        row
        for row in settlement
        if row.fee_type == "InboundTransportationFee"
        and row.fee_source == "settlement"
        and row.parent_line_id is None
        and plan.inbound.get(row.transaction_date) == {row.report_key}
    ]


def load(
    session: Session, store_id: str, bill_rows: dict[str, list[BillRow]]
) -> tuple[FeePeriods, list[tuple[date, str, Decimal]]]:
    keys = set(bill_rows)
    plan = FeePeriods()
    if not keys:
        return plan, []
    windows = session.execute(
        select(
            Period.report_key,
            Period.walmart_period_start_date,
            Period.walmart_period_end_date,
            Period.period_start_date,
            Period.period_end_date,
        ).where(
            Period.source_account_ref == sources.SOURCE_REF,
            Period.store_id == store_id,
            Period.line_count > 0,
        )
    )
    plan.onsite = onsite_days(
        [(key, a, b) if a and b else (key, start, end) for key, a, b, start, end in windows], keys
    )
    # 只读费用汇总行；相邻月份也要参与唯一性校验，不能按金额就近挑一笔。
    days = {
        row.posted_date
        for lines in bill_rows.values()
        for row in lines
        if row.transaction_description in (SEM, INBOUND) and row.posted_date
    }
    if not days:
        return plan, []
    rows = session.execute(
        select(Bill.report_key, Bill.transaction_description, Bill.posted_date, Bill.amount)
        .where(
            Bill.source_account_ref == sources.SOURCE_REF,
            Bill.store_id == store_id,
            Bill.posted_date.in_(sorted(days)),
            Bill.transaction_description.in_([SEM, INBOUND]),
            Bill.currency_code == "USD",
            Bill.delete_flag == 0,
            Bill.missing_since.is_(None),
        )
        .order_by(Bill.posted_date, Bill.report_key, Bill.line_key)
    )
    charges = []
    for key, kind, day, amount in rows:
        if kind == INBOUND:
            plan.inbound.setdefault(day, set()).add(key)
        elif amount < 0:
            charges.append(Charge(key, day, amount))
    signatures = {(c.day, c.amount) for c in charges if c.key in keys}
    if not signatures:
        return plan, []
    receipts = [
        Receipt(issued, start, end, amount)
        for issued, start, end, amount in session.execute(
            select(
                Invoice.invoice_date,
                Invoice.billing_date_from,
                Invoice.billing_date_to,
                Invoice.amount,
            ).where(
                Invoice.source_account_ref == sources.SOURCE_REF,
                Invoice.store_id == store_id,
                Invoice.kind == "charge",
                Invoice.status == "SUCCESS",
                Invoice.currency_code == "USD",
                Invoice.missing_since.is_(None),
            )
        )
    ]
    dates = {r.end for r in receipts if (r.issued, r.amount) in signatures and r.start == r.end}
    daily = (
        sources.sem_spend(session, store_id=store_id, start=min(dates), end=max(dates))
        if dates
        else []
    )
    match_sem(plan, keys, charges, receipts, daily)
    return plan, [row for row in daily if row[0] in plan.sem]
