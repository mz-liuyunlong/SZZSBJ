"""SP-3a 层二入库（真库）：两列写入、月表、摘要不变不写、层一重写后补满、店铺锁被占跳过、没配设置。

合成数据（测试用固定额、假的日记账入口）；没配隔离库就跳过。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.settlement_profit.models import (
    STORE_MONTH_ALL_STORES,
    SettlementCompanyCostMonth,
    SettlementProfitItemMonth,
    SettlementSetting,
    StoreMonthRecalcQueue,
)
from app.modules.settlement_profit.store_month.calc import lock_key
from app.modules.settlement_profit.store_month.company_cost_calc import recalc_company_month
from app.modules.settlement_profit.store_month.compute import GAP_LAYER2

MONTH = date(2026, 10, 1)
NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
TODAY = date(2026, 12, 20)
S1, S2 = "990000000000000081", "990000000000000082"


def _url() -> str:
    try:
        return get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine(_url(), poolclass=NullPool, hide_parameters=True)
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
        transaction.rollback()
    engine.dispose()


def _row(store: str, item: str, owner: str | None, sales: str, profit_cny: str | None = "500"):
    return SettlementProfitItemMonth(
        store_id=store,
        item_id=item,
        bill_month=MONTH,
        owner_id=owner,
        sales_usd=D(sales),
        settlement_profit_cny=D(profit_cny) if profit_cny is not None else None,
        fx_status="final" if profit_cny is not None else "missing",
        fx_rate=D("7.1") if profit_cny is not None else None,
        data_gaps=[GAP_LAYER2, "ad_sp"],
        calc_version=1,
        content_hash="h-" + item,
    )


def seed(session: Session, *, settings: bool = True) -> None:
    session.add_all(
        [
            _row(S1, "a1", "a", "300"),
            _row(S1, "x1", None, "100"),
            _row(S2, "a2", "a", "100"),
            _row(S2, "b1", "b", "200"),
            _row(S2, "c1", "c", "100", profit_cny=None),
        ]
    )
    if settings:
        session.add_all(
            [
                SettlementSetting(
                    setting_key="company_cost_allocation",
                    effective_month=date(2026, 9, 1),
                    value={"fixed_cny": "100", "excluded_owner_ids": []},
                    updated_by="t",
                ),
                SettlementSetting(
                    setting_key="company_cost_entities",
                    effective_month=date(2026, 9, 1),
                    value={"entities": ["e1"]},
                    updated_by="t",
                ),
            ]
        )
    session.flush()


def loader_of(lines):
    def load(_session, start, end):
        assert start == date(2026, 10, 1) and end == date(2026, 11, 30)
        return lines

    return load


# 10 月 6～31 日（26 天）归 10 月：310 × 26/31 = 260；
# 11 月 1～5 日归 10 月：300 × 5/30 = 50
LINES = [
    SimpleNamespace(
        business_date=date(2026, 10, 9),
        entity="e1",
        category_code="G01",
        stage="ok2",
        expense_cny=D("310"),
    ),
    SimpleNamespace(
        business_date=date(2026, 11, 20),
        entity="e1",
        category_code="F02",
        stage="ok2",
        expense_cny=D("300"),
    ),
    SimpleNamespace(
        business_date=date(2026, 11, 21),
        entity="e1",
        category_code="G02",
        stage="ok1",
        expense_cny=D("999"),
    ),
]


def rows(session: Session) -> dict[str, SettlementProfitItemMonth]:
    session.expire_all()
    found = session.scalars(
        select(SettlementProfitItemMonth).where(SettlementProfitItemMonth.bill_month == MONTH)
    ).all()
    return {r.item_id: r for r in found}


def month_row(session: Session) -> SettlementCompanyCostMonth:
    return session.scalars(
        select(SettlementCompanyCostMonth).where(SettlementCompanyCostMonth.bill_month == MONTH)
    ).one()


def test_layer_two_allocates_writes_two_columns_and_the_month_row(session):
    seed(session)
    result = recalc_company_month(
        session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES)
    )
    assert result.status == "calculated" and result.total_cny == D("310")
    # C = 310，F = 100，N = 3，R = 10，按 a 400 : b 200 : c 100 分 = 5.71 / 2.86 / 1.43
    got = rows(session)
    costs = {k: r.company_cost_cny for k, r in got.items()}
    # a 105.71 再按 a1 300 : a2 100 分 = 79.28 / 26.43；b 102.86；c 101.43
    assert costs == {
        "a1": D("79.28"),
        "a2": D("26.43"),
        "b1": D("102.86"),
        "c1": D("101.43"),
        "x1": D("0"),
    }
    assert sum(costs.values()) == D("310")
    assert got["x1"].company_cost_cny == 0  # 没有负责人的商品不分
    assert got["a1"].net_profit_cny == D("500") - got["a1"].company_cost_cny
    assert got["c1"].net_profit_cny is None  # 汇率缺失，纯利空、公司级费用照分
    assert all(GAP_LAYER2 not in r.data_gaps and "ad_sp" in r.data_gaps for r in got.values())
    assert all(r.content_hash == "h-" + k and r.calc_version == 1 for k, r in got.items())
    month = month_row(session)
    assert month.total_cny == D("310") and month.owner_count == 3 and month.fixed_cny == D("100")
    assert month.provisional_reasons == ["journal_not_final"] and month.journal_not_final == 1
    assert month.status == "provisional"
    assert {g["owner_id"] for g in month.groups} == {"a", "b", "c", None}


def test_a_second_run_with_the_same_inputs_writes_nothing(session):
    seed(session)
    recalc_company_month(session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES))
    again = recalc_company_month(
        session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES)
    )
    assert again.status == "unchanged" and not again.month_written and again.rows_written == 0


def test_rows_rewritten_by_layer_one_are_filled_again_even_if_the_month_is_unchanged(session):
    seed(session)
    recalc_company_month(session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES))
    target = rows(session)["b1"]
    target.company_cost_cny, target.net_profit_cny = None, None
    target.data_gaps = [GAP_LAYER2]
    session.flush()
    again = recalc_company_month(
        session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES)
    )
    assert not again.month_written and again.rows_written == 1
    filled = rows(session)["b1"]
    assert filled.company_cost_cny is not None and GAP_LAYER2 not in filled.data_gaps


def test_a_store_whose_lock_is_held_is_skipped_and_the_month_is_queued_again(session):
    seed(session)
    engine = create_engine(_url(), poolclass=NullPool, hide_parameters=True)
    try:
        with engine.connect() as other:
            other.execute(text("SELECT pg_advisory_lock(:k)"), {"k": lock_key(S2, MONTH)})
            result = recalc_company_month(
                session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES)
            )
            other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key(S2, MONTH)})
    finally:
        engine.dispose()
    assert result.stores_skipped == [S2]
    got = rows(session)
    assert got["a1"].company_cost_cny is not None
    assert got["b1"].company_cost_cny is None and GAP_LAYER2 in got["b1"].data_gaps
    queued = session.scalars(
        select(StoreMonthRecalcQueue).where(
            StoreMonthRecalcQueue.store_id == STORE_MONTH_ALL_STORES,
            StoreMonthRecalcQueue.bill_month == MONTH,
        )
    ).one()
    assert queued.status == "queued" and queued.reason == "layer2_store_busy"


def test_without_settings_nothing_is_allocated_and_it_is_recorded(session):
    seed(session, settings=False)
    result = recalc_company_month(
        session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES)
    )
    assert result.gaps == ["company_cost_settings_missing"]
    got = rows(session)
    assert all(r.company_cost_cny is None and r.net_profit_cny is None for r in got.values())
    assert all("company_cost_settings_missing" in r.data_gaps for r in got.values())
    assert all(GAP_LAYER2 not in r.data_gaps for r in got.values())
    assert month_row(session).gaps == ["company_cost_settings_missing"]


def test_frozen_rows_are_not_touched(session):
    seed(session)
    frozen = rows(session)["a2"]
    frozen.frozen_at = NOW
    session.flush()
    recalc_company_month(session, bill_month=MONTH, now=NOW, today=TODAY, loader=loader_of(LINES))
    assert rows(session)["a2"].company_cost_cny is None


# ---------------------------------------------------------------- 队列消费者 drain_once（SP-3a）


def _factory(session: Session):
    connection = session.connection()

    def make() -> Session:
        return Session(bind=connection, join_transaction_mode="create_savepoint")

    return make


def _queue(session: Session, store: str) -> StoreMonthRecalcQueue:
    session.expire_all()
    return session.scalars(
        select(StoreMonthRecalcQueue).where(
            StoreMonthRecalcQueue.store_id == store, StoreMonthRecalcQueue.bill_month == MONTH
        )
    ).one()


def _pause(session: Session, paused: bool) -> None:
    from app.modules.settlement_profit.models import (
        STORE_MONTH_CONTROL_KEY,
        OpsSettlementRecalcControl,
    )

    row = session.get(OpsSettlementRecalcControl, STORE_MONTH_CONTROL_KEY)
    if row is None:
        row = session.scalars(
            select(OpsSettlementRecalcControl).where(
                OpsSettlementRecalcControl.control_key == STORE_MONTH_CONTROL_KEY
            )
        ).one()
    row.paused = paused
    session.flush()


def test_one_round_runs_store_rows_first_then_the_all_stores_row_once(session):
    from app.modules.settlement_profit.store_month import recalc_queue as q

    seed(session)
    _pause(session, False)
    q.enqueue(session, pairs=[(S1, MONTH)], reason="t", now=NOW, due_now=True)
    q.enqueue_all_stores(session, bill_month=MONTH, reason="t", now=NOW - q.DEBOUNCE)
    session.flush()
    result = q.drain_once(_factory(session), now=NOW, today=TODAY, company_loader=loader_of(LINES))
    assert result.store_months == 1 and result.company_months == 1
    assert result.busy == 0 and result.failed == 0
    assert _queue(session, S1).status == "done"
    # 层一（S1 这个月没有账期 → 清掉 S1 的行）放了新的「全店」行；本轮已算过一次层二，
    # 新放的行留到下一轮（generation 变了 → 回到 queued）
    assert _queue(session, STORE_MONTH_ALL_STORES).status in {"done", "queued"}
    assert month_row(session).total_cny == D("310")


def test_nothing_is_claimed_while_paused(session):
    from app.modules.settlement_profit.store_month import recalc_queue as q

    seed(session)
    _pause(session, True)
    q.enqueue_all_stores(session, bill_month=MONTH, reason="t", now=NOW - q.DEBOUNCE)
    session.flush()
    result = q.drain_once(_factory(session), now=NOW, today=TODAY, company_loader=loader_of(LINES))
    assert (result.store_months, result.company_months) == (0, 0)
    assert _queue(session, STORE_MONTH_ALL_STORES).status == "queued"


def test_a_busy_month_goes_back_to_the_queue(session):
    from app.modules.settlement_profit.store_month import recalc_queue as q
    from app.modules.settlement_profit.store_month.company_cost_calc import month_lock_key

    seed(session)
    _pause(session, False)
    q.enqueue_all_stores(session, bill_month=MONTH, reason="t", now=NOW - q.DEBOUNCE)
    session.flush()
    engine = create_engine(_url(), poolclass=NullPool, hide_parameters=True)
    try:
        with engine.connect() as other:
            other.execute(text("SELECT pg_advisory_lock(:k)"), {"k": month_lock_key(MONTH)})
            result = q.drain_once(
                _factory(session), now=NOW, today=TODAY, company_loader=loader_of(LINES)
            )
            other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": month_lock_key(MONTH)})
    finally:
        engine.dispose()
    assert result.busy == 1 and result.company_months == 0
    row = _queue(session, STORE_MONTH_ALL_STORES)
    assert row.status == "queued" and row.last_outcome == "busy"
    assert row.not_before == NOW + q.DEBOUNCE


# ---------------------------------------------------------------- 页面手动重算公司级费用（SP-3a）


def test_manual_recalc_logs_and_replays_the_same_key(session, monkeypatch):
    from app.modules.settlement_profit.store_month import company_cost_calc
    from app.modules.settlement_profit.store_month import company_cost_service as svc
    from app.modules.settlement_profit.store_month.schemas import CompanyCostRecalcRequest
    from app.modules.settlement_profit.store_month.service import StoreMonthError

    seed(session)
    monkeypatch.setattr(company_cost_calc, "_default_loader", loader_of(LINES))
    payload = CompanyCostRecalcRequest(bill_month=MONTH)
    first = svc.recalc(session, payload, actor="u1", request_id="r", idempotency_key="cc-1")
    assert first.status == "calculated" and first.rows_written == 5 and not first.replayed
    assert first.month.calculated and first.month.total_cny is not None
    again = svc.recalc(session, payload, actor="u1", request_id="r", idempotency_key="cc-1")
    assert again.replayed and again.rows_written == 5
    with pytest.raises(StoreMonthError) as other:
        svc.recalc(session, payload, actor="u2", request_id="r", idempotency_key="cc-1")
    assert other.value.status_code == 409
