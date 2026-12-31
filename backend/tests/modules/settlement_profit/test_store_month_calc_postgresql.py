"""结算利润层一写库（方案 v0.8 §7 SP-1 清单里要连库的各条）。合成数据；没配隔离库就跳过。

覆盖：写商品行 / 店铺级项目 / 对平；重算两次结果相同、第二次不写新版本；只升 CALC_VERSION 也重写；
跨月期按分界日归月；层一和人工操作抢同一把锁；层一写完放「全店」行（同月去重）；
没有期就清掉没冻结的结果；已结账只记差异不改数；2 倍合成数据量的耗时。
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.fx_rates.models import LingxingFxRate
from app.modules.settlement_profit.models import (
    STORE_MONTH_ALL_STORES,
    SettlementMonthClose,
    SettlementOrderLine,
    SettlementPostCloseDiff,
    SettlementProfitItemMonth,
    SettlementReconcileStorePeriod,
    SettlementSetting,
    SettlementStoreMonthItem,
    StoreMonthRecalcQueue,
)
from app.modules.settlement_profit.store_month import calc as calc_module
from app.modules.settlement_profit.store_month.calc import (
    StoreMonthBusy,
    lock_key,
    recalc_store_month,
)
from app.modules.walmart_bills.models import WalmartBillLine, WalmartBillPeriod

NOW = datetime(2026, 11, 20, 2, 0, tzinfo=UTC)
ACCOUNT = "primary"
STORE = "990000000000000071"
MONTH = date(2026, 10, 1)
P1, P1_DATE = "2026-10-21", date(2026, 10, 21)
P2, P2_DATE = "2026-11-04", date(2026, 11, 4)  # 11-04 ≤ 次月 5 号 → 归 10 月


@pytest.fixture
def engine():
    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
        transaction.rollback()


def seed_period(session: Session, key: str, report_date: date, start: date, end: date) -> None:
    session.add(
        WalmartBillPeriod(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            report_key=key,
            report_date=report_date,
            period_start_date=start,
            period_end_date=end,
            line_count=1,
            excluded_line_count=0,
            amount_sum=Decimal(0),
            payable_amount=Decimal(0),
            status="normal",
            refreshed_at=NOW,
        )
    )


def seed_bill(
    session: Session, key: str, report_date: date, rows: list[tuple[str, str, str, str, str | None]]
) -> None:
    for index, (ttype, desc, atype, amount, order) in enumerate(rows):
        session.add(
            WalmartBillLine(
                source_account_ref=ACCOUNT,
                store_id=STORE,
                line_key=f"{key}-{index}",
                lx_line_id=f"{key}{index}",
                report_key=key,
                report_date=report_date,
                posted_at=datetime(2026, 10, 20, 12, 0),
                posted_date=date(2026, 10, 20),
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
                row_hash=f"h{key}{index}",
                first_seen_at=NOW,
                last_seen_at=NOW,
            )
        )


def seed_line(
    session: Session,
    key: str,
    order: str,
    item: str | None,
    sales: str,
    commission: str,
    *,
    cost: str | None = "3",
    msku: str = "SYN-A",
) -> None:
    session.add(
        SettlementOrderLine(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            period_key=key,
            bill_month=MONTH,
            line_key=f"{STORE}|{key}|{order}|1|",
            line_kind="sale",
            fulfillment_type="wfs",
            platform_order_no=order,
            order_line_no="1",
            item_id=item,
            msku=msku,
            quantity=Decimal(1),
            sales_usd=Decimal(sales),
            commission_usd=Decimal(commission),
            settlement_amount_usd=Decimal(sales) + Decimal(commission),
            cost_total_usd=None if cost is None else Decimal(cost),
            cost_total_cny=None if cost is None else Decimal(cost) * 7,
            calc_version=1,
            content_hash="h",
            fx_status="final",
            fx_rate=Decimal("7.1"),
            fx_month=MONTH,
        )
    )


def seed_month(session: Session) -> None:
    session.add(
        LingxingFxRate(
            rate_month="2026-10", currency_code="USD", my_rate=Decimal("7.1"), source="seed"
        )
    )
    session.add(
        LingxingFxRate(
            rate_month="2026-11", currency_code="USD", my_rate=Decimal("7.2"), source="seed"
        )
    )
    seed_period(session, P1, P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
    seed_period(session, P2, P2_DATE, date(2026, 10, 20), date(2026, 11, 2))
    seed_bill(
        session,
        P1,
        P1_DATE,
        [
            ("Sale", "Purchase", "Product Price", "20.00", "O1"),
            ("Sale", "Purchase", "Commission on Product", "-3.00", "O1"),
            ("Adjustment", "WFS DiscountAdjustment", "Fee/Reimbursement", "1.50", None),
            ("Adjustment", "WFS InventoryTransferFee", "Fee/Reimbursement", "-2.00", None),
        ],
    )
    seed_bill(
        session,
        P2,
        P2_DATE,
        [
            ("Sale", "Purchase", "Product Price", "10.00", "O2"),
            ("Sale", "Purchase", "Commission on Product", "-1.50", "O2"),
        ],
    )
    seed_line(session, P1, "O1", "111", "20", "-3")
    seed_line(session, P2, "O2", "111", "10", "-1.5", cost=None)
    session.flush()


def rows(session: Session):
    return session.scalars(
        select(SettlementProfitItemMonth).where(SettlementProfitItemMonth.store_id == STORE)
    ).all()


def test_writes_items_store_items_and_reconcile_then_second_run_writes_nothing(session):
    seed_month(session)
    first = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert first.status == "calculated" and first.items_written == 1
    [row] = rows(session)
    assert row.item_id == "111" and row.sales_usd == Decimal("30")
    assert row.transfer_fee_usd == Decimal("-2")  # 调拨费按销售件数分到唯一的商品
    assert row.cost_incomplete_lines == 1 and row.cost_total_usd == Decimal("3")
    assert row.fx_status == "mixed" and row.fx_rate is None  # 10 月、11 月两期汇率不同
    assert row.company_cost_cny is None and "pending_layer2" in row.data_gaps
    recs = session.scalars(
        select(SettlementReconcileStorePeriod).where(
            SettlementReconcileStorePeriod.store_id == STORE
        )
    ).all()
    assert sorted((r.period_key, r.status) for r in recs) == [
        (P1, "ok"),
        (P2, "ok"),
    ]  # 跨月期按分界日归 10 月
    kinds = {
        i.source_kind
        for i in session.scalars(
            select(SettlementStoreMonthItem).where(SettlementStoreMonthItem.store_id == STORE)
        )
    }
    assert kinds == {"discount_back", "transfer_fee"}
    version = row.calc_version
    second = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert second.status == "unchanged" and second.items_written == 0
    assert rows(session)[0].calc_version == version


def test_only_bumping_calc_version_rewrites(session, monkeypatch):
    seed_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    version = rows(session)[0].calc_version
    monkeypatch.setattr(calc_module, "CALC_VERSION", "9999-12-31.1")
    again = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert again.items_written == 1 and rows(session)[0].calc_version == version + 1


def test_layer_one_enqueues_one_all_stores_row_per_month(session):
    seed_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    queue = session.scalars(
        select(StoreMonthRecalcQueue).where(StoreMonthRecalcQueue.bill_month == MONTH)
    ).all()
    alls = [q for q in queue if q.store_id == STORE_MONTH_ALL_STORES]
    assert len(alls) == 1 and alls[0].status == "queued"
    # 内容变了再算一次：同一行 generation + 1，不新增
    session.add(
        SettlementSetting(
            setting_key="review_accelerator_price_formula",
            effective_month=MONTH,
            value={"a": "6"},
            updated_by="t",
        )
    )
    seed_line(session, P1, "O3", "222", "5", "0")
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    session.expire_all()
    alls = session.scalars(
        select(StoreMonthRecalcQueue).where(
            StoreMonthRecalcQueue.store_id == STORE_MONTH_ALL_STORES,
            StoreMonthRecalcQueue.bill_month == MONTH,
        )
    ).all()
    assert len(alls) == 1 and alls[0].generation == 2


def test_layer_one_and_manual_work_share_one_lock(engine, session):
    seed_month(session)
    with engine.connect() as other:
        holder = other.begin()
        assert other.scalar(
            text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": lock_key(STORE, MONTH)}
        )
        with pytest.raises(StoreMonthBusy):
            recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
        holder.rollback()
    assert (
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW).status
        == "calculated"
    )


def test_month_without_periods_clears_unfrozen_results(session):
    seed_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    session.execute(text("DELETE FROM mart_walmart_bill_periods WHERE store_id = :s"), {"s": STORE})
    result = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert result.status == "no_period" and result.items_deleted >= 1
    assert rows(session) == []


def test_closed_month_only_records_differences(session):
    seed_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    session.add(
        SettlementMonthClose(
            store_id=STORE,
            bill_month=MONTH,
            seq=1,
            action="close",
            actor_id="t",
            actor_role="finance",
        )
    )
    seed_line(session, P1, "O9", "111", "100", "0")  # 结账后源数据变了
    session.flush()
    before = rows(session)[0].sales_usd
    result = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert result.status == "skipped_closed" and result.post_close_diffs == 1
    assert rows(session)[0].sales_usd == before  # 冻结数不改
    diff = session.scalars(
        select(SettlementPostCloseDiff).where(SettlementPostCloseDiff.store_id == STORE)
    ).one()
    assert diff.new_values["sales_usd"] != diff.old_values["sales_usd"]


def _close(session: Session) -> None:
    session.add(
        SettlementMonthClose(
            store_id=STORE,
            bill_month=MONTH,
            seq=1,
            action="close",
            actor_id="t",
            actor_role="finance",
        )
    )


def _diffs(session: Session) -> list[SettlementPostCloseDiff]:
    return list(
        session.scalars(
            select(SettlementPostCloseDiff).where(SettlementPostCloseDiff.store_id == STORE)
        ).all()
    )


def test_closed_month_same_difference_recalced_twice_is_recorded_once(session):
    """审核 P2：全量脚本重跑、页面多点几次重算，同一差异只记一条；差异再变才记新的一条。"""
    seed_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    _close(session)
    seed_line(session, P1, "O9", "111", "100", "0")
    session.flush()
    first = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    again = recalc_store_month(
        session, store_id=STORE, bill_month=MONTH, now=NOW + timedelta(hours=1)
    )
    same_now = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert (first.post_close_diffs, again.post_close_diffs, same_now.post_close_diffs) == (1, 0, 0)
    assert len(_diffs(session)) == 1
    seed_line(session, P1, "O10", "111", "50", "0")  # 差异又变了
    session.flush()
    changed = recalc_store_month(
        session, store_id=STORE, bill_month=MONTH, now=NOW + timedelta(hours=2)
    )
    assert changed.post_close_diffs == 1 and len(_diffs(session)) == 2


def test_closed_month_records_a_frozen_item_that_is_no_longer_calculated(session):
    """审核 P2：冻结里有、这次算出来没有的商品行也记一条，新值为空。"""
    seed_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    frozen = len(rows(session))
    _close(session)
    session.execute(delete(SettlementOrderLine).where(SettlementOrderLine.store_id == STORE))
    session.flush()
    result = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    diffs = _diffs(session)
    assert result.post_close_diffs == frozen == len(diffs) >= 1
    assert all(d.new_values == {} and d.old_values for d in diffs)
    assert len(rows(session)) == frozen  # 冻结数不删


def test_store_level_only_change_still_counts_and_enqueues_layer_two(session):
    """审核 P3：只有店铺合计单列项 / 对平行变了，也不是「没变」，也给层二放全店行。"""
    seed_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    session.execute(delete(StoreMonthRecalcQueue))
    session.execute(
        update(WalmartBillLine)
        .where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.transaction_description == "WFS DiscountAdjustment",
        )
        .values(amount=Decimal("2.50"))
    )
    session.flush()
    result = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert result.items_written == 0 and result.status == "calculated"
    assert result.store_items_written >= 1
    alls = session.scalars(
        select(StoreMonthRecalcQueue).where(
            StoreMonthRecalcQueue.store_id == STORE_MONTH_ALL_STORES
        )
    ).all()
    assert len(alls) == 1


def test_recalc_idempotency_key_replays_conflicts_and_new_key_recalcs(session, monkeypatch):
    """终审 P2-04：同键同参回放、不重算、不再记日志；同键不同参 409；换新键再算一次。"""
    from app.modules.settlement_profit.models import OpsSettlementRecalcControlLog
    from app.modules.settlement_profit.store_month import service
    from app.modules.settlement_profit.store_month.schemas import RecalcRequest

    seed_month(session)
    calls = []
    real = service.recalc_store_month

    def counted(*args, **kwargs):
        calls.append(kwargs.get("store_id"))
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "recalc_store_month", counted)
    body = RecalcRequest(store_id=STORE, bill_month=MONTH)
    first = service.recalc(session, body, actor="u1", request_id="r1", idempotency_key="k-1")
    again = service.recalc(session, body, actor="u1", request_id="r2", idempotency_key="k-1")
    assert first.status == "calculated" and first.replayed is False
    assert again.replayed is True and again.status == first.status
    assert again.items_written == first.items_written and len(calls) == 1
    logs = session.scalars(
        select(OpsSettlementRecalcControlLog).where(
            OpsSettlementRecalcControlLog.idempotency_key == "k-1"
        )
    ).all()
    assert len(logs) == 1 and logs[0].details["result"]["status"] == "calculated"
    other_month = RecalcRequest(store_id=STORE, bill_month=date(2026, 11, 1))
    for payload, actor in ((other_month, "u1"), (body, "u2")):
        with pytest.raises(service.StoreMonthError) as conflict:
            service.recalc(session, payload, actor=actor, request_id="r3", idempotency_key="k-1")
        assert conflict.value.status_code == 409
        assert conflict.value.code == service.ERR_IDEMPOTENCY
    fresh = service.recalc(session, body, actor="u1", request_id="r4", idempotency_key="k-2")
    assert fresh.replayed is False and fresh.status == "unchanged" and len(calls) == 2


def test_recalc_same_key_at_the_same_time_rolls_back_and_replays(session, monkeypatch):
    """终审 P2-04：两个请求同时用同一个键——后写日志的撞唯一索引，整次回滚后按先到的结果回放。"""
    from app.modules.settlement_profit.models import OpsSettlementRecalcControlLog
    from app.modules.settlement_profit.store_month import service
    from app.modules.settlement_profit.store_month.schemas import RecalcRequest

    seed_month(session)
    body = RecalcRequest(store_id=STORE, bill_month=MONTH)
    winner = service.recalc(session, body, actor="u1", request_id="r1", idempotency_key="k-race")
    real_replay = service._replay_recalc
    seen = []

    def first_miss(*args, **kwargs):
        # 模拟后到的请求在先到的请求记日志之前查过一次「没用过」
        seen.append(1)
        return None if len(seen) == 1 else real_replay(*args, **kwargs)

    monkeypatch.setattr(service, "_replay_recalc", first_miss)
    late = service.recalc(session, body, actor="u1", request_id="r2", idempotency_key="k-race")
    assert late.replayed is True and late.status == winner.status and len(seen) == 2
    assert (
        len(
            session.scalars(
                select(OpsSettlementRecalcControlLog).where(
                    OpsSettlementRecalcControlLog.idempotency_key == "k-race"
                )
            ).all()
        )
        == 1
    )


def test_store_options_list_stores_without_results_and_one_can_be_recalculated(session):
    """#442 终审 P1-01：这个月一行结果都没有，店铺接口照样列出店铺（维表全部有效店），
    能对其中一家发起第一次重算并写出结果；没有账期的店也能选，重算返回 no_period。"""
    from app.modules.data_pages.models import LingxingStoreDimension
    from app.modules.settlement_profit.store_month import service
    from app.modules.settlement_profit.store_month.schemas import RecalcRequest

    other = "990000000000000079"
    for store_id, name in ((STORE, "ZZ1-测试店"), (other, "ZZ9-没有账期")):
        session.add(
            LingxingStoreDimension(
                source_account_ref=ACCOUNT,
                platform_code_raw="10008",
                platform_code="walmart",
                store_id=store_id,
                store_name=name,
                is_sync=True,
                synced_at=NOW,
            )
        )
    seed_month(session)
    assert rows(session) == []
    options = {o.store_id: o for o in service.stores(session, bill_month=MONTH).items}
    assert options[STORE].has_periods is True and options[STORE].store_name == "ZZ1-测试店"
    assert [p.period_key for p in options[STORE].periods] == [P1, P2]
    assert not options[other].periods
    assert options[other].has_periods is False
    first = service.recalc(
        session,
        RecalcRequest(store_id=STORE, bill_month=MONTH),
        actor="u1",
        request_id="r1",
        idempotency_key="k-first",
    )
    assert first.status == "calculated" and len(rows(session)) >= 1
    empty = service.recalc(
        session,
        RecalcRequest(store_id=other, bill_month=MONTH),
        actor="u1",
        request_id="r2",
        idempotency_key="k-empty",
    )
    assert empty.status == "no_period"


def test_twice_the_synthetic_volume_recalcs_well_under_sixty_seconds(session, capsys):
    """导师回复 39：用合成数据量的 2 倍测一次耗时，写进 PR 说明。

    一店一月约 1 万订单行（生产最大店约 5 千）。
    """
    seed_month(session)
    for index in range(10_000):
        seed_line(
            session, P1 if index % 2 else P2, f"V{index}", f"{index % 800:011d}", "9.99", "-1.5"
        )
    session.flush()
    started = time.monotonic()
    result = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    elapsed = time.monotonic() - started
    with capsys.disabled():
        print(
            f"\nstore_month recalc: 10000 order lines, {result.items_written} items, {elapsed:.2f}s"
        )
    assert elapsed < 60
    assert (
        session.scalar(
            select(func.count())
            .select_from(SettlementProfitItemMonth)
            .where(SettlementProfitItemMonth.store_id == STORE)
        )
        == 801
    )


def test_full_recalc_scope_dry_run_and_commit_blocker(session):
    from app.modules.settlement_profit.models import (
        STORE_MONTH_CONTROL_KEY,
        OpsSettlementRecalcControl,
    )
    from app.modules.settlement_profit.store_month import full_recalc

    seed_month(session)
    session.commit()  # 测试库：提交的是保存点，外层事务最后回滚
    pairs = full_recalc.scope(session, store_ids=[STORE])
    assert pairs == [(STORE, MONTH)]  # 两期都按分界日归 10 月
    report = full_recalc.run(session, pairs, commit=False, log=lambda _: None)
    assert report.by_status == {"calculated": 1} and not report.failed
    assert rows(session) == []  # 演练算完回滚
    control = session.get(OpsSettlementRecalcControl, STORE_MONTH_CONTROL_KEY)
    if control is None:
        control = OpsSettlementRecalcControl(control_key=STORE_MONTH_CONTROL_KEY, paused=False)
        session.add(control)
    control.paused = False
    session.flush()
    assert full_recalc.commit_blockers(session) == ["STORE_MONTH_RECALC_NOT_PAUSED"]
    control.paused = True
    session.flush()
    assert full_recalc.commit_blockers(session) == []
    report = full_recalc.run(session, pairs, commit=True, log=lambda _: None)
    assert report.by_status == {"calculated": 1} and len(rows(session)) == 1


def seed_paid_month(session):
    seed_month(session)
    for p in session.scalars(select(WalmartBillPeriod).where(WalmartBillPeriod.store_id == STORE)):
        p.line_count, p.walmart_total_payable = (
            (4, Decimal("16.50")) if p.report_key == P1 else (2, Decimal("8.50"))
        )
        p.payable_source = "walmart"
    second = session.scalar(
        select(SettlementOrderLine).where(
            SettlementOrderLine.store_id == STORE, SettlementOrderLine.period_key == P2
        )
    )
    second.cost_total_usd = Decimal("2")
    second.cost_total_cny = Decimal("14")
    session.flush()


def test_store_paid_summary_filters_stores_not_skus_and_rejects_partial_snapshots(session):
    from app.modules.settlement_profit.store_month.service import summary

    seed_paid_month(session)
    assert summary(session, bill_month=MONTH, store_ids=[STORE]).store_profit is None
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    filtered = summary(session, bill_month=MONTH, store_ids=[STORE], q="no-match", page=3)
    assert filtered.total == 0
    assert filtered.store_profit.profit_usd == "20.0000"
    assert filtered.store_profit.profit_cny == "143.3500"
    assert filtered.store_profit.period_count == 2
    assert summary(session, bill_month=MONTH, store_ids=["other"]).store_profit is None
    assert summary(session, bill_month=MONTH, store_ids=[STORE, "other"]).store_profit is None
    rec = session.scalar(
        select(SettlementReconcileStorePeriod).where(
            SettlementReconcileStorePeriod.store_id == STORE
        )
    )
    rec.detail = {}
    session.flush()
    assert summary(session, bill_month=MONTH, store_ids=[STORE]).store_profit_pending == "snapshot"


def test_period_items_reconcile_to_month_and_never_fall_back(session):
    from app.modules.settlement_profit.store_month.service import reconcile, summary

    seed_month(session)
    for row in session.scalars(
        select(WalmartBillPeriod).where(WalmartBillPeriod.store_id == STORE)
    ):
        row.line_count = 4 if row.report_key == P1 else 2
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read(**kw):
        return summary(session, bill_month=MONTH, store_ids=[STORE], **kw)

    month = read()
    a, b = month.periods
    first = read(period=a.value, q="111")
    second = read(period=b.value)
    assert first.total == second.total == 1
    assert first.items[0].sales_usd == "20.0000"
    assert second.items[0].sales_usd == "10.0000"
    assert first.items[0].cost_incomplete_lines == 0
    assert second.items[0].cost_incomplete_lines == 1
    for col in ("sales_usd", "transfer_fee_usd", "settlement_profit_usd"):
        assert Decimal(first.totals[col]) + Decimal(second.totals[col]) == Decimal(
            month.totals[col]
        )
    assert read(period=a.value, page=2).items == []
    assert read(period=a.value, q="other").total == 0
    assert read(period="invalid").total == 0
    assert all(
        "period_items_v1" not in r.detail
        for r in reconcile(session, bill_month=MONTH, store_ids=[STORE]).items
    )
    rec = session.scalar(
        select(SettlementReconcileStorePeriod).where(
            SettlementReconcileStorePeriod.store_id == STORE,
            SettlementReconcileStorePeriod.period_key == P1,
        )
    )
    rec.detail = {}
    session.flush()
    missing = read(period=a.value)
    assert missing.period_pending and not missing.items and not missing.totals
    assert read(period=b.value).total == 1


def test_manual_period_recalc_preserves_sibling_and_rebuilds_month(session):
    from app.modules.settlement_profit.store_month import service
    from app.modules.settlement_profit.store_month.schemas import RecalcRequest

    seed_month(session)

    def run(pk, key):
        return service.recalc(
            session,
            RecalcRequest(store_id=STORE, bill_month=MONTH, period_key=pk),
            actor="tester",
            request_id=None,
            idempotency_key=key,
        )

    run(None, "initial")
    rec = SettlementReconcileStorePeriod
    sibling = session.scalar(select(rec).where(rec.store_id == STORE, rec.period_key == P1))
    before = (sibling.content_hash, sibling.updated_at, sibling.calc_version)
    fees = session.scalars(
        select(SettlementStoreMonthItem).where(
            SettlementStoreMonthItem.store_id == STORE, SettlementStoreMonthItem.period_key == P1
        )
    ).all()
    fee_before = [(i.id, i.version, i.content_hash, i.review_status) for i in fees]
    assert fee_before
    assert run(P2, "same").status == "unchanged"
    # 两期都有新数据，只刷新第二期。第一期仍用原有的 20。
    for line in session.scalars(
        select(SettlementOrderLine).where(SettlementOrderLine.store_id == STORE)
    ):
        line.sales_usd = Decimal("100") if line.period_key == P1 else Decimal("12")
    session.flush()
    result = run(P2, "second")
    assert result.period_key == P2 and [r["period_key"] for r in result.reconcile] == [P2]
    assert rows(session)[0].sales_usd == Decimal("32")
    assert (sibling.content_hash, sibling.updated_at, sibling.calc_version) == before
    assert [(i.id, i.version, i.content_hash, i.review_status) for i in fees] == fee_before
    assert run(P2, "second").replayed
    with pytest.raises(service.StoreMonthError, match="请求编号"):
        run(P1, "second")
    with pytest.raises(service.StoreMonthError, match="账期已变化"):
        run("absent", "invalid")
    run(None, "all")
    assert rows(session)[0].sales_usd == Decimal("112")
    _close(session)
    assert run(P2, "locked").status == "skipped_closed"


def test_missing_sibling_does_not_silently_recalc_whole_month(session):
    seed_month(session)
    with pytest.raises(calc_module.PeriodRecalcError, match="STORE_MONTH_BASE_REQUIRED"):
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, period_key=P1)
    assert not rows(session)


def test_reserve_from_period_only_explains_payout_and_preserves_its(session):
    seed_month(session)
    period = session.get(WalmartBillPeriod, (ACCOUNT, STORE, P1))
    period.line_count = 4
    period.currency_code = "USD"
    period.payable_source = "walmart"
    period.walmart_total_payable = period.payable_amount = Decimal("12.50")
    period.walmart_account_rows_complete = True
    period.walmart_account_rows = [
        {
            "Transaction Type": "Reserve",
            "Transaction Description": "Funds withheld to cover future refunds",
            "Amount": "-4.00",
        }
    ]
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    rec = session.scalars(
        select(SettlementReconcileStorePeriod).where(
            SettlementReconcileStorePeriod.store_id == STORE,
            SettlementReconcileStorePeriod.period_key == P1,
        )
    ).one()
    assert rec.bill_total_usd == Decimal("16.50")
    paid = rec.detail["store_profit"]
    assert Decimal(paid["reserve_delta_usd"]) == -4
    assert Decimal(paid["profit_usd"]) == Decimal("13.50")
    assert rows(session)[0].transfer_fee_usd == -2


def test_classification_preserves_totals_filters_before_paging_and_keeps_old_snapshot(session):
    from app.modules.settlement_profit.store_month.service import reconcile, summary

    seed_period(session, P1, P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
    bills = [
        ("Sale", "Purchase", "Product Price", "0", "A"),
        ("Sale", "Purchase", "Promo Code", "-2.0001", "B"),
        ("Sale", "Purchase", "Total Walmart Funded Savings", "2.0001", "B"),
        ("Sale", "Purchase", "Commission on Product", "-3", "C"),
        ("Refund", "Return Refund", "Commission on Product", "1", "C"),
        ("Refund", "Return Refund", "Extra Savings", "-0.50", "C"),
        ("Sale", "Purchase", "Extra Savings", "0.50", "C"),
    ]
    seed_bill(session, P1, P1_DATE, bills)
    for item in ("A", "B", "C"):
        seed_line(session, P1, item, item, "0", "-2" if item == "C" else "0", cost="0")
    session.flush()
    report = session.get(WalmartBillPeriod, (ACCOUNT, STORE, P1))
    report.line_count = len(bills)
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read(**kw):
        return summary(session, bill_month=MONTH, store_ids=[STORE], **kw)

    legacy = read()
    assert legacy.total == 3
    assert legacy.items[1].promotion_usd == "0.0000"
    assert legacy.items[1].platform_subsidy_usd is None
    for period in (None, legacy.periods[0].value):
        opts = dict(split_fees=True, hide_zero=True, period=period, page_size=1)
        first = read(**opts)
        assert first.total == 2
        assert first.hidden_zero_rows == first.hidden_gap_rows == 1
        assert first.unsplit_rows == 0
        assert first.items[0].item_id == "B"
        assert first.items[0].platform_subsidy_usd == "2.0001"
        assert first.items[0].promotion_usd == "-2.0001"
        assert first.items[0].settlement_profit_usd == "0.0000"
        other = read(**opts, page=2)
        assert other.totals == first.totals
        assert other.totals["platform_subsidy_usd"] == "2.5001"
        assert other.totals["settlement_profit_usd"] == legacy.totals["settlement_profit_usd"]
        assert other.items[0].commission_usd == "-3.0000"
        assert other.items[0].refund_usd == "0.5000"
        assert other.items[0].platform_subsidy_usd == "0.5000"
        assert read(**opts, q="A").hidden_zero_rows == 1
    assert read(split_fees=True).total == 3
    assert (
        "fee_parts_v1"
        not in reconcile(session, bill_month=MONTH, store_ids=[STORE]).items[0].detail
    )
    rec = session.scalar(select(SettlementReconcileStorePeriod).filter_by(store_id=STORE))
    assert "fee_parts_v1" not in rec.detail
    rec.detail = {k: v for k, v in rec.detail.items() if k != "period_items_v1"}
    session.flush()
    old = read(split_fees=True)
    assert old.unsplit_rows == 3
    assert old.items[2].commission_usd == "-2.0000"
    assert old.items[2].platform_subsidy_usd is None


def test_split_wfs_parent_children_and_found_inventory_count_once(session, monkeypatch):
    from app.modules.settlement_profit.store_month.compute import WfsLineIn
    from app.modules.settlement_profit.store_month.service import summary

    seed_period(session, P1, P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
    seed_bill(session, P1, P1_DATE, [("Adjustment", "WFS FoundInventory", "Item Fees", "-8", None)])
    session.flush()
    real_loader = calc_module.load_inputs

    def load(*args, **kwargs):
        data = real_loader(*args, **kwargs)
        data.settlement_wfs = [
            WfsLineIn("p", None, P1, "InventoryRemovalOrder", "", None, Decimal("-4")),
            WfsLineIn("a", "p", P1, "InventoryRemovalOrder", "111", None, Decimal("-3")),
            WfsLineIn("b", "p", P1, "InventoryRemovalOrder", "222", None, Decimal("-1")),
            WfsLineIn("f", None, P1, "FoundInventory", "111", None, Decimal("-8")),
            WfsLineIn("r", None, P1, "ReturnProcessingFee", "111", None, Decimal("-2")),
            WfsLineIn("l", None, P1, "LostInventory", "111", None, Decimal("8")),
            WfsLineIn("d", None, P1, "InventoryDisposalOrder", "111", None, Decimal("-1")),
            WfsLineIn("i", None, P1, "InboundTransportationFee", "111", None, Decimal("-5")),
            WfsLineIn("c", None, P1, "Charge", "333", None, Decimal("-1")),
            WfsLineIn("v", None, P1, "Refund", "333", None, Decimal("1")),
        ]
        return data

    from app.modules.settlement_profit.store_month import display_sources

    monkeypatch.setattr(calc_module, "load_inputs", load)
    monkeypatch.setattr(
        display_sources,
        "settlement_lines",
        lambda *_: load(session, store_id=STORE, bill_month=MONTH).settlement_wfs,
    )
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    old = summary(session, bill_month=MONTH, store_ids=[STORE])
    data = summary(session, bill_month=MONTH, store_ids=[STORE], split_fees=True, hide_zero=True)
    assert data.total == 3
    assert data.unsplit_rows == 0
    a, b, c = data.items
    assert a.fee_parts["other_wfs_service_usd"] == {
        "FoundInventory": "-8.0000",
        "LostInventory": "8.0000",
    }
    assert a.disposal_loss_usd == "-4.0000"
    assert a.return_fee_usd == "-2.0000"
    assert a.settlement_profit_usd == "-6.0000"
    assert b.disposal_loss_usd == "-1.0000"
    assert c.other_wfs_service_usd == "0.0000"
    assert data.totals["settlement_profit_usd"] == old.totals["settlement_profit_usd"] == "-7.0000"


def test_cross_period_reversal_retained_and_missing_sibling_falls_back(session, monkeypatch):
    from app.modules.settlement_profit.store_month.compute import WfsLineIn
    from app.modules.settlement_profit.store_month.service import summary

    seed_month(session)
    real_loader = calc_module.load_inputs

    def load(*args, **kwargs):
        data = real_loader(*args, **kwargs)
        data.settlement_wfs = [
            WfsLineIn("f1", None, P1, "Charge", "444", None, Decimal("-1.23")),
            WfsLineIn("f2", None, P2, "Charge", "444", None, Decimal("1.23")),
        ]
        return data

    from app.modules.settlement_profit.store_month import display_sources

    monkeypatch.setattr(calc_module, "load_inputs", load)
    monkeypatch.setattr(
        display_sources,
        "settlement_lines",
        lambda *_: load(session, store_id=STORE, bill_month=MONTH).settlement_wfs,
    )
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read():
        return summary(
            session, bill_month=MONTH, store_ids=[STORE], q="444", split_fees=True, hide_zero=True
        )

    view = read()
    assert view.total == 1 and view.hidden_zero_rows == 0
    assert view.items[0].other_wfs_service_usd == "0.0000"
    assert view.unsplit_rows == 0
    rec = session.scalar(
        select(SettlementReconcileStorePeriod).filter_by(store_id=STORE, period_key=P2)
    )
    assert "fee_parts_v1" not in rec.detail
    rec.detail = {k: v for k, v in rec.detail.items() if k != "period_items_v1"}
    session.flush()
    assert read().unsplit_rows == 1


def test_tax_parts_keep_offsetting_activity_and_original_profit(session):
    from app.modules.settlement_profit.store_month.service import summary

    seed_period(session, P1, P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
    bills = [
        ("Sale", "Purchase", "Product tax", "6", "order"),
        ("Sale", "Purchase", "Product tax withheld", "-6", "order"),
        ("Refund", "Return Refund", "Product tax", "-1", "order"),
        ("Refund", "Return Refund", "Product tax withheld", "1", "order"),
    ]
    seed_bill(session, P1, P1_DATE, bills)
    seed_line(session, P1, "order", "101", "0", "0", cost="0")
    session.flush()
    session.get(WalmartBillPeriod, (ACCOUNT, STORE, P1)).line_count = len(bills)
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    data = summary(session, bill_month=MONTH, store_ids=[STORE], split_fees=True, hide_zero=True)
    assert data.total == 1
    row = data.items[0]
    assert row.tax_withheld_usd == row.settlement_profit_usd == "0.0000"
    assert row.fee_parts["tax_withheld_usd"] == {"买家支付税费": "5.0000", "平台扣税": "-5.0000"}


def test_legacy_tax_parts_do_not_block_other_columns(session):
    from app.modules.settlement_profit.store_month.service import summary

    seed_period(session, P1, P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
    bills = [
        ("Sale", "Purchase", "Product tax", "2", "order"),
        ("Sale", "Purchase", "Product tax withheld", "-3", "order"),
    ]
    seed_bill(session, P1, P1_DATE, bills)
    seed_line(session, P1, "order", "101", "0", "0", cost="0")
    session.flush()
    session.get(WalmartBillPeriod, (ACCOUNT, STORE, P1)).line_count = len(bills)
    line = session.scalar(select(SettlementOrderLine).filter_by(store_id=STORE))
    line.tax_withheld_usd = line.settlement_amount_usd = Decimal("-1")
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    rec = session.scalar(select(SettlementReconcileStorePeriod).filter_by(store_id=STORE))
    rec.detail = {**rec.detail, "fee_parts_v1": {"i:101": {}}}
    session.flush()
    data = summary(session, bill_month=MONTH, store_ids=[STORE], income_view=True)
    row = data.items[0]
    assert row.income_status == "current"
    assert row.tax_withheld_usd == row.settlement_profit_usd == "-1.0000"
    assert row.fee_parts["tax_withheld_usd"] == {"买家支付税费": "2.0000", "平台扣税": "-3.0000"}


def test_income_projection_and_month_fx(session):
    from app.modules.settlement_profit.store_month.service import summary

    session.add(
        LingxingFxRate(
            rate_month="2026-10", currency_code="USD", my_rate=Decimal("7"), source="seed"
        )
    )
    session.add(
        LingxingFxRate(
            rate_month="2026-11", currency_code="USD", my_rate=Decimal("8"), source="seed"
        )
    )
    seed_period(session, P2, P2_DATE, date(2026, 10, 20), date(2026, 11, 2))
    rows = [
        ("Sale", "Purchase", "Product Price", "100", "o"),
        ("Sale", "Purchase", "Promo Code", "-10", "o"),
        ("Sale", "Purchase", "Shipping", "3", "o"),
        ("Sale", "Purchase", "Extra Discount", "4", "o"),
        ("Dispute Settlement", "Customer Return Reversal", "Product Price", "2", "o"),
        ("Refund", "Return Refund", "Product Price", "-10", "o"),
        ("Rewards", "Walmart Sales Rewards", "Reward", "1", None),
    ]
    seed_bill(session, P2, P2_DATE, rows)
    seed_line(session, P2, "o", "101", "100", "0", cost="10")
    session.flush()
    session.scalar(
        select(WalmartBillPeriod).filter_by(store_id=STORE, report_key=P2)
    ).line_count = len(rows)
    line = session.scalar(select(SettlementOrderLine).filter_by(store_id=STORE, period_key=P2))
    line.promotion_usd = Decimal("-10")
    line.refund_usd = Decimal("-8")
    line.settlement_amount_usd = Decimal("82")
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read(**kwargs):
        return summary(session, bill_month=MONTH, store_ids=[STORE], income_view=True, **kwargs)

    data = read()
    assert Decimal(data.bill_fx_rate) == 7
    baseline = summary(session, bill_month=MONTH, store_ids=[STORE])
    assert data.store_columns == baseline.store_columns
    assert any(c.kind == "unassigned_bill" for c in data.store_columns)
    for view in [data, read(period=data.periods[0].value)]:
        row = view.items[0]
        assert row.other_income_usd == "3.0000"
        assert row.refund_usd == "-10.0000"
        assert row.sales_revenue_usd == "100.0000"
        assert row.net_profit_usd == row.settlement_profit_usd == "72.0000"
        assert row.net_profit_cny == row.settlement_profit_cny == "586.0000"
        for currency, expected in (("usd", "72"), ("cny", "586")):
            parts = row.fee_parts[f"settlement_profit_{currency}"]
            assert set(parts) == {"sales_usd", "promotion_usd", "refund_usd", "cost"}
            assert sum(map(Decimal, parts.values())) == Decimal(expected)
        assert Decimal(row.profit_margin) == Decimal(row.net_profit_margin) == Decimal("0.72")
    assert summary(session, bill_month=MONTH, store_ids=[STORE]).items[0].refund_usd == "-8.0000"
    rec = session.scalar(
        select(SettlementReconcileStorePeriod).filter_by(store_id=STORE, period_key=P2)
    )
    assert "income_v1" not in rec.detail
    rec.detail = {k: v for k, v in rec.detail.items() if k != "period_items_v1"}
    session.flush()
    assert read().items[0].profit_margin is None
    assert read().income_legacy_rows == 1


def test_income_reward_and_missing_rate(session):
    from app.modules.settlement_profit.store_month.service import summary

    for period, day, orders in [(P1, P1_DATE, ["101", "102"]), (P2, P2_DATE, ["103"])]:
        seed_period(session, period, day, day, day)
        rows = [("Sale", "Purchase", "Product Price", "10", o) for o in orders]
        if period == P1:
            rows.append(("Rewards", "Walmart Sales Rewards", "Reward", "1", None))
        seed_bill(session, period, day, rows)
        for o in orders:
            seed_line(session, period, o, o, "10", "0")
        session.flush()
        session.scalar(
            select(WalmartBillPeriod).filter_by(store_id=STORE, report_key=period)
        ).line_count = len(rows)
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read(**kwargs):
        return summary(session, bill_month=MONTH, store_ids=[STORE], income_view=True, **kwargs)

    data = read()
    assert data.bill_fx_status == "missing"
    assert [r.other_income_usd for r in data.items] == ["0.3300", "0.3300", "0.3400"]
    assert read(q="103").items[0].sales_revenue_usd == "10.3400"
    assert all(r.settlement_profit_usd == "7.0000" for r in data.items)
    assert data.totals["settlement_profit_usd"] == "21.0000"
    assert sum(Decimal(read(period=p.value).totals["other_income_usd"]) for p in data.periods) == 1


def test_income_zero_revenue_and_no_sales_basis(session):
    from app.modules.settlement_profit.store_month.service import summary

    seed_period(session, P1, P1_DATE, P1_DATE, P1_DATE)
    seed_bill(
        session,
        P1,
        P1_DATE,
        [
            ("Rewards", "Walmart Sales Rewards", "Reward", "10", None),
            ("Adjustment", "Unmapped", "Unknown", "-1", None),
            ("Sale", "Purchase", "Shipping", "2", None),
            ("Refund", "Return Refund", "Product Price", "-2", "a"),
        ],
    )
    seed_line(session, P1, "a", "101", "0", "0", cost="0")
    session.flush()
    line = session.scalar(select(SettlementOrderLine).filter_by(store_id=STORE, period_key=P1))
    line.refund_usd = line.settlement_amount_usd = Decimal("-2")
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    data = summary(session, bill_month=MONTH, store_ids=[STORE], income_view=True, hide_zero=True)
    assert data.income_pending_rows == 2
    assert data.items[0].sales_revenue_usd == "0.0000"
    assert data.items[0].settlement_profit_usd == "-2.0000"
    assert data.items[0].profit_margin is data.items[0].net_profit_margin is None
    assert data.totals["profit_margin"] is data.totals["net_profit_margin"] is None
    assert (
        sum(Decimal(c.amount_usd) for c in data.store_columns if c.kind == "unassigned_bill") == 11
    )


def test_platform_fee_archive_overlap_lookup_and_fee_only_product(session):
    import json
    from uuid import uuid4

    from app.modules.settlement_profit.store_month.service import summary

    seed_period(session, P1, P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
    seed_bill(session, P1, P1_DATE, [("Sale", "Purchase", "Product Price", "30", "o")])
    seed_line(session, P1, "o", "101", "30", "0", cost="0", msku="A")
    session.flush()
    # 隔离同名临时表，执行实际 JSONB 读取和去重查询，无需触发真实采集。
    for table in [
        "gov_integration_sync_runs",
        "gov_wfs_settlement_collections",
        "gov_integration_sync_run_work_items",
        "ods_api_raw_request_refs",
        "ods_api_raw_blobs",
    ]:
        session.execute(
            text(
                f"create temp table {table} on commit drop "
                f"as select * from public.{table} with no data"
            )
        )
    for day, amount in [(20, "-12"), (21, "-5")]:
        run = uuid4()
        session.execute(
            text("""insert into gov_integration_sync_runs (id,source_account_ref,interface_key)
                values (:r,'primary','wfsProfitOrder')"""),
            {"r": run},
        )
        session.execute(
            text("""insert into gov_wfs_settlement_collections
        (id,run_id,store_id,source_account_ref,window_start,window_end,collection_status,finished_at,expected_total,captured_count,wfs_scope_status)
        values (:id,:r,:s,'primary','2026-10-06','2026-10-19',
        'verified',:at,2,2,'verified_wfs')"""),
            dict(id=uuid4(), r=run, s=STORE, at=NOW.replace(day=day)),
        )
        for lookup in (0, 1):
            work, blob = uuid4(), uuid4()
            params = {
                "endpoint": "/basicOpen/finance/settlement/profitList",
                "store_id": STORE,
                "order_lookup_count": lookup,
                "start_date": "2026-10-06",
                "end_date": "2026-10-19",
            }
            session.execute(
                text("""insert into gov_integration_sync_run_work_items
            (id,run_id,scope_key,offset_value,response_count,request_safe_params,status)
            values (:w,:r,'scope',0,2,cast(:p as jsonb),'succeeded')"""),
                dict(w=work, r=run, p=json.dumps(params)),
            )
            session.execute(
                text("""insert into ods_api_raw_request_refs
                    (work_item_id,run_id,raw_blob_id,is_success)
            values (:w,:r,:b,true)"""),
                dict(w=work, r=run, b=blob),
            )
            rows = [
                dict(
                    uniqueId=m,
                    storeId=STORE,
                    platformCode="10008",
                    currency="USD",
                    settlementTime="2026-10-07",
                    platformOrderNo=o,
                    msku=m,
                    localSku="sku-" + m,
                    profitItems=dict(
                        customPromotionFee=amount,
                        otherPromotionFee="-100",
                        walmartPlatformReviewInvitationFee="-100",
                        walmartSemPromotionFee="-100",
                    ),
                )
                for m, o in [("A", "o"), ("B", "fee-only")]
            ]
            session.execute(
                text("""insert into ods_api_raw_blobs (id,storage_mode,payload_json)
                values (:id,'database',cast(:p as jsonb))"""),
                dict(id=blob, p=json.dumps({"data": {"totalCount": 2, "dataList": rows}})),
            )
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read(**kwargs):
        return summary(
            session,
            bill_month=MONTH,
            store_ids=[STORE],
            platform_view=True,
            hide_zero=True,
            **kwargs,
        )

    data = read()
    assert data.total == 2
    assert data.platform_fee_issues == []
    assert data.totals["other_platform_fees_usd"] == "-10.0000"
    assert data.totals["settlement_profit_usd"] == "20.0000"
    assert {r.msku: r.settlement_profit_usd for r in data.items} == {"A": "25.0000", "B": "-5.0000"}
    assert all(
        r.fee_parts["other_platform_fees_usd"] == {"customPromotionFee": "-5.0000"}
        for r in data.items
    )
    assert read(q="B").total == read(period=data.periods[0].value, q="sku-B").total == 1
    old = summary(session, bill_month=MONTH, store_ids=[STORE], income_view=True)
    assert old.total == 2 and old.totals["settlement_profit_usd"] == "20.0000"
    assert (
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW).status == "unchanged"
    )


def test_platform_fee_allocation_and_refund(session, monkeypatch):
    from app.modules.settlement_profit.store_month import platform_sources
    from app.modules.settlement_profit.store_month.service import summary

    for pk, day, orders in [(P1, P1_DATE, ["101", "102"]), (P2, P2_DATE, ["103"])]:
        seed_period(session, pk, day, day, day)
        seed_bill(
            session, pk, day, [("Sale", "Purchase", "Product Price", "10", o) for o in orders]
        )
        for o in orders:
            seed_line(session, pk, o, o, "10", "0", cost="0", msku=o)
        session.flush()
        session.scalar(
            select(WalmartBillPeriod).filter_by(store_id=STORE, report_key=pk)
        ).line_count = len(orders)
    session.flush()
    monkeypatch.setattr(
        platform_sources,
        "promotions",
        lambda *_: (
            [
                (P1_DATE, "", "", None, Decimal("-0.02"), "x1"),
                (P1_DATE, "", "", None, Decimal("-0.98"), "x2"),
                (P2_DATE, "103", "103", None, Decimal("0.10"), "y"),
            ],
            set(),
        ),
    )
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read(**kwargs):
        return summary(session, bill_month=MONTH, store_ids=[STORE], platform_view=True, **kwargs)

    assert [r.other_platform_fees_usd for r in read().items] == ["-0.3300", "-0.3300", "-0.2400"]
    assert read(q="103").totals["other_platform_fees_usd"] == "-0.2400"
    assert Decimal(read().totals["settlement_profit_usd"]) == sum(
        Decimal(read(period=p.value).totals["settlement_profit_usd"]) for p in read().periods
    )
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, period_key=P1, now=NOW)
    assert read(q="103").totals["other_platform_fees_usd"] == "-0.2400"
    assert sum(
        Decimal(read(period=p.value).totals["other_platform_fees_usd"]) for p in read().periods
    ) == Decimal("-0.9")


def test_packing_conversion_never_turns_rounding_into_income():
    from app.modules.settlement_profit.store_month.platform_fees import _packing_usd

    for rate in (Decimal("6.4"), Decimal("7.1"), Decimal("7.3")):
        amounts = [Decimal("-0.01")] * 100 + [Decimal("0")]
        converted = _packing_usd(amounts, rate)
        assert converted[-1] == 0
        assert all(v <= 0 for v in converted)
        assert sum(converted) == (Decimal("-1") / rate).quantize(Decimal("0.0001"))


def test_platform_packing_by_shipped_units_and_duplicate_protection(session):
    from app.modules.settlement_profit.models import FinShippingDetailItem, FinShippingList
    from app.modules.settlement_profit.store_month.service import summary

    seed_period(session, P1, P1_DATE, P1_DATE, P1_DATE)
    seed_bill(session, P1, P1_DATE, [("Sale", "Purchase", "Product Price", "10", "101")])
    session.add(
        LingxingFxRate(
            rate_month="2026-10", currency_code="USD", my_rate=Decimal("7"), source="seed"
        )
    )
    stamp = NOW.replace(month=10, day=21)
    common = dict(
        source_account_ref=ACCOUNT,
        store_id=STORE,
        shipping_list_code="SP-test",
        synced_at=stamp,
        updated_at=stamp,
        row_hash="s" * 64,
    )
    session.add(
        FinShippingList(
            **common,
            delivery_at=stamp,
            shipping_list_status="2",
            detail_synced_at=stamp,
            raw_row={
                "logisticsDetails": {
                    "otherCostRemark": "打包费",
                    "otherCost": "28",
                    "otherCurrency": "CNY",
                }
            },
        )
    )
    session.execute(
        text("""create temp table ods_lingxing_wfs_cost_valuation_flow on commit drop
        as select * from public.ods_lingxing_wfs_cost_valuation_flow with no data""")
    )
    for m, qty in [("101", 1), ("102", 3)]:
        seed_line(session, P1, m, m, "10", "0", cost="0", msku=m)
        session.add(
            FinShippingDetailItem(
                **common,
                msku=m,
                sku=m,
                other_cost=Decimal(0),
                delivery_num=Decimal(qty),
                raw_row={},
            )
        )
        session.execute(
            text("""insert into ods_lingxing_wfs_cost_valuation_flow
        (source_account_ref,store_id,cost_source,msku,is_current,other_total_amount)
        values ('primary',:store,'shipment:SP-test',:m,true,0)"""),
            dict(store=STORE, m=m),
        )
    session.flush()

    def view():
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
        return summary(session, bill_month=MONTH, store_ids=[STORE], platform_view=True)

    data = view()
    assert [r.other_platform_fees_usd for r in data.items] == ["-1.0000", "-3.0000"]
    assert data.totals["settlement_profit_usd"] == "20.0000"
    assert data.totals["settlement_profit_cny"] == "140.0000"
    assert "promotion" in data.platform_fee_issues
    session.execute(
        text("""update pg_temp.ods_lingxing_wfs_cost_valuation_flow
        set other_total_amount=7 where msku='101'""")
    )
    held = view()
    assert held.totals["settlement_profit_usd"] == "20.0000"
    assert "packing" in held.platform_fee_issues
    assert held.items[0].other_platform_fees_usd is None


def test_platform_unresolved_does_not_deduct_again(session, monkeypatch):
    from app.modules.settlement_profit.store_month import platform_sources
    from app.modules.settlement_profit.store_month.compute import WfsLineIn
    from app.modules.settlement_profit.store_month.service import summary

    seed_period(session, P1, P1_DATE, P1_DATE, P1_DATE)
    seed_bill(session, P1, P1_DATE, [("Sale", "Purchase", "Product Price", "0", "o")])
    seed_line(session, P1, "o", "101", "0", "0", cost="0", msku="A")
    session.flush()
    monkeypatch.setattr(
        platform_sources,
        "promotions",
        lambda *_: (
            [
                (P1_DATE, "", "", None, Decimal("-1"), "x"),
                (P1_DATE, "o", "B", None, Decimal("-9"), "conflict"),
            ],
            set(),
        ),
    )
    loader = calc_module.load_inputs

    def load(*args, **kwargs):
        data = loader(*args, **kwargs)
        data.settlement_wfs = [
            WfsLineIn("d", None, P1, "InventoryDisposalOrder", "101", Decimal("5"), Decimal("-2")),
            WfsLineIn("r", None, P1, "InventoryRemovalOrder", "101", Decimal("8"), Decimal("-3")),
        ]
        return data

    from app.modules.settlement_profit.store_month import display_sources

    monkeypatch.setattr(calc_module, "load_inputs", load)
    monkeypatch.setattr(
        display_sources,
        "settlement_lines",
        lambda *_: load(session, store_id=STORE, bill_month=MONTH).settlement_wfs,
    )
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)

    def read():
        return summary(
            session, bill_month=MONTH, store_ids=[STORE], platform_view=True, hide_zero=True
        )

    data = read()
    assert set(data.platform_fee_issues) == {"match", "sales", "disposal"}
    assert data.items[0].disposal_loss_usd == "-5.0000"
    assert data.items[0].other_platform_fees_usd is None
    assert data.items[0].net_profit_usd == "-5.0000"
    rec = session.scalar(
        select(SettlementReconcileStorePeriod).filter_by(store_id=STORE, period_key=P1)
    )
    assert "platform_fees_v1" not in rec.detail
    rec.detail = {k: v for k, v in rec.detail.items() if k != "period_items_v1"}
    session.flush()
    assert read().platform_fee_issues == ["legacy"]
    assert read().totals["other_platform_fees_usd"] is None


@pytest.mark.parametrize("missing_details", [False, True])
def test_display_only_profit_identity(session, monkeypatch, missing_details):
    """同一数据对照原列表与展示列表，涵盖跨月汇率、缺明细、筛选和分页。"""
    from app.modules.settlement_profit.store_month import platform_sources, service

    seed_month(session)
    for pk, count in ((P1, 4), (P2, 2)):
        session.get(WalmartBillPeriod, (ACCOUNT, STORE, pk)).line_count = count
    session.flush()
    monkeypatch.setattr(
        platform_sources,
        "promotions",
        lambda *_: ([(date(2026, 10, 10), "O1", "SYN-A", None, Decimal("-50.00"), "ref")], set()),
    )
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    recs = session.scalars(select(SettlementReconcileStorePeriod).filter_by(store_id=STORE)).all()
    for rec in recs:
        assert not {"fee_parts_v1", "income_v1", "platform_fees_v1"}.intersection(rec.detail)
        if missing_details:
            rec.frozen_at = NOW
    session.flush()

    def query(**kw):
        return service.summary(session, bill_month=MONTH, store_ids=[STORE], **kw)

    for period in [None, *(p.value for p in query().periods)]:
        for options in [{}, {"q": "111"}, {"q": "not-found"}, {"page": 2, "page_size": 1}]:
            baseline = query(period=period, **options)
            result = query(period=period, platform_view=True, hide_zero=True, **options)
            assert result.store_profit == baseline.store_profit
            assert result.store_columns == baseline.store_columns
            assert (
                result.totals["settlement_profit_usd"] == baseline.totals["settlement_profit_usd"]
            )
            for old, new in zip(baseline.items, result.items, strict=True):
                assert (old.store_id, old.item_id, old.msku) == (
                    new.store_id,
                    new.item_id,
                    new.msku,
                )
                assert old.settlement_profit_usd == new.settlement_profit_usd == new.net_profit_usd
                assert old.settlement_profit_cny == new.settlement_profit_cny == new.net_profit_cny
                assert old.cost_total_usd == new.cost_total_usd
                assert (old.fx_rate, old.fx_status) == (new.fx_rate, new.fx_status)
                if missing_details:
                    assert new.other_platform_fees_usd is None and new.sales_revenue_usd is None
                elif not period:
                    assert new.other_platform_fees_usd == "-50.0000"
                    assert new.fx_status == "mixed"
            assert not session.dirty and not session.new and not session.deleted


def test_display_bills_matches_original_across_periods(session):
    from app.modules.settlement_profit.order_review.calc import load_bill_rows
    from app.modules.settlement_profit.store_month.display_sources import _display_bills

    seed_month(session)
    keys = [P2, P1, "no-such-period"]
    expected = {
        key: load_bill_rows(session, source_account_ref=ACCOUNT, store_id=STORE, period_key=key)
        for key in keys
    }
    assert expected[P1] and expected[P2]
    assert _display_bills(session, STORE, keys) == expected


def sample_export(session, currency):
    from io import BytesIO
    from xml.etree import ElementTree
    from zipfile import ZipFile

    from app.modules.settlement_profit.store_month.export import ProfitExportRequest, workbook

    request = ProfitExportRequest(
        bill_month=MONTH,
        currency=currency,
        sort_key="sample",
        sort_order="ascend",
        columns=["store", "item", "sku", "sample", "profit_usd"],
    )
    data, count = workbook(session, request, [STORE])
    assert count == 1
    with ZipFile(BytesIO(data)) as archive:
        root = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    header, row = root.findall(".//{*}row")
    assert "".join(header[3].itertext()) == "样品费"
    return {c.attrib["r"]: "".join(c.itertext()) for c in row}


def test_sample_fee_lifecycle(session):
    from app.modules.settlement_profit.store_month import sample_fees as fees
    from app.modules.settlement_profit.store_month.calc import PeriodRecalcError

    seed_paid_month(session)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH)
    original = rows(session)[0].settlement_profit_usd
    data = dict(store_id=STORE, bill_month=MONTH)
    save = fees.Save(**data, version=0, amount="71", currency_code="CNY")
    result = fees.change(session, save, "finance", "sample-1")
    assert result.status == "allocated" and Decimal(result.allocated_usd) == 10
    assert fees.change(session, save, "finance", "sample-1").replayed
    assert rows(session)[0].settlement_profit_usd == original - 10
    assert rows(session)[0].sample_fee_cny == -71
    for currency, expected in [("USD", -10), ("CNY", -71)]:
        cells = sample_export(session, currency)
        assert Decimal(cells["D2"]) == expected
        assert Decimal(cells["E2"]) == getattr(
            rows(session)[0], "settlement_profit_" + currency.lower()
        )
    from app.modules.settlement_profit.store_month.paging import PageRequest

    filters = dict(
        bill_month=MONTH,
        store_ids=[STORE],
        split_fees=True,
        hide_zero=True,
        platform_view=True,
        presentation=PageRequest(currency="CNY", sort="sample"),
    )
    summary = fees.service.summary(session, **filters)
    assert Decimal(summary.items[0].display.values["sample_fee_usd"]) == -71
    assert Decimal(summary.stats.values["sample_fee_usd"]) == -71
    assert Decimal(summary.totals["sample_fee_usd"]) == -10
    assert Decimal(summary.store_profit.profit_usd) == 10
    assert Decimal(summary.store_profit.profit_cny) == Decimal("72.35")
    assert (
        fees.service.summary(session, **filters, q="no-match").store_profit == summary.store_profit
    )
    for period, amount in zip(summary.periods, ["-6.67", "-3.33"], strict=True):
        view = fees.service.summary(session, **filters, period=period.value)
        assert Decimal(view.items[0].sample_fee_usd) == Decimal(amount)
    details = session.scalars(
        select(SettlementReconcileStorePeriod)
        .where(SettlementReconcileStorePeriod.store_id == STORE)
        .order_by(SettlementReconcileStorePeriod.period_key)
    ).all()
    assert [Decimal(r.detail["sample_fee_v1"]["sample_fee_usd"]) for r in details] == [
        Decimal("-6.67"),
        Decimal("-3.33"),
    ]
    assert all(r.diff_usd == 0 for r in details)
    with pytest.raises(PeriodRecalcError):
        recalc_store_month(session, **data, period_key=P1)
    with pytest.raises(fees.StoreMonthError):
        fees.change(session, save, "finance", "stale")
    updated = fees.change(
        session,
        fees.Save(**data, version=1, amount="6", currency_code="USD"),
        "finance",
        "sample-2",
    )
    assert rows(session)[0].settlement_profit_usd == original - 6
    assert len(updated.history) == 2
    revoked = fees.change(
        session,
        fees.Revoke(**data, version=2, reason="改错"),
        "finance",
        "sample-3",
        updated.history[0].id,
    )
    assert revoked.status == "revoked" and len(revoked.history) == 3
    assert (
        rows(session)[0].sample_fee_usd == 0 and rows(session)[0].settlement_profit_usd == original
    )
    session.add(
        SettlementMonthClose(**data, seq=1, action="close", actor_id="t", actor_role="finance")
    )
    session.flush()
    with pytest.raises(fees.StoreMonthError, match="已结账"):
        fees.change(
            session,
            fees.Save(**data, version=3, amount="6", currency_code="USD"),
            "finance",
            "closed",
        )


def test_sample_pending_and_failed_recalc_roll_back(session, monkeypatch):
    from app.modules.settlement_profit.store_month import sample_fees as fees

    seed_month(session)
    session.execute(delete(LingxingFxRate).where(LingxingFxRate.rate_month == "2026-10"))
    data = dict(store_id=STORE, bill_month=MONTH)
    save = fees.Save(**data, version=0, amount="71", currency_code="CNY")
    result = fees.change(session, save, "finance", "sample-pending")
    assert result.status == "pending_fx" and result.allocated_usd is None
    assert not sample_export(session, "USD").get("D2")
    assert "sample_fee_pending" in rows(session)[0].data_gaps
    session.execute(
        update(SettlementOrderLine).where(SettlementOrderLine.store_id == STORE).values(sales_usd=0)
    )
    recalc_store_month(session, **data)
    assert fees.ledger(session, save).status == "pending_sales"

    def fail(*args):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(fees.review, "_recalc_in_transaction", fail)
    with pytest.raises(RuntimeError, match="simulated failure"):
        fees.change(session, save.model_copy(update={"version": 1}), "finance", "failed")
    assert len(fees.ledger(session, save).history) == 1


def test_sample_http_recalculates_with_authorized_store(session, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.auth import Principal, get_optional_principal
    from app.db.session import get_db_session
    from app.modules.iam.rbac_repository import RbacRepository
    from app.modules.settlement_profit.store_month import router as api

    seed_paid_month(session)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="71",
        permissions=frozenset({api.READ_PERMISSION, api.ADJUST_PERMISSION, api.RECALC_PERMISSION}),
    )
    monkeypatch.setattr(
        RbacRepository,
        "resolve_business_scope",
        lambda self, p, scope_type: {"source_account": {"primary"}, "finance_store": {STORE}}[
            scope_type
        ],
    )
    client = TestClient(app)
    base = "/api/finance/settlement-profit"
    url = base + "/sample-fees"
    scope = {"store_id": STORE, "bill_month": MONTH.isoformat()}
    assert client.get(url, params=scope).json()["data"]["status"] == "empty"
    saved = client.post(
        url,
        json={**scope, "amount": "10", "version": 0, "currency_code": "USD"},
        headers={"Idempotency-Key": "sample-http"},
    )
    assert saved.status_code == 200
    revision = saved.json()["data"]["history"][0]
    assert revision["actor"] == "71"
    totals = client.get(base + "/summary", params=scope).json()["data"]
    assert Decimal(totals["totals"]["sample_fee_usd"]) == -10
    assert Decimal(totals["store_profit"]["profit_usd"]) == 10
    result = client.post(
        url + "/" + revision["id"] + "/revoke",
        json={**scope, "version": 1, "reason": "wrong store"},
        headers={"Idempotency-Key": "sample-revoke-http"},
    )
    assert result.json()["data"]["status"] == "revoked"
    after = client.get(base + "/summary", params=scope).json()["data"]
    assert Decimal(after["store_profit"]["profit_usd"]) == 20


def test_profit_export_all_pages_and_currency(session):
    from io import BytesIO
    from xml.etree import ElementTree
    from zipfile import ZipFile

    from app.modules.settlement_profit.store_month.export import ProfitExportRequest, workbook

    session.add(
        LingxingFxRate(
            rate_month="2026-10", currency_code="USD", my_rate=Decimal("7"), source="seed"
        )
    )

    seed_period(session, P1, P1_DATE, P1_DATE, P1_DATE)
    seed_bill(
        session,
        P1,
        P1_DATE,
        [("Sale", "Purchase", "Product Price", str(100 + i), f"sale-{i}") for i in range(103)],
    )
    for i in range(103):
        seed_line(session, P1, f"sale-{i}", f"00999{i:04}", str(100 + i), "0", msku=f"extra-{i}")
    session.flush()
    session.scalar(
        select(WalmartBillPeriod).filter_by(store_id=STORE, report_key=P1)
    ).line_count = 103
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    payload = ProfitExportRequest(
        bill_month=MONTH,
        currency="USD",
        sort_key="sales",
        sort_order="descend",
        columns=["store", "item", "sku", "sales", "cost_usd", "profit_usd", "margin"],
    )
    assert workbook(session, payload.model_copy(update={"q": "009990000"}), [STORE])[1] == 1
    for currency in ["USD", "CNY"]:
        data, count = workbook(session, payload.model_copy(update={"currency": currency}), [STORE])
        assert count == 103
        with ZipFile(BytesIO(data)) as archive:
            root = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        rows = root.findall(".//{*}row")
        assert len(rows) == 104
        assert rows[1][1].attrib["t"] == "inlineStr"
        assert "".join(rows[1][1].itertext()) == "009990102"
        assert "".join(rows[-1][1].itertext()) == "009990000"
        cells = {c.attrib["r"]: "".join(c.itertext()) for c in rows[1]}
        assert Decimal(cells["E2"]) == (3 if currency == "USD" else 21)
        if currency == "USD":
            assert Decimal(cells["D2"]) == 202
            assert Decimal(cells["F2"]) == 199
        else:
            assert Decimal(cells["D2"]) == 1414


def test_profit_personal_layout_and_export_route(session, engine):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.api import install_api_foundation
    from app.core.auth import Principal, get_optional_principal
    from app.db.session import get_db_session
    from app.modules.settlement_profit.store_month.router import router

    api = FastAPI()
    install_api_foundation(api)
    api.include_router(router)
    user = "991"
    api.dependency_overrides[get_optional_principal] = lambda: Principal(
        user, frozenset({"*"}), True
    )
    api.dependency_overrides[get_db_session] = lambda: session
    client = TestClient(api)
    path = "/api/finance/settlement-profit/table-views"
    keys = ["store", "item", "sku", "sample", "net"]
    assert client.put(path, json={"keys": keys, "name": "精简"}).status_code == 200
    assert client.put(path, json={"keys": keys}).json()["data"]["applied"] == keys
    user = "992"
    assert client.get(path).json()["data"] == {"applied": None, "templates": []}
    user = "991"
    assert client.get(path).json()["data"]["templates"][0]["keys"] == keys

    def fresh_session():
        with Session(engine) as db:
            yield db

    api.dependency_overrides[get_db_session] = fresh_session
    response = client.post(
        "/api/finance/settlement-profit/export",
        json={
            "store_id": STORE,
            "bill_month": "2039-01-01",
            "currency": "USD",
            "columns": keys,
        },
    )
    assert response.status_code == 422 and response.json()["error"]["code"] == "PROFIT_EXPORT_EMPTY"


def test_offsite_replay_scope_archive_refresh_and_reversal(session, monkeypatch):
    from types import SimpleNamespace as NS
    from uuid import uuid4

    from app.core.api import ApiError
    from app.modules.integration_sync import offsite_backfill as replay
    from app.modules.integration_sync.handlers.lingxing_wfs_settlement_v2_sync import (
        LingxingWfsSettlementV2SyncHandler,
    )
    from app.modules.integration_sync.schemas import BackfillRequest
    from app.modules.integration_sync.service import IntegrationSyncService
    from app.modules.integration_sync.wfs_catalog import WFS_SETTLEMENT_V2_SPEC as spec
    from app.modules.settlement_profit.store_month.service import summary

    # Same column types as migrated tables. Preserve outer rollback through collector commits.
    for table in [
        "gov_integration_sync_runs",
        "gov_integration_sync_run_events",
        "gov_integration_sync_run_work_items",
        "ods_api_raw_request_refs",
        "ods_api_raw_blobs",
    ]:
        session.execute(
            text(
                f"create temp table {table} (like public.{table} "
                "including defaults including identity including indexes)"
            )
        )
    first = NOW.replace(month=10, day=6, hour=0)
    last = first + timedelta(days=13)
    seed_period(session, P1, P1_DATE, first.date(), last.date())
    seed_bill(session, P1, P1_DATE, [("Sale", "Purchase", "Product Price", "30", "o")])
    seed_line(session, P1, "o", "101", "30", "0", cost="0", msku="A")
    session.flush()
    monkeypatch.setattr(replay, "utc_now", lambda: NOW)
    monkeypatch.setattr(
        replay,
        "discover_walmart_stores",
        lambda *a, **kw: [
            NS(store_id=STORE, store_name="TEST01-Shop"),
            NS(store_id="9", store_name="OTHER-Shop"),
        ],
    )
    monkeypatch.setattr(replay, "store_grants", lambda *a: {STORE})
    with pytest.raises(ApiError):
        replay.plan(session, ACCOUNT, "1", "OTHER", first, last, False)
    with pytest.raises(ApiError):
        replay.plan(session, ACCOUNT, "1", "TEST01", first + timedelta(days=1), last, False)
    service = IntegrationSyncService(session)
    interface = NS(
        id=uuid4(),
        provider="lingxing",
        interface_key=spec.interface_key,
        method="POST",
        handler_key=spec.handler_key,
        endpoint_path=spec.endpoint_path,
        outbound_enabled=True,
    )
    config = NS(
        id=uuid4(),
        interface_id=interface.id,
        source_account_ref=ACCOUNT,
        is_enabled=True,
        page_size=2,
        max_pages=500,
    )
    monkeypatch.setattr(service, "_require_config", lambda *a: config)
    monkeypatch.setattr(service.repository, "get_interface", lambda *a: interface)

    def create():
        req = BackfillRequest(
            window_start=first,
            window_end=last,
            reason="test replay",
            offsite_store="TEST01",
            revisit=True,
            idempotency_key="only-once",
        )
        return service.create_backfill_run(
            config.id, req, actor_ref="1", request_id="test", account_refs=frozenset({ACCOUNT})
        ).run_id

    run_id = create()
    assert create() == run_id
    run = session.get(replay.Run, run_id)
    calls = []
    amounts = ["-20.90"] * 3

    def fetch(**kw):
        assert (
            kw["store_id"] == STORE
            and kw["start_date"] == first.date()
            and kw["end_date"] == last.date()
        )
        assert not kw["order_numbers"]
        calls.append(kw["page_no"])
        rows = [
            dict(
                storeId=STORE,
                platformCode="10008",
                currency="USD",
                uniqueId=str(n),
                platformOrderNo="test" + str(n),
                msku="fee" + str(n),
                settlementTime=last.date().isoformat(),
                profitItems=dict(
                    customPromotionFee=value,
                    promotionPrincipalFee=value,
                    promotionCommissionFee="0",
                ),
            )
            for n, value in enumerate(amounts)
        ]
        return NS(
            is_success=True,
            attempt_no=1,
            api_path=spec.endpoint_path,
            page_no=kw["page_no"],
            response_code=200,
            pulled_at=NOW,
            response_json={
                "code": 0,
                "data": {
                    "totalCount": 3,
                    "dataList": rows[kw["offset"] : kw["offset"] + kw["length"]],
                },
            },
        )

    handler = LingxingWfsSettlementV2SyncHandler(
        session,
        client=NS(fetch_wfs_settlement_page=fetch),
        settings=NS(wfs_auto_detect_enabled=True),
    )
    monkeypatch.setattr(handler, "_preflight", lambda *a: (config, NS(id=uuid4())))
    assert handler.execute(run, interface).status == "completed"
    assert calls == [1, 2]
    assert session.scalar(select(StoreMonthRecalcQueue).filter_by(store_id=STORE, bill_month=MONTH))

    def profit():
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
        data = summary(
            session, bill_month=MONTH, store_ids=[STORE], platform_view=True, hide_zero=True
        )
        assert data.total == 4
        return Decimal(data.totals["settlement_profit_usd"])

    assert profit() == Decimal("-32.70")
    assert profit() == Decimal("-32.70")
    assert replay.queue_revisit(session, service.repository, run, NOW) is None
    later = NOW + timedelta(days=2)
    again = replay.queue_revisit(session, service.repository, run, later)
    assert again and replay.queue_revisit(session, service.repository, run, later) is None
    amounts[0] = "20.90"
    monkeypatch.setattr(replay, "utc_now", lambda: later)
    handler.execute(session.get(replay.Run, again), interface)
    assert profit() == Decimal("9.10")
    details = summary(session, bill_month=MONTH, store_ids=[STORE], platform_view=True)
    row = next(r for r in details.items if r.msku == "fee0")
    assert row.offsite_details[0]["order"] == "test0"
    assert row.offsite_details[0]["captured"]
    assert row.fee_parts["settlement_profit_usd"]["customPromotionFee"] == "20.9000"
    # A new replay with the same content must not schedule another recalculation.
    queue = session.scalar(
        select(StoreMonthRecalcQueue).filter_by(store_id=STORE, bill_month=MONTH)
    )
    generation = queue.generation
    unchanged_time = later + timedelta(days=2)
    third = replay.queue_revisit(session, service.repository, run, unchanged_time)
    assert third
    monkeypatch.setattr(replay, "utc_now", lambda: unchanged_time)
    handler.execute(session.get(replay.Run, third), interface)
    session.refresh(queue)
    assert queue.generation == generation
    # A conflicting uniqueId on page two cannot replace the verified result.
    failed_time = unchanged_time + timedelta(days=2)
    fourth = replay.queue_revisit(session, service.repository, run, failed_time)
    assert fourth

    def duplicate(**kw):
        result = fetch(**kw)
        if kw["page_no"] == 2:
            result.response_json["data"]["dataList"][0]["uniqueId"] = "0"
        return result

    from app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync import (
        WfsSettlementSyncError,
    )

    handler._client = NS(fetch_wfs_settlement_page=duplicate)
    with pytest.raises(WfsSettlementSyncError, match="DUPLICATE_ID"):
        handler.execute(session.get(replay.Run, fourth), interface)
    assert profit() == Decimal("9.10")
    # Loss of raw evidence cannot erase previously booked fees.
    session.execute(text("delete from ods_api_raw_blobs"))
    with pytest.raises(calc_module.PeriodRecalcError, match="OFFSITE_SOURCE_INCOMPLETE"):
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert (
        summary(session, bill_month=MONTH, store_ids=[STORE]).totals["settlement_profit_usd"]
        == "9.1000"
    )
    monkeypatch.setattr(replay, "month_is_closed", lambda *a, **kw: True)
    assert replay.queue_revisit(session, service.repository, run, later + timedelta(days=2)) is None
    with pytest.raises(ApiError):
        replay.recheck(session, run, "1")


def test_joint_offsite_sample(session, monkeypatch):
    from app.modules.settlement_profit.store_month import platform_sources
    from app.modules.settlement_profit.store_month import sample_fees as fees

    seed_paid_month(session)
    data = dict(store_id=STORE, bill_month=MONTH)
    filters = dict(store_ids=[STORE], bill_month=MONTH, platform_view=True, hide_zero=True)

    def view(**kw):
        return fees.service.summary(session, **filters, **kw)

    charges = []
    monkeypatch.setattr(platform_sources, "promotions", lambda *_: (charges, set()))
    recalc_store_month(session, **data)
    before = Decimal(view().totals["settlement_profit_usd"])
    assert Decimal(view().store_profit.profit_usd) == 20
    charges.extend(
        [
            (date(2026, 10, 10), "O1", "", None, Decimal("-5"), "a"),
            (date(2026, 10, 23), "fee-only", "no-sales", None, Decimal("-20.90"), "b"),
        ]
    )
    entry = fees.Save(**data, version=0, amount="71", currency_code="CNY")
    result = fees.change(session, entry, "finance", "combined-1")
    assert result.status == "allocated"
    for _ in range(2):
        recalc_store_month(session, **data)
        snapshot = view()
        assert Decimal(snapshot.store_profit.profit_usd) == Decimal("-15.90")
        assert Decimal(snapshot.store_profit.profit_cny) == Decimal("143.35") - 71 - 5 * Decimal(
            "7.1"
        ) - Decimal("20.90") * Decimal("7.2")
        assert Decimal(snapshot.totals["settlement_profit_usd"]) == before - Decimal("35.90")
        assert Decimal(snapshot.totals["sample_fee_usd"]) == -10
        assert Decimal(snapshot.totals["other_platform_fees_usd"]) == Decimal("-25.90")
        assert sum(
            Decimal(view(period=p.value).totals["settlement_profit_usd"]) for p in snapshot.periods
        ) == before - Decimal("35.90")
        no_sales = next(r for r in snapshot.items if r.msku == "no-sales")
        assert Decimal(no_sales.sample_fee_usd) == 0 and Decimal(
            no_sales.settlement_profit_usd
        ) == Decimal("-20.9")
        product = next(r for r in snapshot.items if r.item_id == "111")
        assert Decimal(product.sample_fee_usd) == -10
        assert Decimal(product.fee_parts["settlement_profit_usd"]["customPromotionFee"]) == -5
        assert Decimal(product.fee_parts["settlement_profit_usd"]["sample_fee_usd"]) == -10
    fees.change(
        session,
        fees.Revoke(**data, version=1, reason="remove"),
        "finance",
        "combined-2",
        result.history[0].id,
    )
    assert Decimal(view().store_profit.profit_usd) == Decimal("-5.90")
    charges[0] = (*charges[0][:4], Decimal("5"), "a")
    recalc_store_month(session, **data)
    assert Decimal(view().store_profit.profit_usd) == Decimal("4.10")
