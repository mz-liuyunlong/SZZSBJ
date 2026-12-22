"""商品广告只认已对平的沃尔玛扣款行。整期窗口仅用于展示未匹配的消耗。"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.settlement_profit.order_review.rules import BillRow
from app.modules.settlement_profit.store_month.sources import AdReports

WPA = "Walmart Product Advertising"
CHANNELS = ("sp", "sv", "sb")


@dataclass(frozen=True)
class Debit:
    key: str
    posted: date
    amount: Decimal


@dataclass
class Billing:
    cycles: dict[Debit, list[tuple[date, ...]]] = field(default_factory=dict)
    claims: Counter[date] = field(default_factory=Counter)
    debits: Counter[Debit] = field(default_factory=Counter)
    adjacent: set[str] = field(default_factory=set)
    pending: Counter[str] = field(default_factory=Counter)
    matched: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    unmatched: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    gaps: dict[str, set[str]] = field(default_factory=dict)

    def add_period(self, key: str, rows: list[dict[str, Any]]) -> None:
        # 跨月检查冲突。即使原始页不全也只认已取得的具体行。
        for row in rows:
            if not isinstance(row, dict) or row.get("Transaction Description") != WPA:
                continue
            try:
                amount = Decimal(str(row["Amount"]))
                posted = _day(row["Transaction Posted Timestamp"])
                if not amount.is_finite() or amount >= 0:
                    continue
                cycles = self.cycles.setdefault(Debit(key, posted, amount), [])
            except (InvalidOperation, KeyError, ValueError):
                continue
            try:
                start, end = _day(row["Period Start Date"]), _day(row["Period End Date"])
            except (KeyError, ValueError):
                cycles.append(())
                continue
            # 多日首日为前次截止日。单日扣款仍取当天。异常跨度不展开。
            if start > end or end > posted or (end - start).days > 366:
                cycles.append(())
                continue
            days = tuple(end - timedelta(days=i) for i in range(max(1, (end - start).days)))
            cycles.append(days)
            self.claims.update(days)

    def add_bills(self, bills: dict[str, list[BillRow]]) -> None:
        for key, rows in bills.items():
            for row in rows:
                if row.transaction_description != WPA or row.amount >= 0:
                    continue
                if row.currency_code != "USD" or not row.posted_date or row.report_key != key:
                    self.pending[key] += 1
                    continue
                self.debits[Debit(key, row.posted_date, row.amount)] += 1

    def neighbors(self, keys: set[str], windows: dict[date, set[str]]) -> set[str]:
        # 下月扣款已覆盖本月消耗时，重算本月不能再把这部分列为未匹配。
        return {
            debit.key
            for debit, cycles in self.cycles.items()
            if debit.key not in keys and any(day in windows for days in cycles for day in days)
        }

    def unique_days(self, debit: Debit) -> tuple[date, ...]:
        candidates = self.cycles.get(debit, [])
        if len(candidates) != 1 or self.debits[debit] != 1:
            return ()
        days = candidates[0]
        return days if all(self.claims[day] == 1 for day in days) else ()

    def requested(self) -> set[date]:
        return {day for debit in self.debits for day in self.unique_days(debit)}

    def reconcile(self, windows: dict[date, set[str]], ads: AdReports) -> dict[date, set[str]]:
        amounts: dict[date, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
        for day, _, kind, amount in ads.spend:
            amounts[day][kind] += amount
        for entry in ads.store_only:
            amounts[entry.day][entry.channel] += entry.amount
        booked: dict[date, set[str]] = {}
        resolved_elsewhere: set[date] = set()
        for debit, count in self.debits.items():
            days = self.unique_days(debit)
            missing = {k for d in days for k in CHANNELS if (d, k) not in ads.covered}
            total = sum(sum(amounts[d].values(), Decimal(0)) for d in days)
            if not days or missing or any(ads.issues[d] for d in days) or total != -debit.amount:
                self.pending[debit.key] += count
                self.gaps.setdefault(debit.key, set()).update(missing)
                continue
            if debit.key in self.adjacent:
                resolved_elsewhere.update(days)
                continue
            self.matched.setdefault(debit.key, []).append(
                {
                    "posted": debit.posted.isoformat(),
                    "start": min(days).isoformat(),
                    "end": max(days).isoformat(),
                    "usd": str(total),
                }
            )
            for day in days:
                booked[day] = {debit.key}

        for day, keys in windows.items():
            if day in booked or day in resolved_elsewhere or not keys:
                continue
            missing = {k for k in CHANNELS if (day, k) not in ads.covered}
            if missing or ads.issues[day]:
                for candidate in keys:
                    self.gaps.setdefault(candidate, set()).update(missing or CHANNELS)
            if len(keys) > 1:
                # 仅供对平表展示争议，不归属到任一商品。
                booked[day] = keys
                continue
            key = next(iter(keys))
            for kind, value in amounts[day].items():
                if value:
                    totals = self.unmatched.setdefault(key, {})
                    totals[kind] = totals.get(kind, Decimal(0)) + value
        return booked


def _day(value: object) -> date:
    return datetime.strptime(str(value).strip(), "%m/%d/%Y").date()
