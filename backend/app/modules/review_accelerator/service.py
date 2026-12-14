"""销售 → 评价加速器页面查询（只读，Rocky 2026-12-14；decisions.md 2026-12-14 第 10～13 条）。

数据：
- 报名快照 ods_walmart_review_accelerator_snapshots：WFS 费用报表自动拉取的第三类任务，
  每店每周一份；reviews_collected = 快照日前 7 天新增评论数。一行 = 快照日 × 店铺 × 商品。
- 商品信息：按「店铺 + 商品 ID」取 Listing 管理当前数据（MSKU、本地 SKU、本地品名、
  负责人 = 产品管理负责人，没有再用 Listing 负责人），同 Listing 管理页面；
  对不上的 matched = False（页面写「未匹配」），MSKU 用快照 SKU。
- 快照日售价：快照日当天（UTC）结束前最近一次监控记录的 sale_price，空则 strike_price
  （同结算利润分摊用的价）。
- 本月评价加速器费用：沃尔玛账单里 transaction_description = Review Accelerator 的行，
  按账单行日期落月；扣费为负数，页面显示成正数（= −合计）。

统计卡（都按当前筛选）：
- 报名商品数：每家店区间内各自最新一个快照日、状态为报名中（ENROLLED）的商品数；
- 本周新增评论：每家店区间内各自最新一个快照日的新增评论合计；
- 本月新增评论：结束日所在自然月里的快照，同店同 ISO 周只认最新一份（同结算利润口径），
  新增评论相加；
- 本月评价加速器费用：结束日所在自然月。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.modules.data_pages.models import ListingManagementCurrentMart
from app.modules.data_pages.store_names import store_names
from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot
from app.modules.sku_detail.models import LingxingSkuProductInfoCurrent
from app.modules.walmart_bills.models import WalmartBillLine
from app.modules.walmart_monitor.models import StandardizedWalmartMonitorListingObservation

SOURCE_REF: Final = "primary"
MAX_RANGE_DAYS: Final = 3 * 366
MAX_PAGE_SIZE: Final = 200
ENROLLED: Final = "ENROLLED"
FEE_DESCRIPTION: Final = "Review Accelerator"


class ReviewAcceleratorError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Filters:
    start: date
    end: date
    store_ids: list[str] | None = None
    owner: str | None = None
    status: str | None = None
    sku_or_item: str | None = None


def check(filters: Filters) -> None:
    if filters.end < filters.start:
        raise ReviewAcceleratorError("REVIEW_ACC_RANGE_INVALID", "结束日期不能早于开始日期")
    if (filters.end - filters.start).days >= MAX_RANGE_DAYS:
        raise ReviewAcceleratorError("REVIEW_ACC_RANGE_INVALID", "日期区间不能超过 3 年")


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _owner_keys(pattern: str) -> Any:
    """负责人包含 pattern 的（店铺, 商品 ID）：产品管理负责人或 Listing 负责人。"""
    listing = ListingManagementCurrentMart
    product = LingxingSkuProductInfoCurrent
    like = _like(pattern)
    return (
        select(listing.store_id, listing.item_id)
        .outerjoin(
            product,
            and_(
                product.source_account_ref == listing.source_account_ref,
                product.lingxing_sku_code == listing.local_sku,
            ),
        )
        .where(
            listing.source_account_ref == SOURCE_REF,
            or_(
                product.owner_name.ilike(like, escape="\\"),
                listing.owner_ref.ilike(like, escape="\\"),
            ),
        )
    )


def _conditions(filters: Filters) -> list[Any]:
    snap = ReviewAcceleratorSnapshot
    conditions: list[Any] = [
        snap.source_account_ref == SOURCE_REF,
        snap.snapshot_date.between(filters.start, filters.end),
    ]
    if filters.store_ids:
        conditions.append(snap.store_id.in_(filters.store_ids))
    if filters.status:
        conditions.append(snap.status == filters.status)
    if filters.sku_or_item:
        value = filters.sku_or_item.strip()
        listing = ListingManagementCurrentMart
        by_listing_sku = select(listing.store_id, listing.item_id).where(
            listing.source_account_ref == SOURCE_REF,
            or_(
                func.lower(func.btrim(listing.msku)) == value.lower(),
                func.lower(func.btrim(listing.local_sku)) == value.lower(),
            ),
        )
        conditions.append(
            or_(
                snap.item_id == value,
                func.lower(func.btrim(snap.sku)) == value.lower(),
                tuple_(snap.store_id, snap.item_id).in_(by_listing_sku),
            )
        )
    if filters.owner:
        conditions.append(
            tuple_(snap.store_id, snap.item_id).in_(_owner_keys(filters.owner.strip()))
        )
    return conditions


@dataclass(slots=True)
class SnapshotRow:
    snapshot_date: date
    store_id: str
    item_id: str
    snapshot_sku: str | None
    status: str | None
    enrolled_at: datetime | None
    reviews_collected: int | None
    store_name: str | None = None
    matched: bool = False
    msku: str | None = None
    local_sku: str | None = None
    product_name: str | None = None
    owner: str | None = None
    price: Decimal | None = None


def _rows(
    session: Session, filters: Filters, *, limit: int | None, offset: int
) -> list[SnapshotRow]:
    snap = ReviewAcceleratorSnapshot
    statement = (
        select(
            snap.snapshot_date,
            snap.store_id,
            snap.item_id,
            snap.sku,
            snap.status,
            snap.enrolled_at,
            snap.reviews_collected,
        )
        .where(*_conditions(filters))
        # 快照日倒序 → 店铺 → 新增评论从多到少 → 商品
        .order_by(
            snap.snapshot_date.desc(),
            snap.store_id,
            func.coalesce(snap.reviews_collected, 0).desc(),
            snap.item_id,
        )
        .offset(offset)
    )
    if limit is not None:
        statement = statement.limit(limit)
    return [SnapshotRow(*row) for row in session.execute(statement).all()]


def count_rows(session: Session, filters: Filters) -> int:
    snap = ReviewAcceleratorSnapshot
    return int(
        session.scalar(select(func.count()).select_from(snap).where(*_conditions(filters))) or 0
    )


def page_rows(
    session: Session, filters: Filters, *, page: int, page_size: int
) -> tuple[int, list[SnapshotRow]]:
    check(filters)
    if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ReviewAcceleratorError("REVIEW_ACC_PAGE_INVALID", "分页参数不合格")
    total = count_rows(session, filters)
    rows = _rows(session, filters, limit=page_size, offset=(page - 1) * page_size)
    attach_details(session, rows)
    return total, rows


def all_rows(session: Session, filters: Filters, *, limit: int) -> list[SnapshotRow]:
    """导出用：全部行（调用方先用 count_rows 判上限）。"""
    check(filters)
    rows = _rows(session, filters, limit=limit, offset=0)
    attach_details(session, rows)
    return rows


# --------------------------------------------------------------------------- 补商品信息、售价


@dataclass(frozen=True, slots=True)
class _ListingInfo:
    msku: str | None
    local_sku: str | None
    product_name: str | None
    owner: str | None


def _product_owners(session: Session, local_skus: list[str]) -> dict[str, str]:
    if not local_skus:
        return {}
    product = LingxingSkuProductInfoCurrent
    rows = session.execute(
        select(
            product.lingxing_sku_code,
            func.max(func.nullif(func.btrim(product.owner_name), "")),
        )
        .where(
            product.source_account_ref == SOURCE_REF,
            product.lingxing_sku_code.in_(local_skus),
        )
        .group_by(product.lingxing_sku_code)
    ).all()
    return {sku: name for sku, name in rows if sku and name}


def _listing_info(
    session: Session, keys: set[tuple[str, str]]
) -> dict[tuple[str, str], _ListingInfo]:
    """同 SEM 广告活动（sem_ads.service._listing_info）：
    Listing 管理同账号同店同商品 ID 只有一行。"""
    if not keys:
        return {}
    listing = ListingManagementCurrentMart
    chosen = {
        (row.store_id, row.item_id): row
        for row in session.execute(
            select(
                listing.store_id,
                listing.item_id,
                listing.msku,
                listing.local_sku,
                listing.local_name,
                listing.owner_ref,
            ).where(
                listing.source_account_ref == SOURCE_REF,
                tuple_(listing.store_id, listing.item_id).in_(sorted(keys)),
            )
        ).all()
    }
    owners = _product_owners(
        session, sorted({(r.local_sku or "").strip() for r in chosen.values()} - {""})
    )
    result: dict[tuple[str, str], _ListingInfo] = {}
    for key, row in chosen.items():
        local = (row.local_sku or "").strip() or None
        result[key] = _ListingInfo(
            msku=(row.msku or "").strip() or None,
            local_sku=local,
            product_name=(row.local_name or "").strip() or None,
            owner=owners.get(local or "") or ((row.owner_ref or "").strip() or None),
        )
    return result


def _price_history(
    session: Session, pairs: list[tuple[str, str]], cutoff: datetime
) -> dict[tuple[str, str], list[tuple[datetime, Decimal | None]]]:
    """这些商品在 cutoff 之前的全部监控价（按时间升序；sale 空则 strike）。监控表很小，一次读完。"""
    obs = StandardizedWalmartMonitorListingObservation
    history: dict[tuple[str, str], list[tuple[datetime, Decimal | None]]] = defaultdict(list)
    for store, item, at, sale, strike in session.execute(
        select(
            obs.store_id,
            obs.item_id,
            obs.captured_at,
            obs.sale_price_amount,
            obs.strike_price_amount,
        )
        .where(tuple_(obs.store_id, obs.item_id).in_(pairs), obs.captured_at <= cutoff)
        # 同一商品同一时刻多条时按 id 定序，挑价时后者覆盖，两次计算结果一样
        .order_by(obs.store_id, obs.item_id, obs.captured_at, obs.id)
    ).all():
        history[(store, item)].append((at, sale if sale is not None else strike))
    return history


def pick_prices(
    history: dict[tuple[str, str], list[tuple[datetime, Decimal | None]]],
    keys: Iterable[tuple[str, str, date]],
) -> dict[tuple[str, str, date], Decimal | None]:
    """每份快照取它自己快照日当天（UTC）结束前最近一次的价；没有就是空。"""
    out: dict[tuple[str, str, date], Decimal | None] = {}
    for store, item, day in keys:
        limit = datetime.combine(day, time.max, tzinfo=UTC)
        price: Decimal | None = None
        for at, value in history.get((store, item), []):
            stamp = at if at.tzinfo else at.replace(tzinfo=UTC)
            if stamp > limit:
                break
            price = value
        out[(store, item, day)] = price
    return out


def snapshot_prices(
    session: Session, wanted: Iterable[tuple[str, str, date]]
) -> dict[tuple[str, str, date], Decimal | None]:
    """每份快照用它自己快照日的售价（同结算利润分摊口径，主方案 §8.6）。"""
    keys = set(wanted)
    if not keys:
        return {}
    pairs = sorted({(store, item) for store, item, _ in keys})
    cutoff = datetime.combine(max(d for _, _, d in keys), time.max, tzinfo=UTC)
    return pick_prices(_price_history(session, pairs, cutoff), keys)


def attach_details(session: Session, rows: list[SnapshotRow]) -> None:
    if not rows:
        return
    infos = _listing_info(session, {(r.store_id, r.item_id) for r in rows})
    names = store_names(session, {r.store_id for r in rows})
    prices = snapshot_prices(session, ((r.store_id, r.item_id, r.snapshot_date) for r in rows))
    for row in rows:
        row.store_name = names.get(row.store_id)
        row.price = prices.get((row.store_id, row.item_id, row.snapshot_date))
        info = infos.get((row.store_id, row.item_id))
        if info is None:
            row.matched = False
            row.msku = (row.snapshot_sku or "").strip() or None
            continue
        row.matched = True
        row.msku = info.msku or ((row.snapshot_sku or "").strip() or None)
        row.local_sku = info.local_sku
        row.product_name = info.product_name
        row.owner = info.owner


# --------------------------------------------------------------------------- 统计卡


@dataclass(frozen=True, slots=True)
class Summary:
    latest_snapshot_date: date | None
    enrolled_items: int
    week_new_reviews: int
    month: str
    month_new_reviews: int
    month_fee_usd: Decimal


def summary(session: Session, filters: Filters) -> Summary:
    check(filters)
    snap = ReviewAcceleratorSnapshot
    conditions = _conditions(filters)
    latest = session.scalar(select(func.max(snap.snapshot_date)).where(*conditions))
    # 报名商品数、本周新增评论：每家店取它自己区间内最新一个快照日（各店拉取日可能不同一天），
    # 再在这些（店, 日）上数，和本月卡「同店同周取最新」一个思路
    per_store = (
        select(snap.store_id, func.max(snap.snapshot_date).label("day"))
        .where(*conditions)
        .group_by(snap.store_id)
        .subquery()
    )
    on_latest = and_(snap.store_id == per_store.c.store_id, snap.snapshot_date == per_store.c.day)
    enrolled = int(
        session.scalar(
            select(func.count(func.distinct(tuple_(snap.store_id, snap.item_id))))
            .select_from(snap)
            .join(per_store, on_latest)
            .where(*conditions, snap.status == ENROLLED)
        )
        or 0
    )
    week = int(
        session.scalar(
            select(func.coalesce(func.sum(snap.reviews_collected), 0))
            .select_from(snap)
            .join(per_store, on_latest)
            .where(*conditions)
        )
        or 0
    )
    month_start = filters.end.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    month_end = next_month - timedelta(days=1)
    month_filters = Filters(
        start=month_start,
        end=month_end,
        store_ids=filters.store_ids,
        owner=filters.owner,
        status=filters.status,
        sku_or_item=filters.sku_or_item,
    )
    per_snapshot = session.execute(
        select(
            snap.store_id,
            snap.snapshot_date,
            func.coalesce(func.sum(snap.reviews_collected), 0),
        )
        .where(*_conditions(month_filters))
        .group_by(snap.store_id, snap.snapshot_date)
    ).all()
    # 同店同 ISO 周只认最新一份快照（同结算利润分摊口径）
    newest: dict[tuple[str, int, int], tuple[date, int]] = {}
    for store_id, day, total in per_snapshot:
        iso = day.isocalendar()
        key = (store_id, iso[0], iso[1])
        if key not in newest or day > newest[key][0]:
            newest[key] = (day, int(total))
    month_reviews = sum(total for _, total in newest.values())
    return Summary(
        latest_snapshot_date=latest,
        enrolled_items=enrolled,
        week_new_reviews=week,
        month=month_start.strftime("%Y-%m"),
        month_new_reviews=month_reviews,
        month_fee_usd=month_fee(session, month_start, month_end, filters.store_ids),
    )


def month_fee(session: Session, start: date, end: date, store_ids: list[str] | None) -> Decimal:
    """沃尔玛账单里评价加速器扣费（负数）按账单行日期落月，返回正数 = −合计。只按店铺筛，
    账单行没有商品信息，负责人 / 状态 / SKU 筛选不影响这张卡。"""
    line = WalmartBillLine
    conditions = [
        line.source_account_ref == SOURCE_REF,
        line.transaction_description == FEE_DESCRIPTION,
        line.delete_flag == 0,
        line.missing_since.is_(None),
        line.posted_date.between(start, end),
        line.currency_code == "USD",
    ]
    if store_ids:
        conditions.append(line.store_id.in_(store_ids))
    total = session.scalar(select(func.coalesce(func.sum(line.amount), 0)).where(*conditions))
    return -Decimal(total or 0)


# --------------------------------------------------------------------------- 筛选项


@dataclass(frozen=True, slots=True)
class Options:
    stores: list[tuple[str, str | None]]
    statuses: list[str]


def options(session: Session) -> Options:
    snap = ReviewAcceleratorSnapshot
    ids = set(
        session.scalars(
            select(snap.store_id).where(snap.source_account_ref == SOURCE_REF).distinct()
        ).all()
    )
    names = store_names(session, ids)
    stores = sorted(
        ((i, names.get(i)) for i in ids), key=lambda s: (s[1] is None, s[1] or "", s[0])
    )
    statuses = sorted(
        s
        for s in session.scalars(
            select(snap.status).where(snap.source_account_ref == SOURCE_REF).distinct()
        ).all()
        if s
    )
    return Options(stores=list(stores), statuses=statuses)
