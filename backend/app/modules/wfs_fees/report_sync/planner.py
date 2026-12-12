"""每天排期：哪家店、哪类报表、要哪段日期（纯函数，不碰数据库、不调接口）。

- 结算报表 SETTLEMENT：每天一单，「今天往前 45 天 ～ 昨天」。沃尔玛的结算数据晚 2～3 周才齐，
  45 天比它多一倍余量；导入按 WFS Reference ID 去重，每天重拉不会多出行。
- 仓储费报表 WFS_STORAGE_FEE：上个自然月，每月 3 日起才拉（月末最后一天的库存可能还没算进去）；
  上个月的已经导入成功（imported / empty）就不再下单。账期由我们定（2026-12 实测：要整月给整月）。
- 评价加速器 REVIEW_ACCELERATOR：每周一次（单独开关，默认关）。

同一店同一类有进行中的任务（queued / submitted）就不再排新的；
同一店同一类同一段日期已经排过（不论结果）也不再排。
失败的仓储费任务第二天可以再排一次（每天最多一次）；
但个人信息拦下（pii_blocked）、天数和账期对不上（WFS_STORAGE_DAYS_MISMATCH）的要人看，
不自动重排。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

from app.modules.wfs_fees.report_models import (
    ACTIVE_STATUSES,
    REVIEW_ACCELERATOR,
)

SETTLEMENT: Final = "SETTLEMENT"
STORAGE: Final = "WFS_STORAGE_FEE"
SETTLEMENT_LOOKBACK_DAYS: Final = 45  # 默认；环境变量可在 14～45 之间调（switches）
STORAGE_FIRST_DAY: Final = 3
REVIEW_ACCELERATOR_EVERY_DAYS: Final = 7
DONE_OK: Final = frozenset({"imported", "empty"})
NEEDS_PERSON: Final = frozenset({"WFS_STORAGE_DAYS_MISMATCH", "WFS_REPORT_PII_BLOCKED"})


@dataclass(frozen=True, slots=True)
class ExistingJob:
    store_id: str
    report_type: str
    period_start: date
    period_end: date
    status: str
    created_on: date  # 任务行创建的上海日期
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class PlannedJob:
    store_id: str
    report_type: str
    period_start: date
    period_end: date


def settlement_window(
    today: date, lookback_days: int = SETTLEMENT_LOOKBACK_DAYS
) -> tuple[date, date]:
    return today - timedelta(days=lookback_days), today - timedelta(days=1)


def previous_month(today: date) -> tuple[date, date]:
    first_this = today.replace(day=1)
    last_prev = first_this - timedelta(days=1)
    return last_prev.replace(day=1), last_prev


def storage_due(today: date) -> tuple[date, date] | None:
    """每月 3 日起才要上个月的仓储费报表。"""
    if today.day < STORAGE_FIRST_DAY:
        return None
    return previous_month(today)


def plan(
    today: date,
    store_ids: Iterable[str],
    existing: Iterable[ExistingJob],
    *,
    review_accelerator_enabled: bool = False,
    settlement_lookback_days: int = SETTLEMENT_LOOKBACK_DAYS,
) -> list[PlannedJob]:
    """今天该新排的任务。today 是上海日期；existing 是这些店已有的任务（全部状态）。"""
    jobs = list(existing)
    out: list[PlannedJob] = []
    for store_id in sorted(set(store_ids)):
        mine = [job for job in jobs if job.store_id == store_id]

        def active(report_type: str, mine: list[ExistingJob] = mine) -> bool:
            return any(j.report_type == report_type and j.status in ACTIVE_STATUSES for j in mine)

        def same_range(
            report_type: str, start: date, end: date, mine: list[ExistingJob] = mine
        ) -> list[ExistingJob]:
            return [
                j
                for j in mine
                if j.report_type == report_type and j.period_start == start and j.period_end == end
            ]

        start, end = settlement_window(today, settlement_lookback_days)
        if not active(SETTLEMENT) and not same_range(SETTLEMENT, start, end):
            out.append(PlannedJob(store_id, SETTLEMENT, start, end))

        month = storage_due(today)
        if month is not None and not active(STORAGE):
            earlier = same_range(STORAGE, *month)
            done = any(
                j.status in DONE_OK or j.status == "pii_blocked" or j.error_code in NEEDS_PERSON
                for j in earlier
            )
            tried_today = any(j.created_on == today for j in earlier)
            if not done and not tried_today:
                out.append(PlannedJob(store_id, STORAGE, *month))

        if review_accelerator_enabled and not active(REVIEW_ACCELERATOR):
            snaps = [j for j in mine if j.report_type == REVIEW_ACCELERATOR]
            last = max((j.created_on for j in snaps), default=None)
            if last is None or (today - last).days >= REVIEW_ACCELERATOR_EVERY_DAYS:
                out.append(PlannedJob(store_id, REVIEW_ACCELERATOR, today, today))
    return out
