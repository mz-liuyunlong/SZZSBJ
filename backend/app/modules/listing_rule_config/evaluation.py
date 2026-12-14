"""Pure Listing grade and lifecycle evaluators, independent of persistence and jobs.

Inputs are LA-calendar-day evidence. Incomplete days never become zero business days.
Callers validate the existing Daily Sales financial inputs before rating.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

ZERO = Decimal("0")
LOS_ANGELES = ZoneInfo("America/Los_Angeles")


def rating_cutoff_la(executed_at: datetime) -> date:
    """Use the Los Angeles calendar day of the execution instant, minus two days."""
    if executed_at.tzinfo is None or executed_at.utcoffset() is None:
        raise ValueError("executed_at must contain a time zone")
    return executed_at.astimezone(LOS_ANGELES).date() - timedelta(days=2)


Grade = Literal["A", "B", "C", "D", "待评级", "不参与评级"]
Lifecycle = Literal[
    "测品期",
    "打品期",
    "启动期",
    "上升期",
    "稳定期",
    "下滑期",
    "断货期",
    "修复期",
    "清货期",
    "已归档",
]
TIER_KEYS = ("lt2", "from2to5", "from5to10", "from10to20", "gte20")


@dataclass(frozen=True)
class BusinessDay:
    day: date
    wfs_qty: Decimal | None
    sales_qty: Decimal | None
    strike_price_abnormal: bool | None = None
    buybox_abnormal: bool | None = None


def _streak(records: list[BusinessDay], cutoff: date, field: str, value: bool) -> int:
    """Strict contiguous calendar days; missing/null evidence breaks the streak."""
    by_day = {x.day: x for x in records if x.day <= cutoff}
    count = 0
    cursor = cutoff
    while cursor in by_day:
        row = by_day[cursor]
        result = getattr(row, field)
        if result is None or result != value:
            break
        count += 1
        cursor -= timedelta(days=1)
    return count
