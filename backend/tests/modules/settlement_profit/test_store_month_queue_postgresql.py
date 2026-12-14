"""结算利润重算队列（迁移 0121）：去重、短时合并、领取与收尾、暂停不领。

合成数据；没配隔离库就跳过。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.settlement_profit.models import (
    STORE_MONTH_CONTROL_KEY,
    OpsSettlementRecalcControl,
    StoreMonthRecalcQueue,
)
from app.modules.settlement_profit.store_month import recalc_queue as q

NOW = datetime(2026, 11, 20, 2, 0, tzinfo=UTC)
MONTH = date(2026, 10, 1)
STORE = "990000000000000072"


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


def _row(session: Session, store: str = STORE) -> StoreMonthRecalcQueue:
    session.expire_all()
    return session.scalars(
        select(StoreMonthRecalcQueue).where(
            StoreMonthRecalcQueue.store_id == store, StoreMonthRecalcQueue.bill_month == MONTH
        )
    ).one()


def test_enqueue_dedupes_and_debounces(session):
    assert q.enqueue(session, pairs=[(STORE, MONTH), (STORE, MONTH)], reason="t", now=NOW) == 1
    q.enqueue(session, pairs=[(STORE, MONTH)], reason="t2", now=NOW + timedelta(seconds=30))
    row = _row(session)
    assert row.generation == 2 and row.requested_count == 2
    assert row.not_before == NOW + q.DEBOUNCE  # 已在排队的不推迟更早的到点时间
    assert q.enqueue(session, pairs=[(STORE, date(2026, 10, 2))], reason="bad", now=NOW) == 0


def test_all_stores_row_is_one_per_month(session):
    for _ in range(10):
        q.enqueue_all_stores(session, bill_month=MONTH, reason="layer1", now=NOW)
    row = _row(session, "*")
    assert row.generation == 10 and row.status == "queued"


def test_claim_waits_for_debounce_then_finish_requeues_on_new_generation(session):
    q.enqueue(session, pairs=[(STORE, MONTH)], reason="t", now=NOW)
    session.commit()  # 测试库：提交的是保存点，外层事务最后回滚
    assert q.claim_next(session, now=NOW, pause_guard=False) is None  # 还没到点
    claim = q.claim_next(session, now=NOW + q.DEBOUNCE, pause_guard=False)
    assert claim is not None and claim.store_id == STORE
    q.enqueue(session, pairs=[(STORE, MONTH)], reason="again", now=NOW + q.DEBOUNCE)
    session.commit()
    assert q.finish(session, claim, now=NOW + q.DEBOUNCE) == "requeued"
    claim = q.claim_next(session, now=NOW + 2 * q.DEBOUNCE, pause_guard=False)
    assert claim is not None and q.finish(session, claim) == "done"
    assert _row(session).status == "done"


def test_stale_token_is_lost_and_paused_is_not_claimed(session):
    q.enqueue(session, pairs=[(STORE, MONTH)], reason="t", now=NOW, due_now=True)
    session.commit()
    claim = q.claim_next(session, now=NOW, pause_guard=False)
    assert claim is not None
    # 租约过期被别的 worker 重取：旧 token 收尾 → lost，不改行
    again = q.claim_next(
        session, now=NOW + q.RUNNING_LEASE + timedelta(seconds=1), pause_guard=False
    )
    assert again is not None and again.token != claim.token
    assert q.finish(session, claim) == "lost"
    assert q.finish(session, again) == "done"
    control = session.get(OpsSettlementRecalcControl, STORE_MONTH_CONTROL_KEY)
    if control is None:
        control = OpsSettlementRecalcControl(control_key=STORE_MONTH_CONTROL_KEY, paused=True)
        session.add(control)
    control.paused = True
    q.enqueue(session, pairs=[(STORE, MONTH)], reason="t", now=NOW, due_now=True)
    session.commit()
    assert q.claim_next(session, now=NOW + timedelta(hours=1)) is None
