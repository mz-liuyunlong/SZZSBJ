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
from app.modules.settlement_profit.store_month.ad_billing import WPA, Billing, Debit
from app.modules.walmart_bills.models import WalmartBillLine as Bill
from app.modules.walmart_bills.models import WalmartBillPeriod as Period
from app.modules.wfs_fees.models import WalmartWfsFeeLine

SEM = "SEM Marketing"
INBOUND = "WFS InboundTransportationFee"


@dataclass
class FeePeriods:
    # 同日可能跨两个账单月。只加载当月的期会让两个重算各扣一次。
    offsite: dict[date, set[str]] = field(default_factory=dict)
    billing: Billing | None = None
    sem: dict[date, str] = field(default_factory=dict)
    sem_corrected: dict[str, list[date]] = field(default_factory=dict)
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
    payment_mode: str | None = None

    @property
    def inverted_day(self) -> bool:
        return (
            self.start - self.end == timedelta(days=1)
            and self.payment_mode == "SETTLEMENT"
            and self.issued >= self.start
        )


def offsite_days(
    windows: list[tuple[str, date | None, date | None]],
    keys: set[str],
    *,
    platform: set[str] | None = None,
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
    # 同一候选集先跨月判定，最后才过滤本次重算范围，避免两个相邻月分别认领。
    official = {
        key: (start, end)
        for key, start, end in windows
        if platform and key in platform and start and end and start <= end
    }
    result = {}
    for day, candidates in days.items():
        preferred = candidates.intersection(official)
        if preferred:
            candidates = preferred
            # 只有两个非单日平台区间恰好首尾相接才归截止期。其他重叠一律保留待核。
            if len(preferred) == 2:
                closing = {k for k in preferred if official[k][0] < day == official[k][1]}
                opening = {k for k in preferred if official[k][0] == day < official[k][1]}
                if closing and opening:
                    candidates = closing
        if keys.intersection(candidates):
            result[day] = candidates
    return result


def match_sem(
    plan: FeePeriods,
    keys: set[str],
    charges: list[Charge],
    receipts: list[Receipt],
    daily: list[tuple[date, str, Decimal]],
) -> None:
    """只接受唯一扣费、唯一计费日和日报精确对平。保留原始发票和日期异常。"""
    by_invoice: dict[tuple[date, Decimal], list[Receipt]] = defaultdict(list)
    billed: Counter[date] = Counter()
    signatures = Counter((c.day, c.amount) for c in charges)
    totals: dict[date, Decimal] = defaultdict(Decimal)
    invalid_days = set()
    for day, item, amount in daily:
        if not item.strip() or not amount.is_finite() or amount < 0:
            invalid_days.add(day)
            continue
        totals[day] += amount
    daily_days = set(totals) - invalid_days
    for r in receipts:
        by_invoice[r.issued, r.amount].append(r)
        billed[r.end] += 1
    # 多日冲突先阻断，倒置发票按截止日升序处理，结果不依赖数据库返回顺序。
    corrected = set()
    for r in sorted(receipts, key=lambda x: (x.inverted_day, x.end)):
        sig = (r.issued, r.amount)
        # 仅在结算、发票和截止日日报均唯一吻合时解除对相邻日的占用。
        if (
            r.inverted_day
            and len(by_invoice[sig]) == signatures[sig] == billed[r.end] == 1
            and r.end in daily_days
            and totals[r.end] == -r.amount
        ):
            corrected.add(r)
        elif r.start != r.end:
            for d in daily_days:
                if min(r.start, r.end) <= d <= max(r.start, r.end) and d != r.end:
                    billed[d] += 1
    for c in charges:
        if c.key not in keys:
            continue
        signature = (c.day, c.amount)
        rows = by_invoice[signature]
        if len(rows) == signatures[signature] == 1:
            r = rows[0]
            if (
                (r.start == r.end or r in corrected)
                and r.end in daily_days
                and billed[r.end] == 1
                and totals[r.end] == -c.amount
            ):
                plan.sem[r.end] = c.key
                if r in corrected:
                    plan.sem_corrected.setdefault(c.key, []).append(r.end)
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
    session: Session, store_id: str, bill_rows: dict[str, list[BillRow]], *, archived=None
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
            Period.walmart_account_rows,
        ).where(
            Period.source_account_ref == sources.SOURCE_REF,
            Period.store_id == store_id,
            Period.line_count > 0,
        )
    )
    billing = Billing()
    billing.add_bills(bill_rows)
    plan.billing = billing
    ranges = []
    for key, a, b, start, end, evidence in windows:
        if archived and key in archived:
            report = archived[key]
            a, b, evidence = report.period_start_date, report.period_end_date, report.account_rows
        billing.add_period(key, evidence or [])
        ranges.append((key, a, b, start, end))
    official = {key for key, a, b, _, _ in ranges if a and b and a <= b}
    plan.offsite = offsite_days(
        [(key, a, b) if key in official else (key, start, end) for key, a, b, start, end in ranges],
        keys,
        platform=official,
    )
    billing.adjacent = billing.neighbors(keys, plan.offsite)
    if billing.adjacent:
        adjacent_rows = session.execute(
            select(Bill.report_key, Bill.posted_date, Bill.amount).where(
                Bill.source_account_ref == sources.SOURCE_REF,
                Bill.store_id == store_id,
                Bill.report_key.in_(sorted(billing.adjacent)),
                Bill.transaction_description == WPA,
                Bill.currency_code == "USD",
                Bill.amount < 0,
                Bill.delete_flag == 0,
                Bill.missing_since.is_(None),
            )
        )
        for other, posted, charge in adjacent_rows:
            if posted:
                debit = Debit(other, posted, charge)
                if any(d in plan.offsite for cycle in billing.cycles.get(debit, []) for d in cycle):
                    billing.debits[debit] += 1
    for key in keys:
        if not any(key in owners for owners in plan.offsite.values()) and not any(
            debit.key == key for debit in billing.debits
        ):
            billing.gaps[key] = {"sp", "sb", "sv"}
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
        Receipt(issued, start, end, amount, mode)
        for issued, start, end, amount, mode in session.execute(
            select(
                Invoice.invoice_date,
                Invoice.billing_date_from,
                Invoice.billing_date_to,
                Invoice.amount,
                Invoice.payment_mode,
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
    dates = {
        r.end
        for r in receipts
        if (r.issued, r.amount) in signatures and (r.start == r.end or r.inverted_day)
    }
    daily = (
        sources.sem_spend(session, store_id=store_id, start=min(dates), end=max(dates))
        if dates
        else []
    )
    match_sem(plan, keys, charges, receipts, daily)
    return plan, [row for row in daily if row[0] in plan.sem]
