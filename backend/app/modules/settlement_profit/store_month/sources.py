"""读数（只读，不写）：账单期、订单行、店铺级账单行、WFS 费用明细、SEM、评价加速器快照与售价、汇率。

账号一律 primary。站外花费按已发布的广告主日报核对，类型只认事实行 ad_type。
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from itertools import groupby
from operator import attrgetter
from typing import Final

from sqlalchemy import and_, func, select, text
from sqlalchemy.orm import Session

from app.modules.integration_sync.ad_store_attribution import StoreSpend, resolve_store_spend
from app.modules.sem_ads.models import WalmartSemPerformanceDaily
from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot, SettlementOrderLine
from app.modules.settlement_profit.order_review.rules import BillRow, bill_month_of
from app.modules.settlement_profit.store_month.reserves import reserve_amounts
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
    line_count: int | None = None
    reserves: tuple[Decimal, ...] | None = ()


def month_periods(
    session: Session, *, store_id: str, bill_month: date, cutoff_day: int, archived=None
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
    from . import archive_recon

    if archived is None:
        archived = {}
    archived.update(
        archive_recon.for_month(
            session, [r for r in rows if bill_month_of(r.report_date, cutoff_day) == bill_month]
        )
    )
    return [
        Period(
            key=row.report_key,
            report_date=row.report_date,
            start=row.period_start_date,
            end=row.period_end_date,
            walmart_payable=archived[row.report_key].total_payable
            if row.report_key in archived
            else row.walmart_total_payable,
            bill_payable=row.payable_amount,
            line_count=row.line_count,
            reserves=reserve_amounts(
                archived[row.report_key].account_rows
                if row.report_key in archived
                else row.walmart_account_rows,
                complete=row.report_key in archived or row.walmart_account_rows_complete,
                currency=row.currency_code,
            ),
        )
        for row in rows
        if bill_month_of(row.report_date, cutoff_day) == bill_month
    ]


def stores_with_periods(session: Session, *, bill_month: date, cutoff_day: int) -> set[str]:
    """这个账单月在回款账期表里有期（有明细）的店铺；口径同 month_periods，一次查全部店。"""
    return {store for store, _ in expected_periods(session, bill_month, cutoff_day, None)}


def expected_periods(
    session: Session, bill_month: date, cutoff_day: int, store_ids: list[str] | None
) -> dict[tuple[str, str], tuple[int, Decimal | None]]:
    return {
        k: (v[0], v[1]) for k, v in period_index(session, bill_month, cutoff_day, store_ids).items()
    }


def period_index(
    session: Session, bill_month: date, cutoff_day: int, store_ids: list[str] | None
) -> dict[tuple[str, str], tuple[int, Decimal | None, date, date | None, date | None]]:
    """只用账期索引检查快照是否齐全，禁止把新账单和旧成本混算。"""
    high = date(
        bill_month.year + (1 if bill_month.month == 12 else 0), bill_month.month % 12 + 1, 28
    )
    p = WalmartBillPeriod
    query = select(
        p.store_id,
        p.report_key,
        p.report_date,
        p.line_count,
        p.walmart_total_payable,
        p.period_start_date,
        p.period_end_date,
    ).where(
        p.source_account_ref == SOURCE_REF,
        p.line_count > 0,
        p.report_date >= bill_month,
        p.report_date <= high,
    )
    if store_ids is not None:
        query = query.where(p.store_id.in_(store_ids))
    from .archive_recon import payable_index

    result = {
        (store, key): (count, payable, day, start, end)
        for store, key, day, count, payable, start, end in session.execute(query)
        if bill_month_of(day, cutoff_day) == bill_month
    }
    payable_index(session, result, SOURCE_REF)
    return result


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


def sem_spend(
    session: Session, *, store_id: str, start: date, end: date
) -> list[tuple[date, str, Decimal]]:
    """SEM 同步表 (日期, ItemID, 花费)；不含 missing_since 的行（同 SEM 页面）。"""
    sem = WalmartSemPerformanceDaily
    rows = session.execute(
        select(sem.report_date, sem.item_id, func.sum(sem.ad_spend))
        .where(
            sem.source_account_ref == SOURCE_REF,
            sem.store_id == store_id,
            sem.report_date >= start,
            sem.report_date <= end,
            sem.missing_since.is_(None),
        )
        .group_by(sem.report_date, sem.item_id)
    ).all()
    return [(day, item, Decimal(spend)) for day, item, spend in rows]


@dataclass(slots=True)
class AdReports:
    spend: list[tuple[date, str, str, Decimal]] = field(default_factory=list)
    covered: set[tuple[date, str]] = field(default_factory=set)
    issues: Counter[date] = field(default_factory=Counter)
    store_only: list[StoreSpend] = field(default_factory=list)


# 一个 SQL 快照内先核对广告主全量，再取本店商品。保留空报表和孤立事实，
# 其他店铺仅参与批次核验和归店冲突检查。第二次查询只读此快照的来源页证据。
# SV 占位需同时满足来源特征、缺 MSKU 和店铺无 Listing，不能全局排除商品号。
_AD_REPORTS = text(
    """
    WITH facts AS (
        SELECT business_date_la, advertiser_id, ad_type,
               nullif(trim(store_id), '') AS store_id,
               CASE WHEN ad_type = 'sv' AND item_id = '1001' AND source_key = item_id
                    AND nullif(trim(msku), '') IS NULL AND ad_item_id IS NULL
                    AND NOT EXISTS (
                        SELECT 1 FROM dim_walmart_listings l
                        WHERE l.source_account_ref = :account AND l.store_id = f.store_id
                          AND l.item_id = f.item_id
                    ) THEN NULL ELSE nullif(trim(item_id), '') END AS item_id,
               source_line_hash, ad_spend_amount, ad_spend_currency_code
        FROM fact_walmart_ad_item_sp_daily f
        WHERE source_account_ref = :account AND business_date_la BETWEEN :start AND :end
          AND (CAST(:billing_adv AS text) IS NULL OR advertiser_id = :billing_adv)
    ), totals AS (
        SELECT business_date_la, advertiser_id, ad_type, count(*) AS actual_rows,
               sum(ad_spend_amount) AS actual_spend,
               count(*) FILTER (WHERE ad_spend_amount IS NULL OR ad_spend_amount < 0
                   OR ad_spend_amount = 'NaN'::numeric
                   OR ad_spend_currency_code IS DISTINCT FROM 'USD') AS invalid,
               count(*) FILTER (WHERE store_id IS NULL AND ad_spend_amount > 0) AS unassigned,
               jsonb_object_agg(source_line_hash, CAST(ad_spend_amount AS text))
                   FILTER (WHERE store_id IS NULL AND ad_spend_amount > 0) AS missing_spend,
               jsonb_object_agg(source_line_hash, CAST(ad_spend_amount AS text))
                   FILTER (WHERE store_id = :store AND item_id IS NULL AND ad_spend_amount > 0)
                   AS direct_spend,
               array_agg(DISTINCT store_id) FILTER (
                   WHERE store_id IS NOT NULL AND item_id IS NOT NULL AND ad_spend_amount > 0
               ) AS witnesses
        FROM facts GROUP BY business_date_la, advertiser_id, ad_type
    ), reports AS (
        SELECT business_date_la, advertiser_id, ad_type, published_at, currency_code,
               row_count, ad_spend_amount, pages, run_id
        FROM gov_walmart_ad_daily_coverage
        WHERE source_account_ref = :account AND business_date_la BETWEEN :start AND :end
          AND (CAST(:billing_adv AS text) IS NULL OR advertiser_id = :billing_adv)
    ), items AS (
        SELECT business_date_la, advertiser_id, ad_type, item_id, sum(ad_spend_amount) AS spend
        FROM facts WHERE store_id = :store AND item_id IS NOT NULL
        GROUP BY business_date_la, advertiser_id, ad_type, item_id
    )
    SELECT business_date_la, advertiser_id, ad_type, published_at, currency_code,
           row_count, ad_spend_amount, coalesce(actual_rows, 0) AS actual_rows,
           coalesce(actual_spend, 0) AS actual_spend, coalesce(invalid, 0) AS invalid,
           coalesce(unassigned, 0) AS unassigned, item_id, spend,
           missing_spend, direct_spend, witnesses, run_id,
           CASE WHEN unassigned > 0 THEN pages END AS pages
    FROM reports FULL JOIN totals USING (business_date_la, advertiser_id, ad_type)
    LEFT JOIN items USING (business_date_la, advertiser_id, ad_type)
    ORDER BY business_date_la, advertiser_id, ad_type, item_id
    """
)


def read_ads(
    session: Session, *, store_id: str, start: date, end: date, advertiser_id: str | None = None
) -> AdReports:
    """核验 #477 发布的每一批。只把本店金额、完整渠道日期和异常数传给计算。"""
    from app.modules.integration_sync.ad_spend_guard import paid_conflicts

    conflicts = paid_conflicts(session, SOURCE_REF, start, end, advertiser_id)
    result = AdReports()
    advertisers: dict[date, set[str]] = defaultdict(set)
    verified: dict[tuple[date, str], set[str]] = defaultdict(set)
    unclassified: set[date] = set()
    witnesses: dict[tuple[date, str], set[str]] = defaultdict(set)
    missing = {}
    rows = session.execute(
        _AD_REPORTS.bindparams(billing_adv=advertiser_id),
        {"account": SOURCE_REF, "store": store_id, "start": start, "end": end},
    )
    batches = groupby(rows, key=attrgetter("business_date_la", "advertiser_id", "ad_type"))
    for (day, advertiser, kind), group in batches:
        if advertiser_id is not None and advertiser != advertiser_id:
            continue
        items = list(group)
        row = items[0]
        advertisers[day].add(advertiser)
        if (day, advertiser, kind) in conflicts:
            result.issues[day] += 1
            continue
        if kind not in ("sp", "sb", "sv"):
            # 旧混拉行无法证明属于哪一类。保留已确认金额，但不能据此宣称当天完整。
            unclassified.add(day)
            result.issues[day] += 1
            continue
        if (
            not advertiser.strip()
            or row.published_at is None
            or row.currency_code != "USD"
            or row.invalid
            or row.actual_rows != row.row_count
            or row.actual_spend != row.ad_spend_amount
        ):
            result.issues[day] += 1
            continue
        witnesses[day, advertiser].update(row.witnesses or ())
        for digest, amount in (row.direct_spend or {}).items():
            result.store_only.append(
                StoreSpend(
                    day, kind, Decimal(amount), digest, "direct", advertiser, store_id, row.run_id
                )
            )
        if row.unassigned:
            if row.missing_spend and len(row.missing_spend) == row.unassigned:
                missing[day, advertiser, kind] = row
            else:
                result.issues[day] += row.unassigned
        else:
            verified[day, kind].add(advertiser)
        for item in items:
            if item.item_id is not None:
                result.spend.append((day, item.item_id, kind, item.spend))
    if missing:
        assigned, pending = resolve_store_spend(
            session, account=SOURCE_REF, store=store_id, batches=missing, witnesses=witnesses
        )
        result.store_only.extend(assigned)
        for key in missing:
            day, advertiser, kind = key
            if pending.get(key):
                result.issues[day] += pending[key]
            else:
                verified[day, kind].add(advertiser)
    result.covered = {
        (day, kind)
        for (day, kind), valid in verified.items()
        if valid == advertisers[day] and day not in unclassified
    }
    from .archive_ads import supplement

    supplement(session, SOURCE_REF, store_id, advertiser_id, unclassified, conflicts, result)
    return result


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
