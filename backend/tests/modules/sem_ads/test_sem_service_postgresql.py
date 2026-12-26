"""SEM 页面查询（sem_ads.service）口径（#381 审核 P2-2）：
归桶、逐月汇率、店铺名、商品匹配、筛选、排序分页。

合成数据，日期放在 2031 年，避开测试库里可能已有的数据。没配测试库时跳过。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, literal, select, union_all
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.data_pages import listing_info as listing_info_module
from app.modules.data_pages.models import LingxingStoreDimension, ListingManagementCurrentMart
from app.modules.data_pages.store_names import store_names
from app.modules.fx_rates.models import LingxingFxRate
from app.modules.sem_ads import service
from app.modules.sem_ads.models import WalmartSemBillingRecord, WalmartSemPerformanceDaily
from app.modules.walmart_bills.models import WalmartBillLine

ACCOUNT = "primary"
STORE_A = "990000000000000101"
STORE_B = "990000000000000102"
NOW = datetime(2031, 3, 1, tzinfo=UTC)
SEM = ("Campaigns", "SEM Marketing", "SEM Marketing Fee")


@pytest.fixture
def session() -> Iterator[Session]:
    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
        transaction.rollback()
    engine.dispose()


def bill_line(
    session: Session,
    day: str,
    amount: str,
    *,
    store: str = STORE_A,
    kind: tuple[str, str, str] = SEM,
    missing: bool = False,
) -> None:
    posted = date.fromisoformat(day)
    index = len(session.new) + 1
    session.add(
        WalmartBillLine(
            source_account_ref=ACCOUNT,
            store_id=store,
            line_key=f"syn-{day}-{amount}-{index}",
            lx_line_id=str(index),
            report_key="syn-report",
            report_date=posted,
            posted_at=datetime(posted.year, posted.month, posted.day),
            posted_date=posted,
            transaction_type=kind[0],
            transaction_description=kind[1],
            amount_type=kind[2],
            amount=Decimal(amount),
            currency_code="USD",
            delete_flag=0,
            row_hash=f"h-{day}-{amount}-{index}",
            first_seen_at=NOW,
            last_seen_at=NOW,
            missing_since=NOW if missing else None,
        )
    )


def api_record(session: Session, day: str, amount: str, *, store: str = STORE_A) -> None:
    invoice = date.fromisoformat(day)
    session.add(
        WalmartSemBillingRecord(
            source_account_ref=ACCOUNT,
            store_id=store,
            store_code="SYN01" if store == STORE_A else "SYN02",
            invoice_at=datetime(invoice.year, invoice.month, invoice.day, 8, len(session.new)),
            invoice_date=invoice,
            billing_date_from=invoice,
            billing_date_to=invoice,
            amount=Decimal(amount),
            kind="refund" if Decimal(amount) > 0 else "charge",
            currency_code="USD",
            status="SUCCESS",
            payment_mode="SETTLEMENT",
            row_hash=f"h{len(session.new)}",
            first_seen_at=NOW,
            last_seen_at=NOW,
        )
    )


def perf(
    session: Session,
    day: str,
    campaign: str,
    item: str,
    sku: str,
    spend: str,
    *,
    missing: bool = False,
) -> None:
    session.add(
        WalmartSemPerformanceDaily(
            source_account_ref=ACCOUNT,
            store_id=STORE_A,
            store_code="SYN01",
            report_date=date.fromisoformat(day),
            campaign_id=campaign,
            campaign_name=f"syn-campaign-{campaign}",
            sku=sku,
            item_id=item,
            impressions=100,
            clicks=4,
            ad_spend=Decimal(spend),
            sales=Decimal(spend) * 3,
            row_hash=f"h-{day}-{campaign}-{item}",
            first_seen_at=NOW,
            last_seen_at=NOW,
            missing_since=NOW if missing else None,
        )
    )


def store_dim(session: Session, store: str, name: str) -> None:
    session.add(
        LingxingStoreDimension(
            source_account_ref=ACCOUNT,
            platform_code_raw="walmart",
            store_id=store,
            store_name=name,
            synced_at=NOW,
        )
    )


def seed_billing(session: Session) -> None:
    bill_line(session, "2031-01-31", "-10.00")
    bill_line(session, "2031-02-01", "-5.00")
    bill_line(session, "2031-02-01", "2.00")
    bill_line(session, "2031-02-01", "-99.00", missing=True)  # 已缺失：不算
    bill_line(session, "2031-02-01", "50.00", kind=("Sale", "Purchase", "Product Price"))
    api_record(session, "2031-01-31", "-10.00")
    api_record(session, "2031-02-02", "2.00")
    api_record(session, "2031-02-03", "-1.00", store=STORE_B)
    store_dim(session, STORE_A, "SYN01-合成店")
    session.flush()


def rows_by(summary: service.BillingSummary) -> dict[tuple[date, str], service.BillingSummaryRow]:
    return {(r.period, r.store_id): r for r in summary.rows}


def summary(session: Session, granularity: Any, currency: Any = "USD") -> service.BillingSummary:
    return service.billing_summary(
        session,
        granularity=granularity,
        start=date(2031, 1, 1),
        end=date(2031, 2, 28),
        currency=currency,
        store_ids=[STORE_A, STORE_B],
    )


def test_billing_day_buckets_use_posted_date_and_invoice_date(session: Session) -> None:
    seed_billing(session)
    rows = rows_by(summary(session, "day"))
    jan31 = rows[(date(2031, 1, 31), STORE_A)]
    assert (jan31.bill_charge, jan31.api_charge, jan31.charge_diff) == (
        Decimal("-10.00"),
        Decimal("-10.00"),
        Decimal("0"),
    )
    feb1 = rows[(date(2031, 2, 1), STORE_A)]
    assert (feb1.bill_charge, feb1.bill_refund, feb1.bill_net) == (
        Decimal("-5.00"),
        Decimal("2.00"),
        Decimal("-3.00"),
    )
    assert feb1.api_refund == 0 and feb1.refund_diff == Decimal("2.00")
    feb2 = rows[(date(2031, 2, 2), STORE_A)]
    assert (feb2.bill_refund, feb2.api_refund, feb2.refund_diff) == (0, Decimal("2.00"), -2)
    # 店铺名只从维表取：A 有名，B 维表里没有 → 空
    assert feb1.store_name == "SYN01-合成店"
    assert rows[(date(2031, 2, 3), STORE_B)].store_name is None


def test_billing_month_and_week_buckets(session: Session) -> None:
    seed_billing(session)
    month = rows_by(summary(session, "month"))
    feb = month[(date(2031, 2, 1), STORE_A)]
    assert (feb.bill_charge, feb.bill_refund, feb.api_refund, feb.refund_diff) == (
        Decimal("-5.00"),
        Decimal("2.00"),
        Decimal("2.00"),
        Decimal("0"),
    )
    assert month[(date(2031, 1, 1), STORE_A)].bill_charge == Decimal("-10.00")
    # 周从周一开始：01-31（五）、02-01（六）、02-02（日）同属 01-27 那一周；02-03（一）是下一周
    week = rows_by(summary(session, "week"))
    assert set(week) == {(date(2031, 1, 27), STORE_A), (date(2031, 2, 3), STORE_B)}
    first = week[(date(2031, 1, 27), STORE_A)]
    assert (first.bill_charge, first.api_charge, first.api_refund) == (
        Decimal("-15.00"),
        Decimal("-10.00"),
        Decimal("2.00"),
    )


def test_cny_uses_each_months_rate_and_lists_missing_months(session: Session) -> None:
    seed_billing(session)
    session.add(
        LingxingFxRate(
            rate_month="2031-01", currency_code="USD", my_rate=Decimal("7"), source="seed"
        )
    )
    session.flush()
    result = summary(session, "month", "CNY")
    rows = rows_by(result)
    assert rows[(date(2031, 1, 1), STORE_A)].bill_charge == Decimal("-70.00")
    feb = rows[(date(2031, 2, 1), STORE_A)]
    assert feb.bill_charge is None and feb.bill_net is None and feb.charge_diff is None
    assert result.fx_missing_months == ["2031-02"]
    assert result.totals is not None and result.totals.bill_charge is None
    usd = summary(session, "month")
    assert usd.fx_missing_months == []
    assert usd.totals is not None and usd.totals.bill_charge == Decimal("-15.00")


def test_store_names_come_only_from_the_store_dimension(session: Session) -> None:
    store_dim(session, STORE_A, "SYN01-合成店")
    session.flush()
    assert store_names(session, [STORE_A, STORE_B, ""]) == {STORE_A: "SYN01-合成店"}


def seed_campaigns(session: Session) -> None:
    perf(session, "2031-01-10", "9001", "90000001", "SYN-SKU-1", "3.00")
    perf(session, "2031-01-10", "9001", "90000002", "SYN-SKU-2", "1.00")
    perf(session, "2031-01-10", "9002", "90000001", "SYN-SKU-1", "5.00")
    perf(session, "2031-01-10", "9003", "90000001", "SYN-SKU-1", "100.00", missing=True)
    perf(session, "2031-01-11", "9001", "90000001", "SYN-SKU-1", "2.00")
    session.add(
        ListingManagementCurrentMart(
            source_account_ref=ACCOUNT,
            store_id=STORE_A,
            item_id="90000001",
            msku=" syn-sku-1",
            local_sku="LOC-SYN-1",
            local_name="合成本地品名",
            owner_ref="listing-owner",
            tags_json=[],
            calculated_at=NOW,
        )
    )
    store_dim(session, STORE_A, "SYN01-合成店")
    session.flush()


def product_owner_table(pairs: dict[str, str]) -> Any:
    """测试库里没有产品资料（它挂着身份索引、快照、同步运行几张表）：用一张字面量小表顶替
    「本地 SKU → 产品管理负责人」子查询，筛选走的还是同一段 SQL。"""

    def build(_source_account_ref: str) -> Any:
        parts = [
            select(literal(sku).label("sku"), literal(owner).label("owner"))
            for sku, owner in pairs.items()
        ]
        return union_all(*parts).subquery()

    return build


def page(session: Session, **kwargs: Any) -> service.CampaignPage:
    return service.campaign_page(
        session,
        granularity="day",
        start=date(2031, 1, 1),
        end=date(2031, 1, 31),
        store_ids=[STORE_A],
        **kwargs,
    )


def keys(rows: list[service.CampaignItemRow]) -> list[tuple[date, str, str]]:
    return [(r.period, r.campaign_id, r.item_id) for r in rows]


def test_campaigns_one_item_per_row_sorted_paged_and_exclude_missing(session: Session) -> None:
    """一行 = 时间 × 店铺 × 活动 × 商品（Rocky 2026-12-14）；同一商品同一天在两个活动里各一行。"""
    seed_campaigns(session)
    first = page(session, page=1, page_size=2)
    assert first.total == 4
    assert keys(first.rows) == [
        (date(2031, 1, 11), "9001", "90000001"),
        (date(2031, 1, 10), "9002", "90000001"),
    ]
    assert first.totals.ad_spend == Decimal("11.00")
    second = page(session, page=2, page_size=2)
    assert keys(second.rows) == [
        (date(2031, 1, 10), "9001", "90000001"),
        (date(2031, 1, 10), "9001", "90000002"),
    ]
    row = second.rows[0]
    assert row.metrics.ad_spend == Decimal("3.00") and row.store_name == "SYN01-合成店"
    assert row.metrics.ctr == Decimal("0.0400") and row.metrics.roas == Decimal("3.0000")


def test_rows_take_listing_fields_by_store_and_item_id(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """按「店铺 + 商品 ID」对 Listing 管理：MSKU、本地 SKU、本地品名、负责人；对不上的标未匹配，
    MSKU 用报表自带的 SKU。负责人只取产品管理的，不用 Listing 表自己的 owner_ref 兜底
    （Rocky 2026-12-16，#444 刘云龙 P2-1）。"""
    seed_campaigns(session)
    matched, unmatched = page(session, page=2, page_size=2).rows
    assert matched.matched is True
    assert (matched.msku, matched.local_sku, matched.product_name, matched.owner) == (
        "syn-sku-1",
        "LOC-SYN-1",
        "合成本地品名",
        None,
    )
    assert unmatched.matched is False
    assert (unmatched.msku, unmatched.local_sku, unmatched.product_name, unmatched.owner) == (
        "SYN-SKU-2",
        None,
        None,
        None,
    )
    monkeypatch.setattr(
        listing_info_module,
        "product_owners",
        lambda _session, skus, **_kw: (
            {"LOC-SYN-1": "info-owner"} if "LOC-SYN-1" in set(skus) else {}
        ),
    )
    assert page(session, page=2, page_size=2).rows[0].owner == "info-owner"


def test_listing_lookup_in_batches_gives_the_same_rows(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """导出 5 万行时（店铺, 商品 ID）分批查（#444 审核 P2）：批大小 1 和默认结果一样。"""
    seed_campaigns(session)
    whole = [(r.item_id, r.matched, r.local_sku) for r in page(session, page_size=50).rows]
    monkeypatch.setattr(listing_info_module, "BATCH_SIZE", 1)
    batched = [(r.item_id, r.matched, r.local_sku) for r in page(session, page_size=50).rows]
    assert batched == whole and any(m for _, m, _ in whole)


def test_campaign_filters(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_campaigns(session)
    monkeypatch.setattr(
        listing_info_module,
        "_product_owner_subquery",
        product_owner_table({"LOC-SYN-1": "info-owner"}),
    )
    by_owner = page(session, owner="info-own")
    assert {r.item_id for r in by_owner.rows} == {"90000001"}
    assert by_owner.total == 3
    # Listing 表自己的负责人不再参与筛选（和显示同一口径）
    assert page(session, owner="listing-own").total == 0
    by_sku = page(session, sku_or_item="syn-sku-2")
    assert keys(by_sku.rows) == [(date(2031, 1, 10), "9001", "90000002")]
    by_item = page(session, sku_or_item="90000002")
    assert by_item.total == 1
    # 页面显示的本地 SKU、Listing MSKU 也能搜（去空格、不分大小写；#444 刘云龙 P2-2）
    by_local = page(session, sku_or_item=" loc-syn-1 ")
    assert {r.item_id for r in by_local.rows} == {"90000001"} and by_local.total == 3
    assert page(session, sku_or_item="LOC-SYN").total == 0  # 整串一致，不是包含
    by_campaign = page(session, campaign="campaign-9002")
    assert [r.campaign_id for r in by_campaign.rows] == ["9002"]
    # % 当普通字符，不是"匹配全部"
    assert page(session, campaign="%").total == 0
    assert page(session, owner="%").total == 0


def test_campaign_rows_returns_all_rows_for_export(session: Session) -> None:
    seed_campaigns(session)
    rows, totals, missing = service.campaign_rows(
        session, granularity="month", start=date(2031, 1, 1), end=date(2031, 1, 31)
    )
    # 按月：1 月 9001×90000001 两天合成一行（3 + 2 = 5），和 9002 花费相同时按活动号排
    assert keys(rows) == [
        (date(2031, 1, 1), "9001", "90000001"),
        (date(2031, 1, 1), "9002", "90000001"),
        (date(2031, 1, 1), "9001", "90000002"),
    ]
    assert rows[0].metrics.ad_spend == Decimal("5.00")
    assert totals.ad_spend == Decimal("11.00") and missing == []
    service.attach_details(session, rows)
    assert all(r.store_name == "SYN01-合成店" for r in rows)


def test_sem_stores_lists_stores_with_any_sem_data(session: Session) -> None:
    """店铺下拉：账单 SEM 行、接口扣费记录、效果报表任一有数据的店。

    已缺失的行不算；名称只从店铺维表取。
    """
    seed_billing(session)  # STORE_A：账单 + 接口；STORE_B：只有接口扣费记录
    perf(session, "2031-01-10", "9001", "90000001", "SYN-SKU-1", "3.00")  # STORE_A 效果报表
    other = "990000000000000103"  # 只有已缺失的 SEM 行和非 SEM 行：不列
    bill_line(session, "2031-02-01", "-7.00", store=other, missing=True)
    bill_line(
        session, "2031-02-01", "8.00", store=other, kind=("Sale", "Purchase", "Product Price")
    )
    store_dim(session, other, "SYN03-合成店")
    session.flush()
    stores = service.sem_stores(session)
    assert [(s.store_id, s.store_name) for s in stores] == [
        (STORE_A, "SYN01-合成店"),
        (STORE_B, None),
    ]


def test_store_options_preserve_single_sources_and_exclusions(session: Session) -> None:
    bill_line(session, "2030-05-01", "-1.00", store=STORE_B)
    bill_line(session, "2030-05-02", "-1.00", store=STORE_B)
    perf(session, "2031-01-10", "9001", "90000001", "SYN-SKU-1", "3.00")
    excluded = "990000000000000105"
    bill_line(session, "2030-05-03", "-1.00", store=excluded)
    session.flush()
    row = session.scalars(select(WalmartBillLine).where(WalmartBillLine.store_id == excluded)).one()
    row.delete_flag = 1
    session.flush()
    assert [s.store_id for s in service.sem_stores(session)] == [STORE_A, STORE_B]
    row.delete_flag = 0
    row.source_account_ref = "other"
    session.flush()
    assert [s.store_id for s in service.sem_stores(session)] == [STORE_A, STORE_B]
