"""首次全量重算的范围与逐个执行（导师回复 39：不走接口，脚本由部署AI 按票跑）。

范围 = 2026-10 账单月起、每个有账单期（有明细）的（店铺, 账单月）。
逐个「店铺 × 月」算、每个单独提交，
中途断了重跑即可（内容没变不写新版本）。已结账的月跳过（只记差异）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.settlement_profit.order_review.calc import load_settings
from app.modules.settlement_profit.order_review.rules import bill_month_of
from app.modules.settlement_profit.store_month.calc import recalc_store_month
from app.modules.settlement_profit.store_month.recalc_control import is_paused
from app.modules.settlement_profit.store_month.sources import FIRST_MONTH, SOURCE_REF
from app.modules.walmart_bills.models import WalmartBillPeriod


def scope(
    session: Session, *, store_ids: list[str] | None = None, months: list[date] | None = None
) -> list[tuple[str, date]]:
    period = WalmartBillPeriod
    query = select(period.store_id, period.report_date).where(
        period.source_account_ref == SOURCE_REF,
        period.line_count > 0,
        period.report_date >= FIRST_MONTH,
    )
    if store_ids:
        query = query.where(period.store_id.in_(store_ids))
    cutoffs: dict[date, int] = {}
    pairs: set[tuple[str, date]] = set()
    for store_id, report_date in session.execute(query).all():
        guess = bill_month_of(report_date, 5)
        cutoff = cutoffs.setdefault(
            guess, load_settings(session, bill_month=guess).bill_month_cutoff_day
        )
        month = bill_month_of(report_date, cutoff)
        if month >= FIRST_MONTH and (not months or month in months):
            pairs.add((store_id, month))
    return sorted(pairs, key=lambda p: (p[1], p[0]))


def commit_blockers(session: Session) -> list[str]:
    """真写前：自动重算必须先暂停（运行手册第 3 条），免得和队列同时写。"""
    return [] if is_paused(session) else ["STORE_MONTH_RECALC_NOT_PAUSED"]


# 上线统计（终审第 4 轮）：从 recalc_store_month 的返回值汇总，演练和真写都打
REVIEW_COUNTS = (
    "reviewed_to_pending",
    "reviewed_deleted",
    "reviewed_marked_not_in_bill",
    "adjustments_auto_revoked",
)


@dataclass(slots=True)
class FullRecalcReport:
    total: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)
    # 店铺:月 → 四个计数（只记有非零的）；totals 是全部加起来
    review_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    totals: dict[str, int] = field(default_factory=lambda: dict.fromkeys(REVIEW_COUNTS, 0))


def run(
    session: Session,
    pairs: list[tuple[str, date]],
    *,
    commit: bool,
    log: Callable[[str], None] = print,
) -> FullRecalcReport:
    """逐个算；commit=False 每个算完回滚（演练）。一个失败不影响别的，记下来最后报。"""
    report = FullRecalcReport(total=len(pairs))
    for store_id, month in pairs:
        label = f"{store_id}:{month.isoformat()}"
        try:
            result = recalc_store_month(
                session, store_id=store_id, bill_month=month, enqueue_layer2=commit
            )
            if commit:
                session.commit()
            else:
                session.rollback()
        except Exception as exc:  # noqa: BLE001 - 逐个跑，记下失败继续
            session.rollback()
            report.failed.append(f"{label}:{type(exc).__name__}")
            log(f"failed {label} {type(exc).__name__}")
            continue
        report.by_status[result.status] = report.by_status.get(result.status, 0) + 1
        counts = {name: getattr(result, name) for name in REVIEW_COUNTS}
        if any(counts.values()):
            report.review_counts[label] = counts
            for name, value in counts.items():
                report.totals[name] += value
        log(f"{result.status} {label} items={result.items_written}/{result.items_unchanged}")
    return report
