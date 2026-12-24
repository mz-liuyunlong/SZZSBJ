"""Read-only comparison. Neither proximity nor equal amounts prove a payment."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from app.modules.settlement_profit.store_month.sources import AdReports

from .schemas import Store, Summary

ZERO = Decimal(0)
WINDOW = timedelta(days=31)
BALANCE = "SELLER_CENTER_DEDUCTION"
CARD = "CREDIT_CARD_PANGAEA"


class Debit(BaseModel):
    posted: date
    amount: Decimal
    start: date | None
    end: date | None
    complete: bool | None
    corroborated: bool
    settlement_credit: Decimal = ZERO
    credit_conflict: bool = False
    is_credit: bool = False

    @computed_field  # type: ignore[prop-decorator]
    @property
    def net_debit(self) -> Decimal | None:
        if self.amount >= 0 or self.credit_conflict or self.is_credit:
            return None
        return -self.amount - self.settlement_credit


class Evidence(BaseModel):
    invoice: Summary
    in_month: bool
    included: bool
    charges: Decimal | None
    due: Decimal
    candidates: list[Debit] = Field(default_factory=list)
    payment: Literal["credit", "pending", "failed", "candidate", "ambiguous", "missing"]
    balanced: bool
    payment_difference: Decimal | None = None


class Cycle(BaseModel):
    store: Store
    start: date
    end: date
    invoices: list[Evidence]
    delivery: Decimal
    spend: Decimal | None
    difference: Decimal | None
    missing_days: int
    issues: list[str]


class Unlinked(BaseModel):
    store: Store
    debit: Debit


class Totals(BaseModel):
    invoices: int = 0
    delivery: Decimal = ZERO
    credit: Decimal = ZERO
    tax: Decimal = ZERO
    due: Decimal = ZERO
    card: Decimal = ZERO
    balance: Decimal = ZERO
    observed: Decimal | None = None
    settlement_credit: Decimal = ZERO
    observed_net: Decimal | None = None
    pending: int = 0
    failed: int = 0


class Report(BaseModel):
    currency_code: Literal["USD"] = "USD"
    version: Literal["v1"] = "v1"
    checked_at: datetime
    stores: list[Store]
    totals: Totals = Field(default_factory=Totals)
    cycles: list[Cycle] = Field(default_factory=list)
    unlinked: list[Unlinked] = Field(default_factory=list)
    total: int = 0


def payable(i: Summary) -> Decimal:
    return i.net_billable_amount + i.tax_amount


def compare(
    report: Report,
    store: Store,
    first: date,
    last: date,
    headers: list[Summary],
    charges: dict[str, Decimal],
    debits: list[Debit],
    ads: AdReports,
    method: str | None = None,
) -> None:
    totals = report.totals

    def selected(d: date) -> bool:
        return first <= d <= last

    def included(i: Summary) -> bool:
        return selected(i.transaction_date) and (not method or i.payment_method == method)

    periods: dict[tuple[date, date], list[Summary]] = defaultdict(list)
    links: dict[str, list[int]] = defaultdict(list)
    claims: Counter[int] = Counter()
    # Check both sides, including competitors transacted outside the selected month.
    for i in headers:
        periods[i.period_start, i.period_end].append(i)
        if i.payment_status == "PAID" and i.payment_method == BALANCE:
            for n, d in enumerate(debits):
                if (
                    d.net_debit == payable(i)
                    and (
                        not d.settlement_credit
                        or (
                            d.complete
                            and d.corroborated
                            and i.credit_amount == d.settlement_credit
                            and i.total_delivery_amount + i.tax_amount == -d.amount
                        )
                    )
                    and abs(i.transaction_date - d.posted) <= WINDOW
                ):
                    links[str(i.id)].append(n)
                    claims[n] += 1
        if not included(i):
            continue
        totals.invoices += 1
        totals.delivery += i.total_delivery_amount
        totals.tax += i.tax_amount
        totals.credit += i.credit_amount
        totals.due += payable(i)
        if i.payment_status == "FAILED":
            totals.failed += 1
        elif i.payment_status == "PENDING":
            totals.pending += 1
        elif i.payment_method == CARD:
            totals.card += payable(i)
        else:
            totals.balance += payable(i)
    for n, d in enumerate(debits):
        if method != CARD and selected(d.posted):
            if d.amount < 0 and not d.is_credit:
                totals.observed = (totals.observed or ZERO) - d.amount
                totals.settlement_credit += d.settlement_credit
                totals.observed_net = totals.observed - totals.settlement_credit
            if not claims[n]:
                report.unlinked.append(Unlinked(store=store, debit=d))
    if any(d.credit_conflict and selected(d.posted) for d in debits):
        totals.observed_net = None

    daily: dict[date, Decimal] = defaultdict(Decimal)
    for day, _, _, amount in ads.spend:
        daily[day] += amount
    for direct in ads.store_only:
        daily[direct.day] += direct.amount
    for (start, end), items in sorted(periods.items(), reverse=True):
        if not any(included(i) for i in items):
            continue
        issues: set[str] = set()
        evidence = []
        for i in items:
            key = str(i.id)
            refs = links[key]
            balanced = (
                charges.get(key) == i.total_delivery_amount
                and i.total_delivery_amount - i.credit_amount == i.net_billable_amount
                and i.amount in (payable(i), i.total_delivery_amount + i.tax_amount)
            )
            if included(i) and not balanced:
                issues.add("账单金额异常")
            entry = Evidence(
                invoice=i,
                in_month=selected(i.transaction_date),
                included=included(i),
                charges=charges.get(key),
                due=payable(i),
                balanced=balanced,
                payment="missing",
                candidates=[debits[n] for n in refs],
            )
            if i.payment_status == "FAILED":
                entry.payment = "failed"
            elif i.payment_status == "PENDING":
                entry.payment = "pending"
            elif i.payment_method == CARD:
                entry.payment = "credit"
            elif len(refs) > 1 or any(claims[n] > 1 for n in refs):
                entry.payment = "ambiguous"
            elif refs:
                entry.payment = "candidate"
                # Signed ledger debit against the invoice after credits and tax.
                # A unique amount match cannot establish invoice identity.
                if balanced:
                    debit = entry.candidates[0]
                    entry.payment_difference = entry.due + debit.amount + debit.settlement_credit
            evidence.append(entry)
            if not entry.included:
                continue
            issues.add(
                {
                    "credit": "待信用卡流水",
                    "failed": "支付失败",
                    "pending": "待支付",
                    "ambiguous": "候选冲突",
                    "candidate": "账单关联待确认",
                    "missing": "缺少扣款证据",
                }[entry.payment]
            )
            for candidate in entry.candidates:
                if candidate.complete is None:
                    issues.add("结算报表未获取")
                elif not candidate.complete:
                    issues.add("结算报表分页不全")
                if not candidate.corroborated:
                    issues.add("缺少唯一平台行")
        overlap = any(a <= end and b >= start and (a, b) != (start, end) for a, b in periods)
        if overlap:
            issues.add("账期重叠")
        days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
        gaps = sum(
            bool(ads.issues[d]) or any((d, k) not in ads.covered for k in ("sp", "sb", "sv"))
            for d in days
        )
        if gaps:
            issues.add("消耗覆盖不足")
        delivery = sum((i.total_delivery_amount for i in items), ZERO)
        spend = None if overlap or gaps else sum((daily[d] for d in days), ZERO)
        diff = None if spend is None else spend - delivery
        if diff:
            issues.add("消耗金额差异")
        report.cycles.append(
            Cycle(
                store=store,
                start=start,
                end=end,
                invoices=evidence,
                delivery=delivery,
                spend=spend,
                difference=diff,
                missing_days=gaps,
                issues=sorted(issues),
            )
        )
