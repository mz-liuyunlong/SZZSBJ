"""每天排期：哪家店、哪类报表、要哪段日期（纯函数，不碰数据库、不调接口）。

- 结算报表 SETTLEMENT：每天一单，「今天往前 45 天 ～ 昨天」。沃尔玛的结算数据晚 2～3 周才齐，
  45 天比它多一倍余量；导入按 WFS Reference ID 去重，每天重拉不会多出行。
- 仓储费按各店已结束的实际结算账期补缺，跳过已有和重叠账期。
- 评价加速器 REVIEW_ACCELERATOR：每周一次（单独开关，默认关）。

同一店的结算报表有进行中的任务（queued / submitted）就不再排新的，
已核实为更早且不重叠的待核申请除外；
同一店同一类同一段日期已经排过（不论结果）也不再排。
失败的仓储费任务第二天可以再排一次（每天最多一次）；
但个人信息拦下（pii_blocked）、天数和账期对不上（WFS_STORAGE_DAYS_MISMATCH）的要人看，
不自动重排。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final

from app.modules.wfs_fees.report_models import (
    ACTIVE_STATUSES,
    REVIEW_ACCELERATOR,
)

SETTLEMENT: Final = "SETTLEMENT"
STORAGE: Final = "WFS_STORAGE_FEE"
SETTLEMENT_LOOKBACK_DAYS: Final = 45  # 默认；环境变量可在 14～45 之间调（switches）
REVIEW_ACCELERATOR_EVERY_DAYS: Final = 7
SELLER_NOT_ENROLLED: Final = "WFS_REVIEW_SELLER_NOT_ENROLLED"
DONE_OK: Final = frozenset({"imported", "empty"})
NEEDS_PERSON: Final = frozenset({"WFS_STORAGE_DAYS_MISMATCH", "WFS_REPORT_PII_BLOCKED"})


def submission_ready_at(report_type: str, end: date, now: datetime) -> datetime:
    """Keep the Shanghai business window, but never request a future UTC day-end."""
    if report_type != SETTLEMENT or end < now.astimezone(UTC).date():
        return now
    return datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class ExistingJob:
    store_id: str
    report_type: str
    period_start: date
    period_end: date
    status: str
    created_on: date  # 任务行创建的上海日期
    error_code: str | None = None
    finished_at: datetime | None = None
    verified_pending: bool = False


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


def plan(
    today: date,
    store_ids: Iterable[str],
    existing: Iterable[ExistingJob],
    *,
    storage_windows: Iterable[PlannedJob] = (),
    now: datetime | None = None,
    review_accelerator_enabled: bool = False,
    settlement_lookback_days: int = SETTLEMENT_LOOKBACK_DAYS,
) -> list[PlannedJob]:
    """今天该新排的任务。today 是上海日期；existing 是这些店已有的任务（全部状态）。"""
    jobs = list(existing)
    periods = list(storage_windows)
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
        busy = any(
            j.report_type == SETTLEMENT
            and j.status in ACTIVE_STATUSES
            and not (j.verified_pending and j.period_end < start)
            for j in mine
        )
        if not busy and not same_range(SETTLEMENT, start, end):
            out.append(PlannedJob(store_id, SETTLEMENT, start, end))

        for period in periods:
            if period.store_id != store_id or period.report_type != STORAGE:
                continue
            earlier = same_range(STORAGE, period.period_start, period.period_end)
            if not any(
                j.status in (*ACTIVE_STATUSES, *DONE_OK, "pii_blocked")
                or j.error_code in NEEDS_PERSON
                or j.created_on == today
                for j in earlier
            ):
                out.append(period)

        if review_accelerator_enabled and not active(REVIEW_ACCELERATOR):
            snaps = [j for j in mine if j.report_type == REVIEW_ACCELERATOR]
            # 积压任务可能在建单数天后才检测，不能用建单日期提前解禁。
            if any(
                j.status == "empty"
                and j.error_code == SELLER_NOT_ENROLLED
                and j.finished_at is not None
                and (
                    now is None
                    or now - j.finished_at < timedelta(days=REVIEW_ACCELERATOR_EVERY_DAYS)
                )
                for j in snaps
            ):
                continue
            last = max((j.created_on for j in snaps), default=None)
            if last is None or (today - last).days >= REVIEW_ACCELERATOR_EVERY_DAYS:
                out.append(PlannedJob(store_id, REVIEW_ACCELERATOR, today, today))
    return out
