"""订单审核按范围重算 + 重算队列（#377 终审）。合成数据；没配隔离库就跳过。

- affected_periods：只返回当前版本订单行里对得上 (店铺, MSKU) / (店铺, 订单号) 的期。
- 队列：连续投递合并成一次；算的时候又投递会再算一次、不漏；出错置 failed、再投递回到 queued；
  running 超过租约可重取；被重取后旧 worker 的 claim_token 对不上，不能再改这行。
- 真实并发：两条独立连接各自提交，SKIP LOCKED 下不会拿到同一行；两个线程同时扫，每期只算一次。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, create_engine, delete, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.settlement_profit.models import (
    RECALC_CONTROL_KEY,
    OpsSettlementRecalcControl,
    SettlementOrderLine,
    SettlementRecalcQueue,
)
from app.modules.settlement_profit.order_review import recalc_queue
from app.modules.settlement_profit.order_review.recalc_scope import AffectedKeys, affected_periods
from app.modules.walmart_bills.models import WalmartBillLine

ACCOUNT = "primary"
STORE_A = "990000000000000001"
STORE_B = "990000000000000002"
P1, P2 = "2026-11-03", "2026-11-17"


@pytest.fixture
def engine() -> Iterator[Engine]:
    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def due_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """重算修复 P0-03 的短时合并（入队 2 分钟后才可领）单独有用例；其余用例入队即可领。"""
    monkeypatch.setattr(recalc_queue, "DEBOUNCE", timedelta(days=-3650))


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
        transaction.rollback()


def add_line(
    session: Session,
    store: str,
    period: str,
    *,
    msku: str | None,
    order: str = "900000000000000001",
    current: bool = True,
    version: int = 1,
) -> None:
    session.add(
        SettlementOrderLine(
            source_account_ref=ACCOUNT,
            store_id=store,
            period_key=period,
            bill_month=date(2026, 11, 1),
            line_key=f"{store}-{period}-{order}-{msku}-{version}",
            is_current=current,
            line_kind="sale",
            fulfillment_type="wfs",
            platform_order_no=order,
            order_line_no="1",
            msku=msku,
            calc_version=version,
            content_hash="0" * 64,
        )
    )
    session.flush()


Pairs = tuple[tuple[str | None, str], ...]


def keys(*, mskus: Pairs = (), orders: Pairs = ()) -> AffectedKeys:
    out = AffectedKeys()
    for store, msku in mskus:
        out.add(store, mskus=[msku])
    for store, order in orders:
        out.add(store, orders=[order])
    return out


def periods(session: Session, scope: AffectedKeys) -> list[tuple[str, str]]:
    return affected_periods(session, source_account_ref=ACCOUNT, keys=scope)


def test_one_store_write_only_hits_that_store(session: Session) -> None:
    add_line(session, STORE_A, P1, msku="SYN-001")
    add_line(session, STORE_B, P1, msku="SYN-001")
    # 店铺 A 的 MSKU（大小写、空格不同也能对上）只命中店铺 A
    assert periods(session, keys(mskus=((STORE_A, " syn-001 "),))) == [(STORE_A, P1)]
    # 店铺没认出（成本计价流水 unmapped）= 任何店铺
    assert periods(session, keys(mskus=((None, "SYN-001"),))) == [(STORE_A, P1), (STORE_B, P1)]


def test_one_msku_only_hits_periods_that_contain_it(session: Session) -> None:
    add_line(session, STORE_A, P1, msku="SYN-001")
    add_line(session, STORE_A, P2, msku="SYN-002", order="900000000000000002")
    # 旧版本（不是当前）里有这个 MSKU 也不算
    add_line(session, STORE_A, P2, msku="SYN-001", current=False, version=9)
    assert periods(session, keys(mskus=((STORE_A, "SYN-001"),))) == [(STORE_A, P1)]
    assert periods(session, keys(orders=((STORE_A, "900000000000000002"),))) == [(STORE_A, P2)]
    assert periods(session, keys(mskus=((STORE_A, "SYN-404"),))) == []
    assert periods(session, AffectedKeys()) == []


def add_bill_line(session: Session, store: str, *, customer: str, purchase: str) -> None:
    """合成账单行：只填 affected_periods 用到的客户订单号 / 采购单号和必填列。"""
    now = datetime(2026, 11, 20, tzinfo=UTC)
    session.add(
        WalmartBillLine(
            source_account_ref=ACCOUNT,
            store_id=store,
            line_key=f"{store}-{customer}-{purchase}",
            lx_line_id="1",
            report_key=P1,
            report_date=date(2026, 11, 3),
            posted_at=datetime(2026, 10, 20, 12, 0),
            posted_date=date(2026, 10, 20),
            amount=Decimal("1"),
            currency_code="USD",
            customer_order_no=customer,
            purchase_order_no=purchase,
            delete_flag=0,
            row_hash="0" * 64,
            first_seen_at=now,
            last_seen_at=now,
        )
    )
    session.flush()


def test_outbound_purchase_order_no_hits_the_customer_order_line(session: Session) -> None:
    """领星出库单的平台单号是沃尔玛采购单号（PO）：按账单把 PO 换成客户订单号再对。"""
    customer, purchase = "900000000000000011", "800000000000000011"
    add_line(session, STORE_A, P1, msku="SYN-001", order=customer)
    add_line(session, STORE_B, P2, msku="SYN-002", order="900000000000000012")
    add_bill_line(session, STORE_A, customer=customer, purchase=purchase)
    assert periods(session, keys(orders=((STORE_A, purchase),))) == [(STORE_A, P1)]
    # 店铺没认出也能换
    assert periods(session, keys(orders=((None, purchase),))) == [(STORE_A, P1)]
    # 别的店同一个 PO 号不串店
    assert periods(session, keys(orders=((STORE_B, purchase),))) == []
    # 客户订单号本身照旧能对上
    assert periods(session, keys(orders=((STORE_A, customer),))) == [(STORE_A, P1)]


def queue_row(session: Session, store: str = STORE_A, period: str = P1) -> SettlementRecalcQueue:
    session.expire_all()
    return session.scalars(
        select(SettlementRecalcQueue).where(
            SettlementRecalcQueue.store_id == store, SettlementRecalcQueue.period_key == period
        )
    ).one()


def enqueue(session: Session, pairs: list[tuple[str, str]], reason: str = "test") -> None:
    recalc_queue.enqueue(session, source_account_ref=ACCOUNT, pairs=pairs, reason=reason)
    session.commit()


def test_four_syncs_in_a_row_recalc_the_period_once(session: Session) -> None:
    for reason in ("finShippingList_sync", "finShippingDetail_sync", "finWmsOutboundOrders_sync"):
        enqueue(session, [(STORE_A, P1)], reason)
    enqueue(session, [(STORE_A, P1), (STORE_A, P1)], "wfs_cost_flow_sync")
    calls: list[tuple[str, str]] = []
    result = recalc_queue.drain(
        session, source_account_ref=ACCOUNT, recalc=lambda s, p: calls.append((s, p))
    )
    assert calls == [(STORE_A, P1)]
    assert (result.calculated, result.requeued, result.failed) == (1, 0, 0)
    row = queue_row(session)
    assert (row.status, row.requested_count, row.generation) == ("done", 4, 4)
    assert row.reason == "wfs_cost_flow_sync"


def test_new_request_while_running_is_recalculated_again(session: Session) -> None:
    enqueue(session, [(STORE_A, P1)])
    calls: list[str] = []

    def recalc(store: str, period: str) -> None:
        calls.append(period)
        if len(calls) == 1:
            # 算的时候又来了新数据：保持 running，只把 generation + 1
            enqueue(session, [(store, period)], "arrived_while_running")
            assert queue_row(session).status == "running"

    result = recalc_queue.drain(session, source_account_ref=ACCOUNT, recalc=recalc, max_items=10)
    assert calls == [P1, P1]
    assert (result.calculated, result.requeued) == (2, 1)
    assert queue_row(session).status == "done"


def test_failure_marks_failed_and_next_request_queues_again(session: Session) -> None:
    enqueue(session, [(STORE_A, P1)])

    def boom(store: str, period: str) -> None:
        raise RuntimeError("synthetic")

    result = recalc_queue.drain(session, source_account_ref=ACCOUNT, recalc=boom)
    assert result.failed == 1
    row = queue_row(session)
    assert (row.status, row.last_error) == ("failed", "RuntimeError")
    enqueue(session, [(STORE_A, P1)])
    assert queue_row(session).status == "queued"


def test_stale_running_row_can_be_claimed_again(session: Session) -> None:
    enqueue(session, [(STORE_A, P1), (STORE_B, P2)])
    now = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    first = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=now)
    assert first is not None
    # 另一行在 running 期间不会被再取到；超过租约才会
    second = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=now)
    assert second is not None and second.queue_id != first.queue_id
    assert recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=now) is None
    later = now + recalc_queue.RUNNING_LEASE + timedelta(minutes=1)
    again = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=later)
    assert again is not None and again.queue_id in {first.queue_id, second.queue_id}


def test_takeover_after_lease_leaves_the_row_to_the_new_worker(session: Session) -> None:
    enqueue(session, [(STORE_A, P1)])
    start = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    worker_a = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=start)
    assert worker_a is not None
    later = start + recalc_queue.RUNNING_LEASE + timedelta(minutes=1)
    worker_b = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=later)
    assert worker_b is not None
    assert worker_b.queue_id == worker_a.queue_id and worker_b.token != worker_a.token
    # A 其实没死、算完了：认领权已丢，不改任何字段
    assert recalc_queue.finish(session, worker_a) == "lost"
    row = queue_row(session)
    assert (row.status, row.claim_token) == ("running", worker_b.token)
    assert recalc_queue.finish(session, worker_b) == "done"
    assert queue_row(session).status == "done"


def test_request_after_takeover_is_recalculated_by_the_new_worker(session: Session) -> None:
    enqueue(session, [(STORE_A, P1)])
    start = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    worker_a = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=start)
    later = start + recalc_queue.RUNNING_LEASE + timedelta(minutes=1)
    worker_b = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=later)
    assert worker_a is not None and worker_b is not None
    enqueue(session, [(STORE_A, P1)], "arrived_while_b_running")
    assert queue_row(session).generation == 2
    assert recalc_queue.finish(session, worker_a) == "lost"
    assert queue_row(session).status == "running"
    # B 取走时 generation 还是 1：算完发现变了，回到 queued 再算一次
    assert recalc_queue.finish(session, worker_b) == "requeued"
    assert queue_row(session).status == "queued"


def test_drain_stops_at_the_limit_and_reports_it(session: Session) -> None:
    enqueue(session, [(STORE_A, P1), (STORE_A, P2), (STORE_B, P1)])
    calls: list[str] = []
    result = recalc_queue.drain(
        session,
        source_account_ref=ACCOUNT,
        recalc=lambda store, period: calls.append(period),
        max_items=2,
    )
    assert (len(calls), result.hit_limit) == (2, True)
    assert recalc_queue.has_pending(session, source_account_ref=ACCOUNT)
    rest = recalc_queue.drain(
        session, source_account_ref=ACCOUNT, recalc=lambda s, p: None, max_items=10
    )
    assert (rest.calculated, rest.hit_limit) == (1, False)
    assert not recalc_queue.has_pending(session, source_account_ref=ACCOUNT)


def _committed_account(engine: Engine, pairs: list[tuple[str, str]]) -> str:
    """真实并发要两条独立连接各自提交：用一次性账号，测试完删掉自己的行。"""
    account = f"concurrency-{uuid4().hex[:12]}"
    with Session(engine) as db:
        recalc_queue.enqueue(db, source_account_ref=account, pairs=pairs, reason="test")
        db.commit()
    return account


def _cleanup(engine: Engine, account: str) -> None:
    with Session(engine) as db:
        db.execute(
            delete(SettlementRecalcQueue).where(SettlementRecalcQueue.source_account_ref == account)
        )
        db.commit()


def test_two_connections_never_claim_the_same_row(engine: Engine) -> None:
    account = _committed_account(engine, [(STORE_A, P1), (STORE_A, P2)])
    try:
        with Session(engine) as first, Session(engine) as second:
            # 第一条连接锁住一行但还没提交，第二条连接 SKIP LOCKED 跳过它
            row = first.scalars(
                select(SettlementRecalcQueue)
                .where(SettlementRecalcQueue.source_account_ref == account)
                .order_by(SettlementRecalcQueue.period_key)
                .limit(1)
                .with_for_update(skip_locked=True)
            ).one()
            other = recalc_queue.claim_next(second, source_account_ref=account)
            assert other is not None and other.queue_id != row.id
            assert recalc_queue.claim_next(second, source_account_ref=account) is None
            first.rollback()
            mine = recalc_queue.claim_next(first, source_account_ref=account)
            assert mine is not None and mine.queue_id == row.id
            assert recalc_queue.claim_next(first, source_account_ref=account) is None
    finally:
        _cleanup(engine, account)


def test_two_threads_draining_together_recalc_each_period_once(engine: Engine) -> None:
    pairs = [(STORE_A, f"2026-11-{day:02d}") for day in range(1, 11)]
    account = _committed_account(engine, pairs)
    seen: list[tuple[str, str]] = []
    lock = threading.Lock()
    errors: list[Exception] = []

    def recalc(store: str, period: str) -> None:
        with lock:
            seen.append((store, period))
        time.sleep(0.05)  # 让两个线程的取行交错

    def worker() -> None:
        try:
            with Session(engine) as db:
                recalc_queue.drain(db, source_account_ref=account, recalc=recalc, max_items=100)
        except Exception as exc:  # 线程里的异常带回主线程断言
            errors.append(exc)

    try:
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert errors == []
        assert sorted(seen) == sorted(pairs)  # 每期只算一次
        with Session(engine) as db:
            statuses = db.scalars(
                select(SettlementRecalcQueue.status).where(
                    SettlementRecalcQueue.source_account_ref == account
                )
            ).all()
        assert sorted(statuses) == ["done"] * len(pairs)
    finally:
        _cleanup(engine, account)


def test_resolve_failed_only_touches_failed_rows_of_that_period(session: Session) -> None:
    enqueue(session, [(STORE_A, P1), (STORE_A, P2)])

    def boom(store: str, period: str) -> None:
        raise RuntimeError("synthetic")

    recalc_queue.drain(session, source_account_ref=ACCOUNT, recalc=boom, max_items=10)
    assert queue_row(session, STORE_A, P1).status == "failed"
    assert queue_row(session, STORE_A, P2).status == "failed"
    resolved = recalc_queue.resolve_failed(
        session, source_account_ref=ACCOUNT, store_id=STORE_A, period_key=P1
    )
    session.commit()
    assert resolved == 1
    row = queue_row(session, STORE_A, P1)
    assert (row.status, row.last_error) == ("done", None)
    assert queue_row(session, STORE_A, P2).status == "failed"


def test_skipped_period_keeps_an_earlier_failure_but_fresh_rows_finish(session: Session) -> None:
    # 自动路径同样：以前算失败过的期，再投递后碰上"已结账跳过"，仍是 failed、失败原因不清
    enqueue(session, [(STORE_A, P1)])

    def boom(store: str, period: str) -> None:
        raise RuntimeError("synthetic")

    recalc_queue.drain(session, source_account_ref=ACCOUNT, recalc=boom)
    enqueue(session, [(STORE_A, P1), (STORE_B, P1)], "arrived_after_close")
    assert queue_row(session, STORE_A, P1).status == "queued"
    skipped = SimpleNamespace(status="skipped_closed")
    recalc_queue.drain(
        session, source_account_ref=ACCOUNT, recalc=lambda s, p: skipped, max_items=10
    )
    failed_before = queue_row(session, STORE_A, P1)
    assert (failed_before.status, failed_before.last_error) == ("failed", "RuntimeError")
    # 没失败过的期跳过就是 done
    assert queue_row(session, STORE_B, P1).status == "done"
    # 真的算成功了才清掉失败原因
    enqueue(session, [(STORE_A, P1)], "after_unlock")
    done = SimpleNamespace(status="calculated")
    recalc_queue.drain(session, source_account_ref=ACCOUNT, recalc=lambda s, p: done)
    row = queue_row(session, STORE_A, P1)
    assert (row.status, row.last_error) == ("done", None)


def test_requests_close_together_are_claimed_once_when_due(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重算修复 P0-03：2 分钟内连发 3 次只算 1 次（到点按最早那次算）；之后再发再算。"""
    monkeypatch.setattr(recalc_queue, "DEBOUNCE", timedelta(minutes=2))
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    for seconds in (0, 30, 60):
        recalc_queue.enqueue(
            session,
            source_account_ref=ACCOUNT,
            pairs=[(STORE_A, P1)],
            reason="burst",
            now=t0 + timedelta(seconds=seconds),
        )
        session.commit()
    early = t0 + timedelta(minutes=1, seconds=59)
    assert recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=early) is None
    due = t0 + timedelta(minutes=2)
    claim = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=due)
    assert claim is not None and claim.generation == 3
    assert recalc_queue.finish(session, claim, now=due) == "done"
    assert recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=due) is None
    later = t0 + timedelta(minutes=10)
    recalc_queue.enqueue(
        session, source_account_ref=ACCOUNT, pairs=[(STORE_A, P1)], reason="later", now=later
    )
    session.commit()
    assert recalc_queue.claim_next(session, source_account_ref=ACCOUNT, now=later) is None
    again = recalc_queue.claim_next(
        session, source_account_ref=ACCOUNT, now=later + timedelta(minutes=2)
    )
    assert again is not None and again.generation == 4


def test_heartbeat_keeps_the_lease_and_a_replaced_token_cannot_beat(engine: Engine) -> None:
    """重算修复 P0-06：租约按心跳判断；续过心跳的不被重取，心跳停了 10 分钟才可重取；
    被重取后旧 worker 续不上心跳。"""
    account = _committed_account(engine, [(STORE_A, P1)])
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    try:
        with Session(engine) as first, Session(engine) as second:
            claim = recalc_queue.claim_next(first, source_account_ref=account, now=t0)
            assert claim is not None
            assert recalc_queue.heartbeat(first, claim, now=t0 + timedelta(minutes=9))
            at_15 = t0 + timedelta(minutes=15)
            assert recalc_queue.claim_next(second, source_account_ref=account, now=at_15) is None
            at_20 = t0 + timedelta(minutes=20)
            taken = recalc_queue.claim_next(second, source_account_ref=account, now=at_20)
            assert taken is not None and taken.token != claim.token
            assert not recalc_queue.heartbeat(first, claim, now=at_20)
    finally:
        _cleanup(engine, account)


def test_late_result_of_a_lost_worker_is_rolled_back(engine: Engine) -> None:
    """重算修复 P0-06：收尾核对 claim_token 和计算结果同一事务。算的时候这一期被别的 worker 重取，
    旧 worker 的结果整体回滚、不落库，队列行归新 worker（generation 不变）。"""
    account = _committed_account(engine, [(STORE_A, P1)])
    side = f"side-{uuid4().hex[:8]}"
    try:
        with Session(engine) as old_worker, Session(engine) as new_worker:
            taken: list[recalc_queue.Claim] = []

            def recalc(store: str, period: str) -> None:
                # 本期计算写的结果（用另一账号的队列行代替），还没提交
                recalc_queue.enqueue(
                    old_worker, source_account_ref=side, pairs=[(store, period)], reason="x"
                )
                # 这时租约被判过期、新 worker 重取了这一期
                later = recalc_queue.utc_now() + recalc_queue.RUNNING_LEASE * 2
                claim = recalc_queue.claim_next(new_worker, source_account_ref=account, now=later)
                assert claim is not None
                taken.append(claim)

            result = recalc_queue.drain(old_worker, source_account_ref=account, recalc=recalc)
            assert (result.lost, result.calculated) == (1, 0)
            with Session(engine) as probe:
                leftover = probe.scalars(
                    select(SettlementRecalcQueue).where(
                        SettlementRecalcQueue.source_account_ref == side
                    )
                ).all()
                assert leftover == []
                row = probe.scalars(
                    select(SettlementRecalcQueue).where(
                        SettlementRecalcQueue.source_account_ref == account
                    )
                ).one()
                assert (row.status, row.claim_token) == ("running", taken[0].token)
                assert row.generation == taken[0].generation
    finally:
        _cleanup(engine, account)
        _cleanup(engine, side)


def test_input_fingerprint_is_stored_and_passed_back_next_time(session: Session) -> None:
    """重算修复 P0-03：算成功把输入摘要记回队列行；下次把它传给计算，计算说 unchanged 就记
    unchanged、照样收尾为 done。"""
    enqueue(session, [(STORE_A, P1)])
    seen: list[str | None] = []

    def recalc(store: str, period: str, *, skip_if_fingerprint: str | None = None) -> object:
        seen.append(skip_if_fingerprint)
        status = "calculated" if skip_if_fingerprint is None else "unchanged"
        return SimpleNamespace(status=status, fingerprint="f1")

    recalc_queue.drain(session, source_account_ref=ACCOUNT, recalc=recalc, use_fingerprint=True)
    row = queue_row(session)
    assert (row.status, row.last_input_fingerprint, row.last_outcome) == (
        "done",
        "f1",
        "calculated",
    )
    enqueue(session, [(STORE_A, P1)])
    result = recalc_queue.drain(
        session, source_account_ref=ACCOUNT, recalc=recalc, use_fingerprint=True
    )
    assert seen == [None, "f1"] and result.calculated == 1
    row = queue_row(session)
    assert (row.status, row.last_input_fingerprint, row.last_outcome) == ("done", "f1", "unchanged")


def _control(db: Session, *, lock: bool = False) -> OpsSettlementRecalcControl:
    statement = select(OpsSettlementRecalcControl).where(
        OpsSettlementRecalcControl.control_key == RECALC_CONTROL_KEY
    )
    return db.scalars(statement.with_for_update() if lock else statement).one()


def _set_paused(engine: Engine, paused: bool) -> bool:
    """改开关并提交，返回原值（测试完放回去；迁移种子是 True）。"""
    with Session(engine) as db:
        row = _control(db, lock=True)
        before = row.paused
        row.paused = paused
        db.commit()
    return before


def test_task_claim_rechecks_pause_inside_the_claim(session: Session) -> None:
    """评审 P2-4：任务路径（pause_guard）领取时再判断暂停；暂停了不领，恢复后照常领。
    不带 pause_guard 的调用（测试、旧路径）不受影响。"""
    enqueue(session, [(STORE_A, P1)])
    _control(session).paused = True
    session.flush()
    assert recalc_queue.claim_next(session, source_account_ref=ACCOUNT, pause_guard=True) is None
    _control(session).paused = False
    session.flush()
    claim = recalc_queue.claim_next(session, source_account_ref=ACCOUNT, pause_guard=True)
    assert claim is not None and claim.period_key == P1


def test_pause_committed_while_a_claim_waits_is_seen_by_that_claim(engine: Engine) -> None:
    """评审 P2-4：暂停拿着开关行（FOR UPDATE）还没提交时，任务的领取等它；暂停一提交，
    这次领取看到暂停、不领。没有「检查时没暂停、领取时已暂停」的空档。"""
    account = _committed_account(engine, [(STORE_A, P1)])
    original = _set_paused(engine, False)
    result: dict[str, object] = {}

    def claim() -> None:
        with Session(engine) as worker:
            result["claim"] = recalc_queue.claim_next(
                worker, source_account_ref=account, pause_guard=True
            )

    try:
        with Session(engine) as admin:
            _control(admin, lock=True).paused = True
            admin.flush()
            thread = threading.Thread(target=claim)
            thread.start()
            thread.join(timeout=1.0)
            assert thread.is_alive()  # 领取在等开关行
            admin.commit()
        thread.join(timeout=10.0)
        assert not thread.is_alive() and result["claim"] is None
        _set_paused(engine, False)
        with Session(engine) as worker:
            again = recalc_queue.claim_next(worker, source_account_ref=account, pause_guard=True)
            assert again is not None and again.period_key == P1
    finally:
        _set_paused(engine, original)
        _cleanup(engine, account)
