"""销售 → 评价加速器查询口径（Rocky 2026-12-14）：一行一快照、Listing 匹配、筛选、统计卡、
快照日售价。

合成数据，日期放在 2031 年。没配测试库时跳过（售价的挑选逻辑另有不连库的用例）。
"""

from __future__ import annotations

import hashlib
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
from app.modules.review_accelerator import service
from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot
from app.modules.walmart_bills.models import WalmartBillLine
from app.modules.walmart_monitor.models import (
    RawWalmartMonitorEvent,
    StandardizedWalmartMonitorListingObservation,
)

ACCOUNT = "primary"
STORE_A = "990000000000000201"
STORE_B = "990000000000000202"
NOW = datetime(2031, 3, 1, tzinfo=UTC)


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


def snap(
    session: Session,
    day: str,
    item: str,
    reviews: int,
    *,
    store: str = STORE_A,
    status: str = "ENROLLED",
    sku: str | None = None,
) -> None:
    session.add(
        ReviewAcceleratorSnapshot(
            source_account_ref=ACCOUNT,
            store_id=store,
            synced_at=NOW,
            row_hash=f"h-{store}-{day}-{item}",
            snapshot_date=date.fromisoformat(day),
            item_id=item,
            sku=sku or f"RAW-{item}",
            status=status,
            reviews_collected=reviews,
            date_range="7DAYS",
        )
    )


def fee(session: Session, day: str, amount: str, *, store: str = STORE_A) -> None:
    posted = date.fromisoformat(day)
    index = len(session.new) + 1
    session.add(
        WalmartBillLine(
            source_account_ref=ACCOUNT,
            store_id=store,
            line_key=f"ra-{day}-{amount}-{index}",
            lx_line_id=str(index),
            report_key="syn-report",
            report_date=posted,
            posted_at=datetime(posted.year, posted.month, posted.day),
            posted_date=posted,
            transaction_type="Service",
            transaction_description="Review Accelerator",
            amount_type="Fee",
            amount=Decimal(amount),
            currency_code="USD",
            delete_flag=0,
            row_hash=f"ra-{day}-{amount}-{index}",
            first_seen_at=NOW,
            last_seen_at=NOW,
        )
    )


def seed(session: Session) -> None:
    snap(session, "2031-01-06", "91", 2)
    snap(session, "2031-01-06", "92", 1, status="COMPLETED")
    snap(session, "2031-01-13", "91", 5)
    snap(session, "2031-01-14", "91", 6)  # 同店同 ISO 周第二份：月合计只认这一份
    snap(session, "2031-01-14", "92", 0, status="COMPLETED")
    snap(session, "2031-02-03", "91", 9)
    snap(session, "2031-01-13", "93", 4, store=STORE_B)
    session.add(
        ListingManagementCurrentMart(
            source_account_ref=ACCOUNT,
            store_id=STORE_A,
            item_id="91",
            msku=" syn-msku-91",
            local_sku="LOC-91",
            local_name="合成品名九一",
            owner_ref="listing-owner",
            tags_json=[],
            calculated_at=NOW,
        )
    )
    session.add(
        LingxingStoreDimension(
            source_account_ref=ACCOUNT,
            platform_code_raw="walmart",
            store_id=STORE_A,
            store_name="SYN-RA-A",
            synced_at=NOW,
        )
    )
    fee(session, "2031-01-20", "-12.50")
    fee(session, "2031-01-21", "2.50")  # 返还冲减
    fee(session, "2031-02-01", "-99.00")
    fee(session, "2031-01-20", "-7.00", store=STORE_B)
    session.flush()


def filters(**kwargs: Any) -> service.Filters:
    base: dict[str, Any] = {"start": date(2031, 1, 1), "end": date(2031, 1, 31)}
    base.update(kwargs)
    return service.Filters(**base)


def test_rows_sorted_one_per_snapshot_with_listing_fields(session: Session) -> None:
    seed(session)
    total, rows = service.page_rows(session, filters(store_ids=[STORE_A]), page=1, page_size=50)
    assert total == 5
    assert [(r.snapshot_date.isoformat(), r.item_id) for r in rows] == [
        ("2031-01-14", "91"),
        ("2031-01-14", "92"),
        ("2031-01-13", "91"),
        ("2031-01-06", "91"),
        ("2031-01-06", "92"),
    ]
    matched, unmatched = rows[0], rows[1]
    assert (matched.matched, matched.msku, matched.local_sku, matched.product_name) == (
        True,
        "syn-msku-91",
        "LOC-91",
        "合成品名九一",
    )
    # 负责人只取产品管理的（Rocky 2026-12-16）：测试库没有产品资料，Listing 表的 owner_ref 不再兜底
    assert matched.owner is None and matched.store_name == "SYN-RA-A"
    assert (unmatched.matched, unmatched.msku, unmatched.product_name) == (False, "RAW-92", None)


def product_owner_table(pairs: dict[str, str]) -> Any:
    """测试库里没有产品资料：用字面量小表顶替「本地 SKU → 产品管理负责人」子查询。"""

    def build(_source_account_ref: str) -> Any:
        parts = [
            select(literal(sku).label("sku"), literal(owner).label("owner"))
            for sku, owner in pairs.items()
        ]
        return union_all(*parts).subquery()

    return build


def test_filters(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(session)
    monkeypatch.setattr(
        listing_info_module,
        "_product_owner_subquery",
        product_owner_table({"LOC-91": "info-owner"}),
    )
    assert service.count_rows(session, filters(status="COMPLETED")) == 2
    assert service.count_rows(session, filters(owner="info-own")) == 3
    assert service.count_rows(session, filters(owner="listing-own")) == 0
    assert service.count_rows(session, filters(sku_or_item="loc-91")) == 3
    assert service.count_rows(session, filters(sku_or_item="RAW-93")) == 1
    assert service.count_rows(session, filters(owner="%")) == 0


def test_summary_cards(session: Session) -> None:
    seed(session)
    card = service.summary(session, filters(store_ids=[STORE_A]))
    assert card.latest_snapshot_date == date(2031, 1, 14)
    assert card.enrolled_items == 1  # 1-14 那天报名中的只有 91
    assert card.week_new_reviews == 6
    # 1 月：1-06 周 2+1、1-13 周只认 1-14（6+0）→ 9；2 月的不算
    assert card.month == "2031-01" and card.month_new_reviews == 9
    assert card.month_fee_usd == Decimal("10.00")
    everyone = service.summary(session, filters())
    assert everyone.month_fee_usd == Decimal("17.00")
    # 两店快照日不同（A 最新 1-14、B 最新 1-13）：各店取自己最新一天，B 不被漏掉
    assert everyone.latest_snapshot_date == date(2031, 1, 14)
    assert everyone.enrolled_items == 2  # A 的 91 + B 的 93
    assert everyone.week_new_reviews == 6 + 0 + 4


def test_cards_pick_each_stores_latest_snapshot_before_filtering(session: Session) -> None:
    """#446 刘云龙 P2-1 / P2-2：商品 95 在 1-13 报名中、1-14 已退出。筛「报名中 + 95」时，
    A 店最新快照是 1-14（只按日期和店铺定），95 在那份里已退出 → 不算报名、不算评论；
    不能先筛掉 1-14 的退出行、再拿 1-13 的旧快照来数。"""
    seed(session)
    snap(session, "2031-01-13", "95", 3)
    snap(session, "2031-01-14", "95", 1, status="WITHDRAWN")
    session.flush()
    card = service.summary(
        session, filters(store_ids=[STORE_A], status="ENROLLED", sku_or_item="95")
    )
    assert card.latest_snapshot_date == date(2031, 1, 14)
    assert card.enrolled_items == 0
    assert card.week_new_reviews == 0
    assert card.month_new_reviews == 0
    # 不加筛选时 1-13 周仍只认 1-14：91 的 6 + 92 的 0 + 95 的 1，加 1-06 周 2 + 1
    plain = service.summary(session, filters(store_ids=[STORE_A]))
    assert plain.enrolled_items == 1 and plain.week_new_reviews == 6 + 0 + 1
    assert plain.month_new_reviews == (2 + 1) + (6 + 0 + 1)


def test_options_list_stores_and_statuses(session: Session) -> None:
    seed(session)
    result = service.options(session)
    ids = [store_id for store_id, _ in result.stores]
    assert STORE_A in ids and STORE_B in ids
    assert {"ENROLLED", "COMPLETED"} <= set(result.statuses)


def raw_event(session: Session, key: str) -> Any:
    """监控观察要挂在一条 RAW 事件上（同一事件同一商品只能一条，所以每次观察一条事件）。"""
    raw = RawWalmartMonitorEvent(
        event_id=f"ra-price-{key}",
        schema_version="walmart-monitor.raw.v1",
        producer_instance_id="syn",
        producer_check_id="syn",
        captured_at=NOW,
        requested_provider="syn",
        final_outcome="ok",
        target_count=1,
        attempt_count=1,
        raw_hash=hashlib.sha256(key.encode()).hexdigest(),
        payload_bytes=2,
        payload_json={},
    )
    session.add(raw)
    session.flush()
    return raw.id


def seed_prices(session: Session) -> None:
    for day, sale in (("2031-01-05", "10.00"), ("2031-01-10", "8.00")):
        session.add(
            StandardizedWalmartMonitorListingObservation(
                raw_event_id=raw_event(session, day),
                source_account_ref=ACCOUNT,
                store_id=STORE_A,
                item_id="91",
                captured_at=datetime.fromisoformat(day).replace(hour=12, tzinfo=UTC),
                monitor_outcome="ok",
                sale_price_amount=Decimal(sale),
                parser_version="syn",
            )
        )
    session.flush()


def test_snapshot_price_and_batched_lookup_give_the_same_rows(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """快照日售价按快照日挑（1-06 用 1-05 的 10、1-13 用 1-10 的 8）；（店铺, 商品 ID）分批查
    （批大小 1）和默认结果一样（#446 审核：导出大批量分批）。"""
    seed(session)
    seed_prices(session)

    def prices() -> list[tuple[str, str, Decimal | None, bool, str | None]]:
        _, rows = service.page_rows(session, filters(store_ids=[STORE_A]), page=1, page_size=50)
        return [(r.snapshot_date.isoformat(), r.item_id, r.price, r.matched, r.owner) for r in rows]

    whole = prices()
    assert ("2031-01-06", "91", Decimal("10.0000"), True, None) in whole
    assert ("2031-01-13", "91", Decimal("8.0000"), True, None) in whole
    assert ("2031-01-06", "92", None, False, None) in whole
    monkeypatch.setattr(listing_info_module, "BATCH_SIZE", 1)
    assert prices() == whole


def test_range_check(session: Session) -> None:
    with pytest.raises(service.ReviewAcceleratorError):
        service.page_rows(
            session, filters(start=date(2031, 2, 1), end=date(2031, 1, 1)), page=1, page_size=50
        )
