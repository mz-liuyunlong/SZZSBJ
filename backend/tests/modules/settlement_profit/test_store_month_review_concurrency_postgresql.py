"""结算利润 SP-2：两条真实连接同时操作同一店铺月（终审要求：不用「拿不到锁」模拟）。

和别的用例不同，这里不用外层事务夹具：数据真提交，两个线程各开一条连接，用 Barrier 同时发起。
用一个合成店铺号和一个远期合成月份，``finally`` 里按店铺号 / 月份把本文件写过的行全删掉。

为了让两边一定重叠，计算函数 ``calc.compute`` 外面包了一层延时：谁先拿到店铺月锁，就在持锁状态下
多停一会儿；锁、行锁、事务、唯一索引都是真的。没配隔离库就跳过。

三种情形（终审要求）：
1. 同一项目两人同时「指定商品」；
2. 同一条调整同时初审通过 + 撤销；
3. 「指定商品」和页面手动重算同时。
断言：只有一方成功，另一方是 409
（BUSY / ADJUSTMENT_EXISTS / STALE_VERSION / ALREADY_REVOKED 之一），
库里生效中的调整最多一行，事后再顺序重算一次结果不变（unchanged），没有 500、没有死锁、没有超时。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.fx_rates.models import LingxingFxRate
from app.modules.settlement_profit.models import (
    SettlementOrderAdjustment,
    SettlementOrderLine,
    SettlementStoreMonthItem,
)
from app.modules.settlement_profit.store_month import calc as calc_module
from app.modules.settlement_profit.store_month import review, service
from app.modules.settlement_profit.store_month.calc import CHANGED_AFTER_REVIEW, recalc_store_month
from app.modules.settlement_profit.store_month.review_schemas import (
    AdjustmentCreate,
    AdjustmentRevoke,
    ReviewRequest,
)
from app.modules.settlement_profit.store_month.schemas import RecalcRequest
from app.modules.settlement_profit.store_month.service import StoreMonthError
from app.modules.walmart_bills.models import WalmartBillLine, WalmartBillPeriod

STORE = "990000000000000097"  # 合成店铺号，只有本文件用
MONTH = date(2031, 3, 1)  # 远期合成月份，别的用例不会用
RATE_MONTH = "2031-03"
PERIOD, PERIOD_DATE = "2031-03-21", date(2031, 3, 21)
NOW = datetime(2031, 4, 2, 2, 0, tzinfo=UTC)
PREFIX = "cc-"  # 本文件的操作人 / 请求编号前缀，清理时按它删
HOLD_SECONDS = 0.8  # 持锁时多停的时间，保证另一边一定在锁被占着时到达
JOIN_SECONDS = 60


@pytest.fixture
def engine() -> Iterator[Engine]:
    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    _cleanup(engine)  # 上次中途失败留下的也先清掉
    try:
        _seed(engine)
        yield engine
    finally:
        _cleanup(engine)
        engine.dispose()


@pytest.fixture
def slow_compute(monkeypatch):
    original = calc_module.compute

    def held(*args: Any, **kwargs: Any):
        time.sleep(HOLD_SECONDS)
        return original(*args, **kwargs)

    monkeypatch.setattr(calc_module, "compute", held)


def _bill(suffix: str, ttype: str, desc: str, atype: str, amount: str, order: str | None):
    return WalmartBillLine(
        source_account_ref="primary",
        store_id=STORE,
        line_key=f"{PREFIX}{PERIOD}-{suffix}",
        lx_line_id=f"{PREFIX}{PERIOD}{suffix}",
        report_key=PERIOD,
        report_date=PERIOD_DATE,
        posted_at=datetime(2031, 3, 15, 12, 0),
        posted_date=date(2031, 3, 15),
        transaction_type=ttype,
        transaction_description=desc,
        amount_type=atype,
        amount=Decimal(amount),
        currency_code="USD",
        customer_order_no=order,
        customer_order_line_no="1" if order else None,
        purchase_order_no=order,
        purchase_order_line_no="1" if order else None,
        delete_flag=0,
        row_hash=f"{PREFIX}h{suffix}",
        first_seen_at=NOW,
        last_seen_at=NOW,
    )


def _line(order: str, item: str, sales: str, commission: str) -> SettlementOrderLine:
    return SettlementOrderLine(
        source_account_ref="primary",
        store_id=STORE,
        period_key=PERIOD,
        bill_month=MONTH,
        line_key=f"{STORE}|{PERIOD}|{order}|1|",
        line_kind="sale",
        fulfillment_type="wfs",
        platform_order_no=order,
        order_line_no="1",
        item_id=item,
        msku=f"SYN-{item}",
        quantity=Decimal(1),
        sales_usd=Decimal(sales),
        commission_usd=Decimal(commission),
        settlement_amount_usd=Decimal(sales) + Decimal(commission),
        cost_total_usd=Decimal(3),
        cost_total_cny=Decimal(21),
        calc_version=1,
        content_hash="h",
        fx_status="final",
        fx_rate=Decimal("7.1"),
        fx_month=MONTH,
    )


def _seed(engine: Engine) -> None:
    """一家合成店一个月：两个商品（111、222）、一笔返还（要审）、一笔没有报表的仓储费（待指定）。"""
    with Session(engine) as db:
        db.add(
            LingxingFxRate(
                rate_month=RATE_MONTH, currency_code="USD", my_rate=Decimal("7.1"), source="seed"
            )
        )
        db.add(
            WalmartBillPeriod(
                source_account_ref="primary",
                store_id=STORE,
                report_key=PERIOD,
                report_date=PERIOD_DATE,
                period_start_date=date(2031, 3, 6),
                period_end_date=date(2031, 3, 19),
                line_count=1,
                excluded_line_count=0,
                amount_sum=Decimal(0),
                payable_amount=Decimal(0),
                status="normal",
                refreshed_at=NOW,
            )
        )
        for row in (
            _bill("o1a", "Sale", "Purchase", "Product Price", "20.00", "CO1"),
            _bill("o1b", "Sale", "Purchase", "Commission on Product", "-3.00", "CO1"),
            _bill("o2a", "Sale", "Purchase", "Product Price", "5.00", "CO2"),
            _bill("o2b", "Sale", "Purchase", "Commission on Product", "-0.75", "CO2"),
            _bill(
                "disc", "Adjustment", "WFS DiscountAdjustment", "Fee/Reimbursement", "1.50", None
            ),
            _bill("stor", "Adjustment", "WFS StorageFee", "Fee/Reimbursement", "-6.00", None),
        ):
            db.add(row)
        db.add(_line("CO1", "111", "20", "-3"))
        db.add(_line("CO2", "222", "5", "-0.75"))
        db.flush()
        recalc_store_month(db, store_id=STORE, bill_month=MONTH, now=NOW)
        db.commit()


def _cleanup(engine: Engine) -> None:
    """删掉本文件写过的行：按合成店铺号、合成月份、前缀。

    表名从库里查（带 store_id / bill_month 列的表），这样以后层一多写一张表也不会漏删。"""
    with engine.begin() as conn:
        tables = conn.execute(
            text(
                "select table_name, column_name from information_schema.columns "
                "where table_schema = current_schema() "
                "and column_name in ('store_id', 'bill_month') "
                "and table_name in (select table_name from information_schema.tables "
                "where table_schema = current_schema() and table_type = 'BASE TABLE')"
            )
        ).all()
        for table, column in sorted(tables):
            if table == "ops_wfs_operating_rates":
                # The history guard rejects even a zero-row DELETE. Never mutate evidence.
                assert not conn.scalar(
                    text("select exists (select 1 from ops_wfs_operating_rates where store_id=:s)"),
                    {"s": STORE},
                )
                continue
            value: Any = STORE if column == "store_id" else MONTH
            kind = conn.scalar(
                text(
                    "select data_type from information_schema.columns "
                    "where table_schema = current_schema() and table_name = :t "
                    "and column_name = :c"
                ),
                {"t": table, "c": column},
            )
            # 只删类型对得上的（店铺号是文字、账单月是日期）；别的表同名列另有含义，不碰
            if kind != ("date" if column == "bill_month" else "character varying"):
                continue
            conn.execute(text(f'delete from "{table}" where "{column}" = :v'), {"v": value})
        conn.execute(
            text("delete from fact_lingxing_fx_rate where rate_month = :m and source = 'seed'"),
            {"m": RATE_MONTH},
        )
        conn.execute(
            text("delete from manual_settlement_review_requests where actor_id like :p"),
            {"p": f"{PREFIX}%"},
        )
        conn.execute(
            text("delete from ops_settlement_recalc_control_log where idempotency_key like :p"),
            {"p": f"{PREFIX}%"},
        )


def _race(*calls: Callable[[Session], Any], engine: Engine) -> list[tuple[str, Any]]:
    """每个调用一条独立连接、一个线程，Barrier 放行后同时发起。返回 (ok | error | crash, 结果)。"""
    barrier = threading.Barrier(len(calls))
    out: list[tuple[str, Any]] = [("crash", "not finished")] * len(calls)

    def run(index: int, call: Callable[[Session], Any]) -> None:
        with Session(engine) as db:
            try:
                db.execute(text("SET lock_timeout = '20s'"))
                barrier.wait(timeout=10)
                out[index] = ("ok", call(db))
            except StoreMonthError as exc:
                db.rollback()
                out[index] = ("error", exc)
            except Exception as exc:  # noqa: BLE001 —— 500、死锁、超时都要被断言抓到
                db.rollback()
                out[index] = ("crash", repr(exc))

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN_SECONDS)
    assert not any(thread.is_alive() for thread in threads), "a request hung (deadlock?)"
    assert all(kind != "crash" for kind, _ in out), out
    return out


def _pending_storage(engine: Engine) -> SettlementStoreMonthItem:
    with Session(engine) as db:
        return db.scalars(
            select(SettlementStoreMonthItem).where(
                SettlementStoreMonthItem.store_id == STORE,
                SettlementStoreMonthItem.source_kind == "unassigned_bill",
            )
        ).one()


def _active(engine: Engine) -> list[SettlementOrderAdjustment]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(SettlementOrderAdjustment).where(
                    SettlementOrderAdjustment.store_id == STORE,
                    SettlementOrderAdjustment.status == "active",
                )
            ).all()
        )


def _assign(item: SettlementStoreMonthItem, actor: str, key: str) -> Callable[[Session], Any]:
    payload = AdjustmentCreate(
        store_item_id=item.id,
        kind="assign_item",
        target_item_id="222",
        reason="仓储报表缺这一期",
        expected_version=item.version,
    )
    return lambda db: review.create_adjustment(
        db,
        payload,
        actor=f"{PREFIX}{actor}",
        actor_role="t",
        request_id="r",
        idempotency_key=f"{PREFIX}{key}",
    )


def _recalc_is_stable(engine: Engine) -> None:
    """并发之后再顺序算一次：结果和库里的一致（unchanged），说明并发没写出半截数据。"""
    with Session(engine) as db:
        again = recalc_store_month(db, store_id=STORE, bill_month=MONTH)
        db.commit()
    assert again.status == "unchanged"


def _codes(results: list[tuple[str, Any]]) -> list[str]:
    return [r.code for kind, r in results if kind == "error"]


ALLOWED = {
    review.ERR_BUSY,
    review.ERR_ADJUSTMENT_EXISTS,
    review.ERR_STALE_VERSION,
    review.ERR_ALREADY_REVOKED,
}


def test_two_people_assign_the_same_item_at_once(engine, slow_compute):
    item = _pending_storage(engine)
    results = _race(_assign(item, "u1", "a1"), _assign(item, "u2", "a2"), engine=engine)
    assert [kind for kind, _ in results].count("ok") == 1, results
    assert _codes(results) and set(_codes(results)) <= ALLOWED, results
    assert all(r.status_code == 409 for kind, r in results if kind == "error")
    active = _active(engine)
    assert len(active) == 1 and active[0].target_item_id == "222"
    assert _pending_storage(engine).assign_status == "assigned"
    _recalc_is_stable(engine)


def test_first_review_and_revoke_of_one_adjustment_at_once(engine, slow_compute):
    item = _pending_storage(engine)
    with Session(engine) as db:
        made = _assign(item, "u1", "setup")(db)
    adjustment_id, version = made.adjustment.id, made.adjustment.version

    def first_pass(db: Session):
        result = review.review(
            db,
            "adjustment",
            ReviewRequest(
                items=[{"id": adjustment_id, "expected_version": version}],
                stage="first",
                decision="pass",
            ),
            actor=f"{PREFIX}u2",
            actor_role="t",
            request_id="r",
            idempotency_key=f"{PREFIX}rv",
        )
        [row] = result.items
        if not row.ok:  # 审核是逐行成败：这一行没过就当作这一方失败
            raise StoreMonthError(409, row.error_code or "", row.message or "")
        return result

    def revoke(db: Session):
        return review.revoke_adjustment(
            db,
            adjustment_id,
            AdjustmentRevoke(reason="指错了", expected_version=version),
            actor=f"{PREFIX}u1",
            actor_role="t",
            request_id="r",
        )

    results = _race(first_pass, revoke, engine=engine)
    assert [kind for kind, _ in results].count("ok") == 1, results
    assert set(_codes(results)) <= ALLOWED, results
    with Session(engine) as db:
        row = db.get(SettlementOrderAdjustment, adjustment_id)
        assert row is not None
        if results[1][0] == "ok":  # 撤销赢：失效、回到待指定，初审没有记上
            assert (row.status, row.review_status) == ("revoked", "revoked")
        else:  # 初审赢：仍生效、已初审，撤销因版本变了被拒
            assert (row.status, row.review_status) == ("active", "first_passed")
    _recalc_is_stable(engine)


def test_an_assignment_and_a_manual_recalc_at_once(engine, slow_compute):
    item = _pending_storage(engine)

    def manual_recalc(db: Session):
        return service.recalc(
            db,
            RecalcRequest(store_id=STORE, bill_month=MONTH),
            actor=f"{PREFIX}u3",
            request_id="r",
            idempotency_key=f"{PREFIX}recalc",
        )

    results = _race(_assign(item, "u1", "a3"), manual_recalc, engine=engine)
    assert [kind for kind, _ in results].count("ok") == 1, results
    assert _codes(results) == [review.ERR_BUSY], results
    active = _active(engine)
    assert len(active) == (1 if results[0][0] == "ok" else 0)
    with Session(engine) as db:
        assert db.scalar(
            select(func.count()).where(
                SettlementOrderAdjustment.store_id == STORE,
                SettlementOrderAdjustment.status == "active",
            )
        ) == len(active)
    _recalc_is_stable(engine)


# ---------------------------------------------------------------- 终审第 4 轮 P2-01：审核和重算互斥


def _discount(engine: Engine) -> SettlementStoreMonthItem:
    with Session(engine) as db:
        return db.scalars(
            select(SettlementStoreMonthItem).where(
                SettlementStoreMonthItem.store_id == STORE,
                SettlementStoreMonthItem.source_kind == "discount_back",
            )
        ).one()


def _double_discount(engine: Engine) -> None:
    """账单上返还金额变了（已提交），下一次重算才会看到。"""
    with engine.begin() as conn:
        conn.execute(
            WalmartBillLine.__table__.update()
            .where(
                WalmartBillLine.store_id == STORE,
                WalmartBillLine.transaction_description == "WFS DiscountAdjustment",
            )
            .values(amount=WalmartBillLine.amount * 2)
        )


def _first_pass(item: SettlementStoreMonthItem, key: str) -> Callable[[Session], Any]:
    payload = ReviewRequest(
        items=[{"id": item.id, "expected_version": item.version}],
        stage="first",
        decision="pass",
    )
    return lambda db: review.review(
        db,
        "store_item",
        payload,
        actor=f"{PREFIX}u1",
        actor_role="t",
        request_id="r",
        idempotency_key=f"{PREFIX}{key}",
    )


def test_a_review_during_a_running_recalc_is_busy_and_changes_nothing(engine, monkeypatch):
    """第 4 轮用例 5：重算事务已拿店铺月锁、还没提交时审核 → 这一行 STORE_MONTH_RECALC_BUSY，
    状态和版本不动（两条真实连接；重算在持锁期间停住，等审核做完再提交）。"""
    holding, reviewed = threading.Event(), threading.Event()
    original = calc_module.compute

    def held(*args: Any, **kwargs: Any):
        holding.set()  # 店铺月锁已在手
        reviewed.wait(JOIN_SECONDS)
        return original(*args, **kwargs)

    monkeypatch.setattr(calc_module, "compute", held)
    before = _discount(engine)
    out: dict[str, Any] = {}

    def recalc_thread() -> None:
        with Session(engine) as db:
            out["recalc"] = recalc_store_month(db, store_id=STORE, bill_month=MONTH).status
            db.commit()

    def review_thread() -> None:
        holding.wait(JOIN_SECONDS)
        try:
            with Session(engine) as db:
                db.execute(text("SET lock_timeout = '20s'"))
                out["review"] = _first_pass(before, "busy")(db)
        finally:
            reviewed.set()

    threads = [threading.Thread(target=recalc_thread), threading.Thread(target=review_thread)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN_SECONDS)
    assert not any(thread.is_alive() for thread in threads), "hung"
    [row] = out["review"].items
    assert row.ok is False and row.error_code == review.ERR_BUSY
    after = _discount(engine)
    assert (after.review_status, after.version) == (before.review_status, before.version)


def test_a_recalc_waits_for_a_review_holding_the_row_then_sees_it(engine, monkeypatch):
    """第 4 轮用例 6：审核事务已锁住行、还没提交时重算（金额已变）→ 重算拿不到店铺月锁就 BUSY，
    不会在旧状态上写；审核提交后再算，已审的项目按新金额回到待审。
    另一道：别的路径不拿店铺月锁、只锁行时，重算读店铺级项目也带行锁，会等审核提交后再读。"""
    holding, recalced = threading.Event(), threading.Event()
    original = review.stored_store_review_hash

    def held(row: Any) -> str:
        holding.set()  # 审核已拿店铺月锁、锁住行、改了状态，还没提交
        recalced.wait(JOIN_SECONDS)
        return original(row)

    monkeypatch.setattr(review, "stored_store_review_hash", held)
    _double_discount(engine)
    before = _discount(engine)
    out: dict[str, Any] = {}

    def review_thread() -> None:
        with Session(engine) as db:
            out["review"] = _first_pass(before, "hold")(db)

    def recalc_thread() -> None:
        holding.wait(JOIN_SECONDS)
        try:
            with Session(engine) as db:
                try:
                    out["recalc"] = recalc_store_month(db, store_id=STORE, bill_month=MONTH).status
                    db.commit()
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    out["recalc"] = type(exc).__name__
        finally:
            recalced.set()

    threads = [threading.Thread(target=review_thread), threading.Thread(target=recalc_thread)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN_SECONDS)
    assert not any(thread.is_alive() for thread in threads), "hung"
    assert out["recalc"] == "StoreMonthBusy"
    assert out["review"].items[0].ok is True
    assert _discount(engine).review_status == "first_passed"
    with Session(engine) as db:
        recalc_store_month(db, store_id=STORE, bill_month=MONTH)
        db.commit()
    after = _discount(engine)
    assert after.review_status == "pending" and CHANGED_AFTER_REVIEW in after.reasons

    # 第二道：不拿店铺月锁的写法（lock=False）也不会越过审核——行锁让重算等审核提交
    monkeypatch.setattr(review, "stored_store_review_hash", original)
    redo = _discount(engine)
    with Session(engine) as db:
        _first_pass(redo, "hold2")(db)
    _double_discount(engine)
    started, done = threading.Event(), threading.Event()
    with engine.connect() as holder:
        tx = holder.begin()
        holder.execute(
            select(SettlementStoreMonthItem.id)
            .where(SettlementStoreMonthItem.id == redo.id)
            .with_for_update()
        )

        def unlocked_recalc() -> None:
            with Session(engine) as db:
                started.set()
                recalc_store_month(db, store_id=STORE, bill_month=MONTH, lock=False)
                db.commit()
            done.set()

        thread = threading.Thread(target=unlocked_recalc)
        thread.start()
        started.wait(JOIN_SECONDS)
        time.sleep(HOLD_SECONDS)
        assert not done.is_set()  # 还在等行锁
        tx.commit()
    thread.join(JOIN_SECONDS)
    assert done.is_set()
    final = _discount(engine)
    assert final.review_status == "pending" and CHANGED_AFTER_REVIEW in final.reasons
