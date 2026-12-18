"""首次全量重算的范围与逐个执行（导师回复 39：不走接口，脚本由部署AI 按票跑）。

范围 = 2026-10 账单月起、每个有账单期（有明细）的（店铺, 账单月）∪ 已有计算结果的（店铺, 账单月）
（终审第 5 轮 P2-01：账期整月撤回的月份也要算到，才会走「不在账单里」的保护）。
逐个「店铺 × 月」算、每个单独提交，
中途断了重跑即可（内容没变不写新版本）。已结账的月跳过（只记差异）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import (
    SettlementProfitItemMonth,
    SettlementReconcileStorePeriod,
    SettlementStoreMonthItem,
)
from app.modules.settlement_profit.order_review.calc import load_settings
from app.modules.settlement_profit.order_review.rules import bill_month_of
from app.modules.settlement_profit.store_month.calc import REVIEWED, recalc_store_month
from app.modules.settlement_profit.store_month.recalc_control import is_paused
from app.modules.settlement_profit.store_month.sources import FIRST_MONTH, SOURCE_REF
from app.modules.walmart_bills.models import WalmartBillPeriod


def scope(
    session: Session, *, store_ids: list[str] | None = None, months: list[date] | None = None
) -> list[tuple[str, date]]:
    return scope_with_origin(session, store_ids=store_ids, months=months)[0]


def scope_with_origin(
    session: Session, *, store_ids: list[str] | None = None, months: list[date] | None = None
) -> tuple[list[tuple[str, date]], list[tuple[str, date]]]:
    """返回（全部范围, 只因有旧结果、没有账期才进来的）。两个都按（月, 店铺）排序。"""
    by_period = _period_pairs(session, store_ids=store_ids, months=months)
    by_results = _result_pairs(session, store_ids=store_ids, months=months)
    order = lambda p: (p[1], p[0])  # noqa: E731
    return sorted(by_period | by_results, key=order), sorted(by_results - by_period, key=order)


def _result_pairs(
    session: Session, *, store_ids: list[str] | None, months: list[date] | None
) -> set[tuple[str, date]]:
    """三张结果表里出现过的（店铺, 账单月）：账期撤回后这个月仍要算一次（已结账的月份
    recalc_store_month 自己返回 skipped_closed，不写）。"""
    pairs: set[tuple[str, date]] = set()
    for model in (
        SettlementStoreMonthItem,
        SettlementProfitItemMonth,
        SettlementReconcileStorePeriod,
    ):
        query = (
            select(model.store_id, model.bill_month)
            .distinct()
            .where(model.bill_month >= FIRST_MONTH)
        )
        if store_ids:
            query = query.where(model.store_id.in_(store_ids))
        if months:
            query = query.where(model.bill_month.in_(months))
        pairs.update((store, month) for store, month in session.execute(query).all())
    return pairs


def _period_pairs(
    session: Session, *, store_ids: list[str] | None, months: list[date] | None
) -> set[tuple[str, date]]:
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
    return pairs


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
    # 外部观测和计算内部计数对不上的（店铺:月）：上线票见到就停（终审第 5 轮 P2-02）
    review_count_mismatch: list[str] = field(default_factory=list)


def _reviewed(session: Session, store_id: str, month: date) -> dict:
    item = SettlementStoreMonthItem
    return dict(
        session.execute(
            select(item.id, item.review_status).where(
                item.store_id == store_id,
                item.bill_month == month,
                item.review_status.in_(REVIEWED),
            )
        ).all()
    )


def _status_now(session: Session, ids: list) -> dict:
    if not ids:
        return {}
    item = SettlementStoreMonthItem
    return dict(session.execute(select(item.id, item.review_status).where(item.id.in_(ids))).all())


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
            # 「已审被删」「已审 → 待审」用重算前后对比独立观测一遍（终审第 5 轮 P2-02），
            # 和 recalc_store_month 内部的计数对；在提交 / 回滚之前看
            before = _reviewed(session, store_id, month)
            result = recalc_store_month(
                session, store_id=store_id, bill_month=month, enqueue_layer2=commit
            )
            session.flush()
            now = _status_now(session, list(before))
            observed_deleted = sum(1 for row_id in before if row_id not in now)
            observed_pending = sum(1 for status in now.values() if status == "pending")
            if (observed_deleted, observed_pending) != (
                result.reviewed_deleted,
                result.reviewed_to_pending,
            ):
                report.review_count_mismatch.append(
                    f"{label}:deleted={observed_deleted}/{result.reviewed_deleted}"
                    f",to_pending={observed_pending}/{result.reviewed_to_pending}"
                )
            result.reviewed_deleted = observed_deleted
            result.reviewed_to_pending = observed_pending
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


@dataclass(slots=True)
class CompanyReport:
    months: int = 0
    provisional: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)


def run_company(
    session: Session,
    months: list[date],
    *,
    commit: bool,
    log: Callable[[str], None] = print,
) -> CompanyReport:
    """逐店重算之后，每个账单月跑一次层二（SP-3a，导师回复 57 第 7 条）。

    演练时层一已逐个回滚，层二算的是库里已有的商品行，算完也回滚。只打状态和原因，不打金额。"""
    from app.modules.settlement_profit.store_month.company_cost_calc import recalc_company_month

    report = CompanyReport()
    for month in sorted(set(months)):
        label = month.isoformat()
        try:
            result = recalc_company_month(session, bill_month=month)
            session.flush()
            if commit:
                session.commit()
            else:
                session.rollback()
        except Exception as exc:  # noqa: BLE001 - 逐月跑，记下失败继续
            session.rollback()
            report.failed.append(f"{label}:{type(exc).__name__}")
            log(f"company_failed {label} {type(exc).__name__}")
            continue
        report.months += 1
        report.by_status[result.status] = report.by_status.get(result.status, 0) + 1
        if result.provisional_reasons or result.gaps:
            report.provisional += 1
        reasons = ",".join([*result.provisional_reasons, *result.gaps]) or "-"
        log(
            f"company {result.status} {label} rows={result.rows_written}/{result.rows_unchanged}"
            f" skipped_stores={len(result.stores_skipped)} reasons={reasons}"
        )
    return report
