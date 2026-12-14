"""评价加速器售价（终审 P1-02）：每份快照用它自己快照日的售价。

快照日当天（UTC）结束前最近一次监控的 sale_price，空则 strike_price；
取不到 → None（上层整笔待指定）。
没配测试库就跳过。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.settlement_profit.store_month.sources import snapshot_prices
from app.modules.walmart_monitor.models import (
    RawWalmartMonitorEvent,
    StandardizedWalmartMonitorListingObservation,
)

STORE = "990000000000000072"
A, B, C = "111", "222", "333"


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


def observe(
    session: Session, item: str, at: datetime, sale: str | None, strike: str | None = None
) -> StandardizedWalmartMonitorListingObservation:
    event = RawWalmartMonitorEvent(
        event_id=f"t-{uuid4()}",
        schema_version="walmart-monitor.raw.v1",
        producer_instance_id="t",
        producer_check_id="t",
        captured_at=at,
        requested_provider="t",
        final_outcome="ok",
        target_count=1,
        attempt_count=1,
        raw_hash=hashlib.sha256(uuid4().bytes).hexdigest(),
        payload_bytes=1,
        payload_json={},
    )
    session.add(event)
    session.flush()
    row = StandardizedWalmartMonitorListingObservation(
        raw_event_id=event.id,
        source_account_ref="primary",
        store_id=STORE,
        item_id=item,
        captured_at=at,
        monitor_outcome="ok",
        sale_price_amount=None if sale is None else Decimal(sale),
        strike_price_amount=None if strike is None else Decimal(strike),
        parser_version="t",
    )
    session.add(row)
    session.flush()
    return row


def at(month: int, day: int, hour: int = 12) -> datetime:
    return datetime(2026, month, day, hour, 0, tzinfo=UTC)


def test_each_snapshot_uses_its_own_days_price(session):
    """A 10-05 快照、B 10-20 快照、A 10-12 调价：A 10-05 用调价前的价，B 用 10-20 当天的价；
    A 同月两份快照（调价前后各一份）各用各的价。"""
    observe(session, A, at(9, 28), "40")  # 最早快照日之前的最近一次
    observe(session, A, at(10, 12), "80")  # 调价
    observe(session, B, at(10, 1), "15")
    observe(session, B, at(10, 20, 23), "20")  # 快照日当天（UTC）结束前
    observe(session, B, at(10, 21, 1), "99")  # 快照日之后，不算
    prices = snapshot_prices(
        session,
        store_id=STORE,
        wanted={(A, date(2026, 10, 5)), (A, date(2026, 10, 19)), (B, date(2026, 10, 20))},
    )
    assert prices == {
        (A, date(2026, 10, 5)): Decimal("40"),
        (A, date(2026, 10, 19)): Decimal("80"),
        (B, date(2026, 10, 20)): Decimal("20"),
    }


def test_strike_price_when_sale_is_empty_and_none_when_nothing_before(session):
    observe(session, A, at(10, 3), None, "33")  # 没有 sale_price → strike_price
    observe(session, B, at(10, 25), "10")  # 只有快照日之后的记录
    observe(session, C, at(10, 3), "0")  # 价格 0 不算
    prices = snapshot_prices(
        session,
        store_id=STORE,
        wanted={(A, date(2026, 10, 5)), (B, date(2026, 10, 5)), (C, date(2026, 10, 5))},
    )
    assert prices == {
        (A, date(2026, 10, 5)): Decimal("33"),
        (B, date(2026, 10, 5)): None,
        (C, date(2026, 10, 5)): None,
    }
    assert snapshot_prices(session, store_id=STORE, wanted=set()) == {}


def test_same_moment_records_pick_the_largest_id_every_time(session):
    """审核 P3-1：同一商品同一时刻两条监控记录，取 id 最大的那条，两次计算结果相同。"""
    one = observe(session, A, at(10, 3), "30")
    two = observe(session, A, at(10, 3), "50")
    expected = max((one, two), key=lambda r: str(r.id)).sale_price_amount
    wanted = {(A, date(2026, 10, 5)), (A, date(2026, 10, 3))}
    first = snapshot_prices(session, store_id=STORE, wanted=wanted)
    again = snapshot_prices(session, store_id=STORE, wanted=wanted)
    assert first == again
    assert first[(A, date(2026, 10, 5))] == expected  # 最早快照日之前那一批
    assert first[(A, date(2026, 10, 3))] == expected
    # 两条落在「最早到最晚快照日之间」那次查询里也一样
    spread = {(A, date(2026, 10, 1)), (A, date(2026, 10, 5))}
    ranged = snapshot_prices(session, store_id=STORE, wanted=spread)
    assert ranged == snapshot_prices(session, store_id=STORE, wanted=spread)
    assert ranged == {(A, date(2026, 10, 1)): None, (A, date(2026, 10, 5)): expected}
