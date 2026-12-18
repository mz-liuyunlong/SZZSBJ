"""公司级费用与纯利（层二，SP-3a；纯函数，不碰数据库）。

口径（主方案 §8.8；导师回复 57；SP-3a PRP v0.3）：
- 取数：日记账管理费用 G01～G09、财务费用 F01～F03，只算设置里的公司主体、
  二审通过（ok2）且有人民币的流水；支出为正、退回为负（入口已扣剔除、已摊拆分）。
  没二审完 / 缺人民币的只记条数，本月标「暂算」。
- 按天归账单月：每个自然日用和账单期同一个算法定所属账单月；
  一个自然月的费用按天数切给两个账单月，最大余数法到分。
- 分摊：N = 不在剔除名单、当月销售额合计 > 0 的负责人数；
  剩余 R = C − F × N 按各组销售额占比分（为负照分）；
  只在这 N 个负责人之间分；组内按各行销售额分到行；剔除名单里的人的行分 0。
- 没有负责人的商品不分公司级费用（Rocky 2026-12-18 定）：分 0，只在明细里记它的销售额。
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from app.modules.settlement_profit.store_month.allocate import largest_remainder

ZERO: Final = Decimal("0")
COMPANY_CATEGORIES: Final = frozenset([f"G0{i}" for i in range(1, 10)] + ["F01", "F02", "F03"])
STAGE_FINAL: Final = "ok2"
NO_OWNER: Final = ""  # 「无负责人」一组的键（owner_id 为空）

# 暂算原因 / 缺口
JOURNAL_NOT_FINAL: Final = "journal_not_final"
JOURNAL_CNY_MISSING: Final = "journal_cny_missing"
CALENDAR_MONTH_OPEN: Final = "calendar_month_open"
SETTINGS_MISSING: Final = "company_cost_settings_missing"
SETTINGS_INVALID: Final = "company_cost_settings_invalid"
NO_SALES: Final = "company_cost_no_sales"


@dataclass(frozen=True, slots=True)
class CostLineIn:
    """category_amounts 返回的一行里层二要用的字段。"""

    business_date: date
    entity: str
    category_code: str | None
    stage: str
    expense_cny: Decimal | None


@dataclass(frozen=True, slots=True)
class AllocationSettings:
    fixed_cny: Decimal
    excluded_owner_ids: frozenset[str]
    entities: frozenset[str]


def parse_settings(
    allocation: Mapping[str, object] | None, entities: Mapping[str, object] | None
) -> tuple[AllocationSettings | None, str | None]:
    """两个设置键的值 → 设置。

    没配返回 (None, SETTINGS_MISSING)；形状不对返回 (None, SETTINGS_INVALID)。"""
    if allocation is None or entities is None:
        return None, SETTINGS_MISSING
    fixed_raw = allocation.get("fixed_cny")
    excluded = allocation.get("excluded_owner_ids")
    names = entities.get("entities")
    if (
        not isinstance(fixed_raw, str)
        or not isinstance(excluded, list)
        or not isinstance(names, list)
    ):
        return None, SETTINGS_INVALID
    try:
        fixed = Decimal(fixed_raw)
    except ArithmeticError:
        return None, SETTINGS_INVALID
    if not fixed.is_finite() or fixed < 0:
        return None, SETTINGS_INVALID
    if not all(isinstance(x, str) and x for x in excluded):
        return None, SETTINGS_INVALID
    if not names or not all(isinstance(x, str) and x for x in names):
        return None, SETTINGS_INVALID
    return AllocationSettings(fixed, frozenset(excluded), frozenset(names)), None


@dataclass(slots=True)
class MonthCosts:
    """按自然月汇总的公司级费用（人民币）和暂算条数。"""

    by_month: dict[date, Decimal] = field(default_factory=dict)
    g_by_month: dict[date, Decimal] = field(default_factory=dict)
    not_final: int = 0
    cny_missing: int = 0


def natural_month(day: date) -> date:
    return day.replace(day=1)


def month_costs(lines: Iterable[CostLineIn], entities: frozenset[str]) -> MonthCosts:
    out = MonthCosts()
    for line in lines:
        if line.entity not in entities or line.category_code not in COMPANY_CATEGORIES:
            continue
        if line.stage != STAGE_FINAL:
            out.not_final += 1
            continue
        if line.expense_cny is None:
            out.cny_missing += 1
            continue
        month = natural_month(line.business_date)
        out.by_month[month] = out.by_month.get(month, ZERO) + line.expense_cny
        if line.category_code.startswith("G"):
            out.g_by_month[month] = out.g_by_month.get(month, ZERO) + line.expense_cny
    return out


def _days(month: date) -> list[date]:
    last = calendar.monthrange(month.year, month.month)[1]
    return [month + timedelta(days=i) for i in range(last)]


def _next_month(month: date) -> date:
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1)


def source_months(bill_month: date) -> tuple[date, date]:
    """账单月 M 的日子只会落在自然月 M 和 M+1（分界日 1～28）。"""
    return bill_month, _next_month(bill_month)


def share_of_month(
    amount: Decimal, month: date, bill_month: date, bill_month_of_day: Callable[[date], date]
) -> Decimal:
    """自然月 month 的费用按天数切给各账单月（最大余数法到分），返回 bill_month 那一份。"""
    counts: dict[date, int] = defaultdict(int)
    for day in _days(month):
        counts[bill_month_of_day(day)] += 1
    if bill_month not in counts:
        return ZERO
    weights = {key.isoformat(): Decimal(n) for key, n in counts.items()}
    return largest_remainder(amount, weights).get(bill_month.isoformat(), ZERO)


@dataclass(slots=True)
class MonthTotal:
    total_cny: Decimal
    g_cny: Decimal
    f_cny: Decimal
    provisional: list[str]
    not_final: int
    cny_missing: int


def bill_month_total(
    bill_month: date,
    costs: MonthCosts,
    bill_month_of_day: Callable[[date], date],
    today: date,
) -> MonthTotal:
    total = g_total = ZERO
    reasons: list[str] = []
    for month in source_months(bill_month):
        amount = costs.by_month.get(month, ZERO)
        g_amount = costs.g_by_month.get(month, ZERO)
        share = share_of_month(amount, month, bill_month, bill_month_of_day)
        total += share
        g_total += share_of_month(g_amount, month, bill_month, bill_month_of_day)
        days_here = any(bill_month_of_day(d) == bill_month for d in _days(month))
        if days_here and _days(month)[-1] > today and CALENDAR_MONTH_OPEN not in reasons:
            reasons.append(CALENDAR_MONTH_OPEN)
    if costs.not_final:
        reasons.append(JOURNAL_NOT_FINAL)
    if costs.cny_missing:
        reasons.append(JOURNAL_CNY_MISSING)
    return MonthTotal(
        total_cny=total,
        g_cny=g_total,
        f_cny=total - g_total,
        provisional=sorted(reasons),
        not_final=costs.not_final,
        cny_missing=costs.cny_missing,
    )


@dataclass(frozen=True, slots=True)
class RowIn:
    key: str  # 结果行 id
    owner_id: str | None
    sales_usd: Decimal


@dataclass(slots=True)
class GroupOut:
    owner_id: str  # NO_OWNER = 无负责人
    excluded: bool
    fixed_cny: Decimal
    sales_usd: Decimal
    allocated_cny: Decimal


@dataclass(slots=True)
class AllocationOut:
    by_row: dict[str, Decimal]
    groups: list[GroupOut]
    owner_count: int
    remainder_cny: Decimal
    gaps: list[str]


def allocate_company_cost(
    total_cny: Decimal, rows: Iterable[RowIn], settings: AllocationSettings
) -> AllocationOut:
    rows = list(rows)
    by_group: dict[str, list[RowIn]] = defaultdict(list)
    for row in rows:
        by_group[row.owner_id or NO_OWNER].append(row)

    def weight(row: RowIn) -> Decimal:
        return row.sales_usd if row.sales_usd > 0 else ZERO

    totals = {key: sum((weight(r) for r in members), ZERO) for key, members in by_group.items()}
    excluded = {key for key in by_group if key != NO_OWNER and key in settings.excluded_owner_ids}
    owners = sorted(
        key for key in by_group if key != NO_OWNER and key not in excluded and totals[key] > 0
    )
    sharing = owners  # 没有负责人的商品不参与（Rocky 2026-12-18）
    by_row = {row.key: ZERO for row in rows}
    groups: list[GroupOut] = []
    remainder = total_cny - settings.fixed_cny * len(owners)
    if not sharing:
        for key in sorted(by_group):
            groups.append(GroupOut(key, key in excluded, ZERO, totals[key], ZERO))
        return AllocationOut(by_row, groups, 0, remainder, [NO_SALES] if total_cny else [])
    shares = largest_remainder(remainder, {key: totals[key] for key in sharing})
    for key in sorted(by_group):
        fixed = settings.fixed_cny if key in owners else ZERO
        got = fixed + shares.get(key, ZERO) if key in sharing else ZERO
        groups.append(GroupOut(key, key in excluded, fixed, totals[key], got))
        if key not in sharing:
            continue
        weights = {r.key: weight(r) for r in by_group[key]}
        for row_key, amount in largest_remainder(got, weights).items():
            by_row[row_key] = amount
    return AllocationOut(by_row, groups, len(owners), remainder, [])


def net_profit(
    settlement_profit_cny: Decimal | None, company_cost_cny: Decimal | None
) -> Decimal | None:
    if settlement_profit_cny is None or company_cost_cny is None:
        return None
    return settlement_profit_cny - company_cost_cny
