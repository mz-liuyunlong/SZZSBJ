"""SEM 页面查询（只读）：SEM 账单、SEM 广告活动、数据新鲜度（PR-SEM-1）。

时间粒度：day / week / month / year（周从周一开始，Rocky 2026-12-01）。
币种：USD（默认）/ CNY。人民币按每条数据所在自然月的财务汇率（fx_rates.reader，领星「我的汇率」）
逐月换算后再合计；区间里有月份没有汇率时，人民币金额为空，并在 fx_missing_months 列出这些月份。

SEM 账单（每行 = 时间 × 店铺，Rocky 2026-12-01）：
- 账单扣费 / 返还 = 沃尔玛账单（ods_lingxing_walmart_bill_lines）里「Campaigns / SEM Marketing /
  SEM Marketing Fee」的负数行合计 / 正数行合计，按账单行自己的日期（posted_date）归日、周、月、年。
  记账以这两列为准；返还是公司收入，不分摊到产品。
- 接口扣费 / 返还 = SEM 扣费记录按扣费日期（invoice_date，接口原样日期，不换时区）归，只用来核对；
  差额 = 账单 − 接口。2026-12-01 生产核对：971 个店日里扣费 967、返还 963 个当天对上，
  各店合计相等；对不上的几天是同一笔钱在账单里早或晚记了一天，看月合计。

SEM 广告活动（一行 = 时间 × 店铺 × 广告活动 × 一个商品 ID，Rocky 2026-12-14）：
- 数据来自 SEM 效果报表（ods_walmart_sem_performance_daily），不含 missing_since 的行。
- 点击率 = 点击 / 展示，ROAS = 销售额 / 花费，都按合计重算（分母为 0 时为空）。
- 商品：按「店铺 + 商品 ID」对 Listing 管理当前数据，取 MSKU、本地 SKU、品名（Listing 本地品名）、
  负责人（产品管理负责人，没有再用 Listing 负责人），和 Listing 管理页面显示的一样；
  对不上的 MSKU 用报表自带的 SKU，品名、负责人显示「未匹配」。负责人筛选同样按这个口径。
- 店铺名称只从店铺维表取（store_names，全系统唯一的店铺名称来源，Rocky 2026-12-01）。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy import Date, and_, case, cast, func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.modules.data_pages.models import ListingManagementCurrentMart
from app.modules.data_pages.store_names import store_names
from app.modules.fx_rates.reader import load_usd_cny_rates, month_key
from app.modules.sem_ads.models import WalmartSemBillingRecord, WalmartSemPerformanceDaily
from app.modules.settlement_profit.order_review.recalc_scope import norm_msku
from app.modules.sku_detail.models import LingxingSkuProductInfoCurrent
from app.modules.walmart_bills.models import WalmartBillLine

Granularity = Literal["day", "week", "month", "year"]
Currency = Literal["USD", "CNY"]
SOURCE_REF: Final = "primary"
MAX_RANGE_DAYS: Final = 3 * 366
MAX_PAGE_SIZE: Final = 200

SEM_TRANSACTION_TYPE: Final = "Campaigns"
SEM_DESCRIPTION: Final = "SEM Marketing"
SEM_AMOUNT_TYPE: Final = "SEM Marketing Fee"
ZERO: Final = Decimal("0")


class SemQueryError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


def check_range(start: date, end: date) -> None:
    if end < start:
        raise SemQueryError("SEM_RANGE_INVALID", "结束日期不能早于开始日期")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise SemQueryError("SEM_RANGE_INVALID", "日期区间不能超过 3 年")


def _bucket(column: Any, granularity: Granularity) -> Any:
    if granularity == "day":
        return column
    return cast(func.date_trunc(granularity, column), Date)


def _month(column: Any) -> Any:
    return cast(func.date_trunc("month", column), Date)


def _ratio(numerator: Decimal | int | None, denominator: Decimal | int | None) -> Decimal | None:
    if numerator is None or not denominator:
        return None
    return (Decimal(numerator) / Decimal(denominator)).quantize(Decimal("0.0001"))


def _add(total: Decimal | None, value: Decimal | None) -> Decimal | None:
    return None if total is None or value is None else total + value


class Money:
    """按月换算：USD 原样；CNY 乘当月汇率，没有汇率的月份记下来、金额为空。"""

    def __init__(self, session: Session, currency: Currency) -> None:
        self.currency = currency
        self.rates = load_usd_cny_rates(session) if currency == "CNY" else {}
        self.missing: set[str] = set()

    def convert(self, value: Any, month: date) -> Decimal | None:
        amount = Decimal(value) if value is not None else ZERO
        if self.currency == "USD":
            return amount
        rate = self.rates.get(month_key(month))
        if rate is None:
            if not amount:
                return ZERO
            self.missing.add(month_key(month))
            return None
        return amount * rate


# --------------------------------------------------------------------------- SEM 账单


@dataclass(slots=True)
class BillingSummaryRow:
    period: date
    store_id: str
    store_name: str | None = None
    bill_charge: Decimal | None = ZERO
    bill_refund: Decimal | None = ZERO
    api_charge: Decimal | None = ZERO
    api_refund: Decimal | None = ZERO

    @property
    def bill_net(self) -> Decimal | None:
        return _add(self.bill_charge, self.bill_refund)

    @property
    def charge_diff(self) -> Decimal | None:
        if self.bill_charge is None or self.api_charge is None:
            return None
        return self.bill_charge - self.api_charge

    @property
    def refund_diff(self) -> Decimal | None:
        if self.bill_refund is None or self.api_refund is None:
            return None
        return self.bill_refund - self.api_refund

    def add(self, other: BillingSummaryRow) -> None:
        self.bill_charge = _add(self.bill_charge, other.bill_charge)
        self.bill_refund = _add(self.bill_refund, other.bill_refund)
        self.api_charge = _add(self.api_charge, other.api_charge)
        self.api_refund = _add(self.api_refund, other.api_refund)


@dataclass(slots=True)
class BillingSummary:
    rows: list[BillingSummaryRow]
    totals: BillingSummaryRow | None
    fx_missing_months: list[str]


def billing_summary(
    session: Session,
    *,
    granularity: Granularity,
    start: date,
    end: date,
    currency: Currency = "USD",
    store_ids: list[str] | None = None,
) -> BillingSummary:
    check_range(start, end)
    money = Money(session, currency)
    line = WalmartBillLine
    bill_period = _bucket(line.posted_date, granularity).label("period")
    bill_month = _month(line.posted_date).label("month")
    bill_query = (
        select(
            bill_period,
            bill_month,
            line.store_id,
            func.sum(case((line.amount < 0, line.amount), else_=ZERO)),
            func.sum(case((line.amount > 0, line.amount), else_=ZERO)),
        )
        .where(
            line.source_account_ref == SOURCE_REF,
            line.transaction_type == SEM_TRANSACTION_TYPE,
            line.transaction_description == SEM_DESCRIPTION,
            line.amount_type == SEM_AMOUNT_TYPE,
            line.delete_flag == 0,
            line.missing_since.is_(None),
            line.posted_date.between(start, end),
        )
        .group_by(bill_period, bill_month, line.store_id)
    )
    record = WalmartSemBillingRecord
    api_period = _bucket(record.invoice_date, granularity).label("period")
    api_month = _month(record.invoice_date).label("month")
    api_query = (
        select(
            api_period,
            api_month,
            record.store_id,
            func.sum(case((record.kind == "charge", record.amount), else_=ZERO)),
            func.sum(case((record.kind == "refund", record.amount), else_=ZERO)),
        )
        .where(
            record.source_account_ref == SOURCE_REF,
            record.missing_since.is_(None),
            record.invoice_date.between(start, end),
        )
        .group_by(api_period, api_month, record.store_id)
    )
    if store_ids:
        bill_query = bill_query.where(line.store_id.in_(store_ids))
        api_query = api_query.where(record.store_id.in_(store_ids))
    rows: dict[tuple[date, str], BillingSummaryRow] = {}

    def row_for(period: date, store_id: str) -> BillingSummaryRow:
        return rows.setdefault((period, store_id), BillingSummaryRow(period, store_id))

    for period, month, store_id, charge, refund in session.execute(bill_query):
        row = row_for(period, store_id)
        row.bill_charge = _add(row.bill_charge, money.convert(charge, month))
        row.bill_refund = _add(row.bill_refund, money.convert(refund, month))
    for period, month, store_id, charge, refund in session.execute(api_query):
        row = row_for(period, store_id)
        row.api_charge = _add(row.api_charge, money.convert(charge, month))
        row.api_refund = _add(row.api_refund, money.convert(refund, month))
    names = store_names(session, {key[1] for key in rows})
    for row in rows.values():
        row.store_name = names.get(row.store_id)
    ordered = sorted(rows.values(), key=lambda r: (r.period, r.store_name or "", r.store_id))
    totals = None
    if ordered:
        totals = BillingSummaryRow(period=start, store_id="")
        for row in ordered:
            totals.add(row)
    return BillingSummary(rows=ordered, totals=totals, fx_missing_months=sorted(money.missing))


# --------------------------------------------------------------------------- SEM 广告活动


@dataclass(slots=True)
class Metrics:
    impressions: int = 0
    clicks: int = 0
    ad_spend: Decimal | None = ZERO
    sales: Decimal | None = ZERO

    @property
    def ctr(self) -> Decimal | None:
        return _ratio(self.clicks, self.impressions)

    @property
    def roas(self) -> Decimal | None:
        return _ratio(self.sales, self.ad_spend)

    def add(
        self, impressions: int, clicks: int, spend: Decimal | None, sales: Decimal | None
    ) -> None:
        self.impressions += impressions
        self.clicks += clicks
        self.ad_spend = _add(self.ad_spend, spend)
        self.sales = _add(self.sales, sales)


@dataclass(slots=True)
class CampaignItemRow:
    """一行 = 时间 × 店铺 × 广告活动 × 一个商品 ID（Rocky 2026-12-14：一行只有一个 ItemID，
    同一商品同一天在几个活动里就每个活动各一行）。商品信息按「店铺 + 商品 ID」从 Listing 管理取。"""

    period: date
    store_id: str
    campaign_id: str
    item_id: str
    campaign_name: str | None = None
    report_sku: str | None = None
    metrics: Metrics = field(default_factory=Metrics)
    store_name: str | None = None
    matched: bool = False
    msku: str | None = None
    local_sku: str | None = None
    product_name: str | None = None
    owner: str | None = None


def _spend_key(metrics: Metrics) -> Decimal:
    return metrics.ad_spend if metrics.ad_spend is not None else ZERO


@dataclass(slots=True)
class CampaignPage:
    rows: list[CampaignItemRow]
    total: int
    totals: Metrics
    fx_missing_months: list[str]


def _like(value: str) -> str:
    """包含匹配；用户输入里的 % _ \\ 当普通字符（#381 审核 P3-2）。"""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _owner_keys(pattern: str) -> Any:
    """负责人包含 pattern 的 (店铺, 商品 ID)：产品管理负责人或 Listing 负责人。

    口径同 Listing 管理页面。
    """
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


def campaign_rows(
    session: Session,
    *,
    granularity: Granularity,
    start: date,
    end: date,
    currency: Currency = "USD",
    store_ids: list[str] | None = None,
    campaign: str | None = None,
    sku_or_item: str | None = None,
    owner: str | None = None,
) -> tuple[list[CampaignItemRow], Metrics, list[str]]:
    """数据库按 时间 × 月 × 店铺 × 广告活动 × 商品 汇总一次，逐月换币种后合并成行，排好序返回全部行
    （还没补 Listing 信息）；全部店铺一年约三四万行，量小，排序、分页在内存里做。"""
    check_range(start, end)
    money = Money(session, currency)
    perf = WalmartSemPerformanceDaily
    period = _bucket(perf.report_date, granularity).label("period")
    month = _month(perf.report_date).label("month")
    conditions = [
        perf.source_account_ref == SOURCE_REF,
        perf.missing_since.is_(None),
        perf.report_date.between(start, end),
    ]
    if store_ids:
        conditions.append(perf.store_id.in_(store_ids))
    if campaign:
        value = campaign.strip()
        conditions.append(
            or_(perf.campaign_id == value, perf.campaign_name.ilike(_like(value), escape="\\"))
        )
    if sku_or_item:
        value = sku_or_item.strip()
        conditions.append(
            or_(perf.item_id == value, func.lower(func.btrim(perf.sku)) == value.lower())
        )
    if owner:
        conditions.append(tuple_(perf.store_id, perf.item_id).in_(_owner_keys(owner.strip())))
    grouped = session.execute(
        select(
            period,
            month,
            perf.store_id,
            perf.campaign_id,
            perf.item_id,
            func.max(perf.campaign_name),
            func.max(perf.sku),
            func.sum(perf.impressions),
            func.sum(perf.clicks),
            func.sum(perf.ad_spend),
            func.sum(perf.sales),
        )
        .where(*conditions)
        .group_by(period, month, perf.store_id, perf.campaign_id, perf.item_id)
    ).all()
    rows: dict[tuple[date, str, str, str], CampaignItemRow] = {}
    totals = Metrics()
    for p, m, store_id, campaign_id, item_id, name, sku, imp, clk, spend, sales in grouped:
        imp, clk = int(imp or 0), int(clk or 0)
        spend_c, sales_c = money.convert(spend, m), money.convert(sales, m)
        row = rows.setdefault(
            (p, store_id, campaign_id, item_id),
            CampaignItemRow(p, store_id, campaign_id, item_id),
        )
        row.campaign_name = row.campaign_name or name
        row.report_sku = row.report_sku or sku
        row.metrics.add(imp, clk, spend_c, sales_c)
        totals.add(imp, clk, spend_c, sales_c)
    # 时间倒序 → 店铺 → 花费从高到低 → 活动 → 商品（Rocky 2026-12-01）
    ordered = sorted(
        rows.values(),
        key=lambda r: (r.store_id, -_spend_key(r.metrics), r.campaign_id, r.item_id),
    )
    ordered.sort(key=lambda r: r.period, reverse=True)
    return ordered, totals, sorted(money.missing)


def campaign_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 50,
    **filters: Any,
) -> CampaignPage:
    if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise SemQueryError("SEM_PAGE_INVALID", "分页参数不合格")
    ordered, totals, missing = campaign_rows(session, **filters)
    page_rows = ordered[(page - 1) * page_size : page * page_size]
    attach_details(session, page_rows)
    return CampaignPage(
        rows=page_rows, total=len(ordered), totals=totals, fx_missing_months=missing
    )


def _product_owners(session: Session, local_skus: list[str]) -> dict[str, str]:
    """产品管理（领星产品资料）里本地 SKU 的负责人。"""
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


@dataclass(frozen=True, slots=True)
class _ListingInfo:
    msku: str | None
    local_sku: str | None
    product_name: str | None
    owner: str | None


def _listing_info(
    session: Session, keys: set[tuple[str, str]], report_skus: dict[tuple[str, str], str | None]
) -> dict[tuple[str, str], _ListingInfo]:
    """按（店铺, 商品 ID）取 Listing 管理当前数据：MSKU、本地 SKU、品名（Listing 的本地品名）、
    负责人（产品管理负责人，没有再用 Listing 负责人，同 Listing 管理页面）。
    同一店同一商品 ID 有几条 Listing 时，优先 MSKU 和报表 SKU 相同的那条，其次按 MSKU 取第一条。"""
    if not keys:
        return {}
    listing = ListingManagementCurrentMart
    candidates: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for row in session.execute(
        select(
            listing.store_id,
            listing.item_id,
            listing.msku,
            listing.local_sku,
            listing.local_name,
            listing.owner_ref,
        )
        .where(
            listing.source_account_ref == SOURCE_REF,
            tuple_(listing.store_id, listing.item_id).in_(sorted(keys)),
        )
        .order_by(listing.store_id, listing.item_id, listing.msku)
    ).all():
        candidates[(row.store_id, row.item_id)].append(row)
    chosen: dict[tuple[str, str], Any] = {}
    for key, options in candidates.items():
        wanted = norm_msku(report_skus.get(key))
        exact = [o for o in options if wanted is not None and norm_msku(o.msku) == wanted]
        chosen[key] = (exact or options)[0]
    owners = _product_owners(
        session, sorted({(r.local_sku or "").strip() for r in chosen.values()} - {""})
    )
    result: dict[tuple[str, str], _ListingInfo] = {}
    for key, row in chosen.items():
        local = (row.local_sku or "").strip() or None
        owner = owners.get(local or "") or ((row.owner_ref or "").strip() or None)
        result[key] = _ListingInfo(
            msku=(row.msku or "").strip() or None,
            local_sku=local,
            product_name=(row.local_name or "").strip() or None,
            owner=owner,
        )
    return result


def attach_details(session: Session, rows: list[CampaignItemRow]) -> None:
    """补店铺名（只从店铺维表）和 Listing 信息。

    Listing 对不上的：MSKU 用报表自带的 SKU，matched=False
    （页面和导出里品名、负责人显示「未匹配」）。
    """
    if not rows:
        return
    keys = {(r.store_id, r.item_id) for r in rows}
    report_skus = {(r.store_id, r.item_id): r.report_sku for r in rows}
    infos = _listing_info(session, keys, report_skus)
    names = store_names(session, {r.store_id for r in rows})
    for row in rows:
        row.store_name = names.get(row.store_id)
        info = infos.get((row.store_id, row.item_id))
        if info is None:
            row.matched = False
            row.msku = (row.report_sku or "").strip() or None
            continue
        row.matched = True
        row.msku = info.msku or ((row.report_sku or "").strip() or None)
        row.local_sku = info.local_sku
        row.product_name = info.product_name
        row.owner = info.owner


# --------------------------------------------------------------------------- 数据新鲜度


@dataclass(frozen=True, slots=True)
class SemStore:
    store_id: str
    store_name: str | None


def sem_stores(session: Session) -> list[SemStore]:
    """有 SEM 数据的店铺（账单 SEM 行、接口扣费记录、效果报表任一有数据），名称只从店铺维表取。

    给页面的店铺下拉用：不随当前日期区间变化，没出过数据的店不列（PR #383 审核 P3）。
    """
    line = WalmartBillLine
    record = WalmartSemBillingRecord
    perf = WalmartSemPerformanceDaily
    queries = (
        select(line.store_id).where(
            line.source_account_ref == SOURCE_REF,
            line.transaction_type == SEM_TRANSACTION_TYPE,
            line.transaction_description == SEM_DESCRIPTION,
            line.amount_type == SEM_AMOUNT_TYPE,
            line.delete_flag == 0,
            line.missing_since.is_(None),
        ),
        select(record.store_id).where(
            record.source_account_ref == SOURCE_REF, record.missing_since.is_(None)
        ),
        select(perf.store_id).where(
            perf.source_account_ref == SOURCE_REF, perf.missing_since.is_(None)
        ),
    )
    ids: set[str] = set()
    for query in queries:
        ids.update(session.scalars(query.distinct()).all())
    names = store_names(session, ids)
    stores = [SemStore(store_id=i, store_name=names.get(i)) for i in ids]
    return sorted(stores, key=lambda s: (s.store_name is None, s.store_name or "", s.store_id))


@dataclass(slots=True)
class Freshness:
    latest_report_date: date | None
    latest_invoice_date: date | None
    last_synced_at: datetime | None


def freshness(session: Session) -> Freshness:
    """同步任务的开关、定时、运行记录在任务中心看；这里只给页面提示数据到哪天、最后同步时间。"""
    return Freshness(
        latest_report_date=session.scalar(
            select(func.max(WalmartSemPerformanceDaily.report_date)).where(
                WalmartSemPerformanceDaily.missing_since.is_(None)
            )
        ),
        latest_invoice_date=session.scalar(
            select(func.max(WalmartSemBillingRecord.invoice_date)).where(
                WalmartSemBillingRecord.missing_since.is_(None)
            )
        ),
        last_synced_at=session.scalar(select(func.max(WalmartSemBillingRecord.last_seen_at))),
    )
