"""读数（只读，不写）：账单期、订单行、店铺级账单行、WFS 费用明细、SEM、评价加速器快照与售价、汇率。

账号一律 primary（同订单审核）。广告 SP / SV 的旧系统同步表还没建（导师做）：``read_ads`` 现在返回
``None``（待数据），表到位后导师出小 PR 只改这一个函数。
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Final

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.modules.sem_ads.models import WalmartSemPerformanceDaily
from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot, SettlementOrderLine
from app.modules.settlement_profit.order_review.rules import BillRow, bill_month_of
from app.modules.walmart_bills.models import WalmartBillPeriod
from app.modules.walmart_monitor.models import StandardizedWalmartMonitorListingObservation
from app.modules.wfs_fees.models import WalmartWfsFeeLine, not_superseded

SOURCE_REF: Final = "primary"
FIRST_MONTH: Final = date(2026, 10, 1)  # 结算利润从 2026-10 账单月起（主方案 §0.1）
# 利润账（WFS 费用明细 settlement 来源）不进「其他 WFS 服务费」的类型（主方案 §0.3）
NOT_OTHER_WFS: Final = frozenset(
    {
        "DiscountAdjustment",
        "StorageFee",
        "InboundTransportationFee",
        "InventoryTransferFee",
        "MultiChannelFulfillmentFee",
    }
)
DISPOSAL_TYPES: Final = frozenset({"InventoryDisposalOrder", "RC_InventoryDisposalFee"})
TRANSFER_TYPE: Final = "InventoryTransferFee"


@dataclass(frozen=True, slots=True)
class Period:
    key: str
    report_date: date
    start: date | None
    end: date | None
    walmart_payable: Decimal | None
    bill_payable: Decimal


def month_periods(
    session: Session, *, store_id: str, bill_month: date, cutoff_day: int
) -> list[Period]:
    """这个账单月包含的期：有明细（line_count > 0），账单日按分界日归到这个月。"""
    # 账单日 > 分界日的本月日子，到次月分界日（≤ 28）为止
    low = bill_month
    high = date(
        bill_month.year + (1 if bill_month.month == 12 else 0), bill_month.month % 12 + 1, 28
    )
    period = WalmartBillPeriod
    rows = session.scalars(
        select(period)
        .where(
            period.source_account_ref == SOURCE_REF,
            period.store_id == store_id,
            period.line_count > 0,
            period.report_date >= low,
            period.report_date <= high,
        )
        .order_by(period.report_date, period.report_key)
    ).all()
    return [
        Period(
            key=row.report_key,
            report_date=row.report_date,
            start=row.period_start_date,
            end=row.period_end_date,
            walmart_payable=row.walmart_total_payable,
            bill_payable=row.payable_amount,
        )
        for row in rows
        if bill_month_of(row.report_date, cutoff_day) == bill_month
    ]


def stores_with_periods(session: Session, *, bill_month: date, cutoff_day: int) -> set[str]:
    """这个账单月在回款账期表里有期（有明细）的店铺；口径同 month_periods，一次查全部店。"""
    low = bill_month
    high = date(
        bill_month.year + (1 if bill_month.month == 12 else 0), bill_month.month % 12 + 1, 28
    )
    period = WalmartBillPeriod
    rows = session.execute(
        select(period.store_id, period.report_date).where(
            period.source_account_ref == SOURCE_REF,
            period.line_count > 0,
            period.report_date >= low,
            period.report_date <= high,
        )
    ).all()
    return {store_id for store_id, day in rows if bill_month_of(day, cutoff_day) == bill_month}


def order_lines(
    session: Session, *, store_id: str, period_keys: list[str]
) -> list[SettlementOrderLine]:
    if not period_keys:
        return []
    line = SettlementOrderLine
    return list(
        session.scalars(
            select(line)
            .where(
                line.source_account_ref == SOURCE_REF,
                line.store_id == store_id,
                line.period_key.in_(period_keys),
                line.is_current.is_(True),
            )
            .order_by(line.period_key, line.line_key)
        ).all()
    )


def store_level_rows(rows: Iterable[BillRow]) -> list[BillRow]:
    """订单审核 group_order_rows 丢掉的行。

    categorize 为 store / excluded，或没有订单号（方案 §2）。
    """
    from app.modules.settlement_profit.transaction_types import categorize

    out = []
    for row in rows:
        category = categorize(row.transaction_type, row.transaction_description, row.amount_type)
        order_no = (row.customer_order_no or "").strip() or (row.purchase_order_no or "").strip()
        if category in {"store", "excluded"} or not order_no:
            out.append(row)
    return out


def wfs_lines(
    session: Session, *, store_id: str, period_keys: list[str], fee_source: str
) -> list[WalmartWfsFeeLine]:
    """WFS 费用明细：没被同账期重传顶掉、没有「重传后消失」的原行和分摊子行。"""
    if not period_keys:
        return []
    line = WalmartWfsFeeLine
    return list(
        session.scalars(
            select(line)
            .where(
                line.source_account_ref == SOURCE_REF,
                line.store_id == store_id,
                line.fee_source == fee_source,
                line.report_key.in_(period_keys),
                line.missing_since.is_(None),
                not_superseded(line.extra),
            )
            .order_by(line.report_key, line.line_key)
        ).all()
    )


def latest_storage_period(session: Session, *, store_id: str, before: date) -> str | None:
    """当期没有仓储费报表时用最近一期（主方案 §0.3）。"""
    line = WalmartWfsFeeLine
    return session.scalar(
        select(line.report_key)
        .where(
            line.source_account_ref == SOURCE_REF,
            line.store_id == store_id,
            line.fee_source == "storage",
            line.report_key.is_not(None),
            line.report_date < before,
            line.missing_since.is_(None),
            not_superseded(line.extra),
        )
        .order_by(line.report_date.desc())
        .limit(1)
    )


def sem_spend(
    session: Session, *, store_id: str, start: date, end: date
) -> list[tuple[date, str, Decimal]]:
    """SEM 同步表 (日期, ItemID, 花费)；不含 missing_since 的行（同 SEM 页面）。"""
    sem = WalmartSemPerformanceDaily
    rows = session.execute(
        select(sem.report_date, sem.item_id, func.sum(sem.ad_spend))
        .where(
            sem.store_id == store_id,
            sem.report_date >= start,
            sem.report_date <= end,
            sem.missing_since.is_(None),
        )
        .group_by(sem.report_date, sem.item_id)
    ).all()
    return [(day, item, Decimal(spend or 0)) for day, item, spend in rows]


def read_ads(session: Session, *, store_id: str, start: date, end: date) -> None:
    """广告 SP / SV：旧系统只读同步到新库的表还没建（导师做，回复 38）→ 返回 None = 待数据。

    表到位后改成返回 [(日期, ItemID, 'sp' | 'sv', 花费)]，调用方已按这个形状写好。"""
    del session, store_id, start, end
    return None


def review_snapshots(
    session: Session, *, store_id: str, start: date, end: date
) -> list[ReviewAcceleratorSnapshot]:
    snap = ReviewAcceleratorSnapshot
    return list(
        session.scalars(
            select(snap).where(
                snap.source_account_ref == SOURCE_REF,
                snap.store_id == store_id,
                snap.snapshot_date >= start,
                snap.snapshot_date <= end,
                snap.date_range == "7DAYS",
            )
        ).all()
    )


def _day_end(day: date) -> datetime:
    """快照日当天（UTC）结束；带时区比，不受数据库会话时区影响。"""
    return datetime.combine(day, time.max, tzinfo=UTC)


def snapshot_prices(
    session: Session, *, store_id: str, wanted: Iterable[tuple[str, date]]
) -> dict[tuple[str, date], Decimal | None]:
    """每份快照（商品, 快照日）用自己快照日的售价（终审 P1-02，主方案 §8.6）：
    快照日当天（UTC）结束前最近一次监控的 sale_price，空则 strike_price；取不到或 ≤ 0 → None。

    不逐条查库：一次读「最早快照日结束前每个商品最近一次」，再一次读「最早到最晚快照日之间」的监控记录，
    内存里按快照日挑。"""
    pairs = sorted(set(wanted))
    if not pairs:
        return {}
    items = sorted({item for item, _ in pairs})
    first = _day_end(min(day for _, day in pairs))
    last = _day_end(max(day for _, day in pairs))
    obs = StandardizedWalmartMonitorListingObservation
    columns = (
        obs.item_id,
        obs.captured_at,
        obs.id,
        obs.sale_price_amount,
        obs.strike_price_amount,
    )
    before_first = (
        select(obs.item_id, func.max(obs.captured_at).label("at"))
        .where(obs.store_id == store_id, obs.item_id.in_(items), obs.captured_at <= first)
        .group_by(obs.item_id)
        .subquery()
    )
    rows = list(
        session.execute(
            select(*columns)
            .join(
                before_first,
                and_(obs.item_id == before_first.c.item_id, obs.captured_at == before_first.c.at),
            )
            .where(obs.store_id == store_id)
            .order_by(obs.captured_at, obs.id)
        ).all()
    )
    rows += session.execute(
        select(*columns)
        .where(
            obs.store_id == store_id,
            obs.item_id.in_(items),
            obs.captured_at > first,
            obs.captured_at <= last,
        )
        .order_by(obs.captured_at, obs.id)
    ).all()
    # 按（时间, id）排；同一时刻多条取 id 最大的那条（后者覆盖），两次重算结果一定相同（审核 P3-1）
    seen: dict[str, list[tuple[datetime, str, Decimal | None]]] = {item: [] for item in items}
    for item_id, captured_at, row_id, sale, strike in rows:
        price = sale if sale is not None else strike
        seen[item_id].append(
            (captured_at, str(row_id), Decimal(price) if price is not None else None)
        )
    for history in seen.values():
        history.sort(key=lambda entry: (entry[0], entry[1]))
    out: dict[tuple[str, date], Decimal | None] = {}
    for item, day in pairs:
        history = seen[item]
        index = bisect_right([at for at, _, _ in history], _day_end(day)) - 1
        price = history[index][2] if index >= 0 else None
        out[(item, day)] = price if price is not None and price > 0 else None
    return out
