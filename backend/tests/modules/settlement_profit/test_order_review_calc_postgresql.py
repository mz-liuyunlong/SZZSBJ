"""订单审核计算的数据库层：版本翻转、审核行状态、结账跳过。合成数据；没配隔离库就跳过。

成本计价流水表带两个外键（运行、原始页），这里不造那两层，把 flow_segments 换成内存实现；
流水表本身的读写由 #369 的测试覆盖。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.data_pages.models import ListingManagementCurrentMart
from app.modules.fx_rates.models import LingxingFxRate
from app.modules.settlement_profit.models import (
    RECALC_CONTROL_KEY,
    FinShippingDetailItem,
    FinShippingList,
    FinWmsOutboundOrder,
    OpsSettlementRecalcControl,
    OwnerTagRule,
    SettlementCostEntry,
    SettlementMonthClose,
    SettlementOrderLine,
    SettlementOrderReview,
    SettlementRecalcQueue,
    SettlementSetting,
)
from app.modules.settlement_profit.order_review import calc as calc_module
from app.modules.settlement_profit.order_review.calc import (
    DbLookups,
    OrderReviewCalculator,
    load_bill_rows,
    load_settings,
    load_store_listings,
    periods_for_recalc,
)
from app.modules.settlement_profit.order_review.full_recalc import (
    FULL_RECALC_REASON,
    backfill_review_hash,
    commit_blockers,
    enqueue_all_periods,
)
from app.modules.settlement_profit.order_review.rules import (
    LAST_RECEIVED_SOURCE,
    FlowSegment,
    ReviewSettings,
    compute_line,
    group_order_rows,
)
from app.modules.walmart_bills.models import WalmartBillLine, WalmartBillPeriod

NOW = datetime(2026, 11, 20, 2, 0, tzinfo=UTC)
ACCOUNT = "primary"
STORE = "990000000000000001"
ORDER = "900000000000000001"
GTIN = "00000000000001"
ITEM = "30000000001"
MSKU = "SYN-001"
# 账单 Partner Item Id 是店铺 SKU：故意小写，验证按 MSKU 忽略大小写匹配 Listing
BILL_SKU = "syn-001"
LOCAL_SKU = "SYN-L001"
CODE = "SP2026T0001"
PERIOD = "2026-11-03"
REPORT = date(2026, 11, 3)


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


FLOWS: dict[str, list[FlowSegment]] = {}
# 打桩前留一份真实实现，给「只取出库方向」的 SQL 断言用
ORIGINAL_FLOW_SEGMENTS = DbLookups.flow_segments


@pytest.fixture(autouse=True)
def fake_flows(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    FLOWS.clear()

    def flow_segments(self: DbLookups, order_nos: Any, gtin: str | None) -> list[FlowSegment]:
        del gtin
        out: list[FlowSegment] = []
        for number in dict.fromkeys(order_nos):
            out.extend(FLOWS.get(number, []))
        return out

    monkeypatch.setattr(calc_module.DbLookups, "flow_segments", flow_segments)
    yield


def seed_period(session: Session, *, report_key: str = PERIOD, report_date: date = REPORT) -> None:
    session.add(
        WalmartBillPeriod(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            report_key=report_key,
            report_date=report_date,
            line_count=1,
            excluded_line_count=0,
            amount_sum=Decimal(0),
            payable_amount=Decimal(0),
            status="normal",
            refreshed_at=NOW,
        )
    )


def seed_bill(
    session: Session,
    rows: list[tuple[str, str, str, str, int | None]],
    *,
    report_key: str = PERIOD,
    report_date: date = REPORT,
    fulfillment: str = "Walmart-fulfilled(WFS)",
    order: str = ORDER,
    item: str = BILL_SKU,
    purchase_order: str | None = None,
) -> None:
    for index, (ttype, desc, atype, amount, qty) in enumerate(rows):
        session.add(
            WalmartBillLine(
                source_account_ref=ACCOUNT,
                store_id=STORE,
                line_key=f"{report_key}-{order}-{index}",
                lx_line_id=f"{index}",
                report_key=report_key,
                report_date=report_date,
                posted_at=datetime(2026, 10, 20, 12, 0),
                posted_date=date(2026, 10, 20),
                transaction_type=ttype,
                transaction_description=desc,
                amount_type=atype,
                amount=Decimal(amount),
                currency_code="USD",
                ship_qty=qty,
                customer_order_no=order,
                customer_order_line_no="1",
                purchase_order_no=purchase_order or order,
                purchase_order_line_no="1",
                partner_gtin=GTIN,
                partner_item_id=item,
                fulfillment_type=fulfillment,
                delete_flag=0,
                row_hash=f"h{report_key}{index}",
                first_seen_at=NOW,
                last_seen_at=NOW,
            )
        )


SALE = [
    ("Sale", "Purchase", "Product Price", "20.00", 1),
    ("Sale", "Purchase", "Commission on Product", "-3.00", 1),
    ("Adjustment", "WFS Fulfillment fee", "Fee/Reimbursement", "-4.00", None),
]


def seed_shipment(session: Session, *, purchase: str = "3.00", total: str = "6.50") -> None:
    session.add(
        FinShippingList(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            shipping_list_code=CODE,
            shipping_list_status="2",
            logistics_provider_id="1234",
            logistics_provider_name="合成物流商",
            synced_at=NOW,
            row_hash="0" * 64,
            raw_row={},
        )
    )
    session.add(
        FinShippingDetailItem(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            shipping_list_code=CODE,
            msku=MSKU,
            purchase_price=Decimal(purchase),
            head_stock_price=Decimal("1.50"),
            per_firstlet_cost=Decimal("2.00"),
            per_tax=Decimal("0"),
            wfs_stock_price=Decimal(total),
            currency_code="CNY",
            logistics_way="合成-卡派",
            synced_at=NOW,
            row_hash="1" * 64,
            raw_row={},
        )
    )


def seed_listing(
    session: Session, *, owner: str | None = "owner-a", tags: list[Any] | None = None
) -> None:
    session.add(
        ListingManagementCurrentMart(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            item_id=ITEM,
            msku=MSKU,
            local_sku=LOCAL_SKU,
            owner_ref=owner,
            tags_json=tags or [],
            calculated_at=NOW,
        )
    )


def seed_fx(session: Session) -> None:
    session.add(
        LingxingFxRate(
            rate_month="2026-11", currency_code="USD", my_rate=Decimal("7.2"), source="seed"
        )
    )


def seed_settings(session: Session) -> None:
    # PR-B 起计算不再读承运商清单；设置行保留在库里，这里照旧写一条，证明写了也不影响结果
    session.add(
        SettlementSetting(
            setting_key="wfs_carrier_provider_ids",
            effective_month=date(2026, 1, 1),
            value={"provider_ids": ["6899"]},
            updated_by="tester",
        )
    )


def flow(qty: int = 1) -> FlowSegment:
    return FlowSegment(
        cost_source=f"shipment:{CODE}",
        msku=MSKU,
        gtin=GTIN,
        quantity=Decimal(qty),
        business_number="7600000001",
        purchase_total=Decimal("-3"),
        logistics_total=Decimal("-3.5"),
        other_total=Decimal("0"),
        currency_code="CNY",
        row_hash="a" * 64,
    )


def seed_all(session: Session) -> None:
    seed_period(session)
    seed_bill(session, SALE)
    seed_shipment(session)
    seed_listing(session)
    seed_fx(session)
    seed_settings(session)
    FLOWS[ORDER] = [flow()]
    session.flush()


def last_received_flow() -> FlowSegment:
    """无源单配置-最近签收：成本照取流水，但留在待审（PR-B 第 2 项）。"""
    return replace(flow(), cost_source=LAST_RECEIVED_SOURCE)


def current_lines(session: Session) -> list[SettlementOrderLine]:
    session.expire_all()
    return list(
        session.scalars(
            select(SettlementOrderLine)
            .where(SettlementOrderLine.is_current.is_(True))
            .order_by(SettlementOrderLine.line_key)
        ).all()
    )


def test_settings_read_only_the_cutoff_day(session: Session) -> None:
    """PR-B：设置只读账单月切分日；承运商清单那行还在库里，但不再读。"""
    cfg = load_settings(session, bill_month=date(2026, 10, 1))
    assert cfg.bill_month_cutoff_day == 5
    seed_settings(session)
    session.add(
        SettlementSetting(
            setting_key="bill_month_cutoff_day",
            effective_month=date(2026, 1, 1),
            value={"day": 7},
            updated_by="tester",
        )
    )
    session.flush()
    cfg = load_settings(session, bill_month=date(2026, 10, 1))
    assert cfg == ReviewSettings(bill_month_cutoff_day=7)


def test_recalc_writes_fact_and_review_and_skips_unchanged(session: Session) -> None:
    seed_all(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    result = calculator.recalc_period(STORE, PERIOD, run_ids=["run-1"])
    assert (result.status, result.lines_total, result.lines_new_version) == ("calculated", 1, 1)
    assert (result.auto_passed, result.pending, result.calc_version) == (1, 0, 1)

    lines = current_lines(session)
    assert len(lines) == 1
    line = lines[0]
    assert line.bill_month == date(2026, 10, 1)
    assert (line.sales_usd, line.commission_usd, line.wfs_fulfillment_fee_usd) == (
        Decimal("20"),
        Decimal("-3"),
        Decimal("-4"),
    )
    assert (line.purchase_cny, line.head_cny, line.cost_total_cny) == (
        Decimal("3"),
        Decimal("3.5"),
        Decimal("6.5"),
    )
    assert line.cost_total_usd == Decimal("0.9028")
    # 产品资料里没有这个本地 SKU（查询照常执行、返回空）→ 退到 Listing 业务填写的负责人
    assert line.owner_id == "owner-a"
    # 店铺 SKU → Listing：沃尔玛 ItemID、本地 SKU、Listing 上的 MSKU 写法
    assert (line.item_id, line.sku, line.msku) == (ITEM, LOCAL_SKU, MSKU)
    assert line.auto_passed is True
    assert line.source_run_ids == ["run-1"]
    review = session.scalars(select(SettlementOrderReview)).one()
    assert (review.review_status, review.version, review.row_kind) == ("auto", 1, "order")
    assert review.line_key == line.line_key

    # 同一输入重算：不写新版本
    again = calculator.recalc_period(STORE, PERIOD)
    assert (again.lines_new_version, again.lines_unchanged, again.calc_version) == (0, 1, 1)
    assert session.scalar(select(func.count()).select_from(SettlementOrderLine)) == 1


def test_changed_input_flips_old_version_and_keeps_manual_review(session: Session) -> None:
    seed_all(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)
    review = session.scalars(select(SettlementOrderReview)).one()
    review.review_status = "first_passed"
    review.first_reviewed_by = "tester"
    session.flush()

    # PR-B：成本取流水，改流水的采购成本（不再改发货单明细）
    FLOWS[ORDER] = [replace(flow(), purchase_total=Decimal("-3.10"))]
    result = calculator.recalc_period(STORE, PERIOD)
    assert (result.lines_new_version, result.calc_version) == (1, 2)
    rows = session.scalars(
        select(SettlementOrderLine).order_by(SettlementOrderLine.calc_version)
    ).all()
    assert [(r.calc_version, r.is_current) for r in rows] == [(1, False), (2, True)]
    assert rows[1].purchase_cny == Decimal("3.1")
    session.refresh(review)
    assert review.review_status == "first_passed"  # 已初审的行不自动改
    assert review.version == 2  # 计算值变了，版本 +1
    assert review.cost_total_cny == Decimal("6.6")
    assert "changed_after_review" in review.reasons  # 差异提示（§8.4）
    # 再算一次内容没变：提示保留，版本不动
    calculator.recalc_period(STORE, PERIOD)
    session.refresh(review)
    assert "changed_after_review" in review.reasons
    assert review.version == 2


def _first_passed_after_recalc(
    session: Session,
) -> tuple[OrderReviewCalculator, SettlementOrderReview]:
    seed_all(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)
    review = session.scalars(select(SettlementOrderReview)).one()
    assert review.review_hash is not None
    review.review_status = "first_passed"
    review.first_reviewed_by = "tester"
    session.flush()
    return calculator, review


def test_reason_only_change_bumps_version_without_review_flag(session: Session) -> None:
    """PR-B §1-4：来源从发货单变成最近签收、成本不变——原因变了（出新版本、版本 +1），
    审核要看的值没变，已审行不标「审核后数据有变」。"""
    calculator, review = _first_passed_after_recalc(session)
    before = review.review_hash
    FLOWS[ORDER] = [last_received_flow()]
    result = calculator.recalc_period(STORE, PERIOD)
    assert result.lines_new_version == 1
    session.refresh(review)
    assert review.version == 2
    assert review.reasons == ["last_received"]
    assert review.review_hash == before
    assert review.review_status == "first_passed"


def test_missing_review_hash_uses_line_before_recalc_as_baseline(session: Session) -> None:
    """刘云龙终审：指纹为空的已审行（补齐脚本没跑）——拿重算前的订单行现算基准，
    第一轮成本真变了就标「审核后数据有变」，不会漏提示。"""
    calculator, review = _first_passed_after_recalc(session)
    review.review_hash = None
    session.flush()
    FLOWS[ORDER] = [replace(flow(), purchase_total=Decimal("-3.10"))]
    calculator.recalc_period(STORE, PERIOD)
    session.refresh(review)
    assert review.review_hash is not None
    assert "changed_after_review" in review.reasons
    assert review.review_status == "first_passed"


def test_missing_review_hash_reason_only_change_is_not_flagged(session: Session) -> None:
    """同上，但只是原因变了、审核要看的值没变：跟补齐过指纹的行一样不标。"""
    calculator, review = _first_passed_after_recalc(session)
    review.review_hash = None
    session.flush()
    FLOWS[ORDER] = [last_received_flow()]
    calculator.recalc_period(STORE, PERIOD)
    session.refresh(review)
    assert review.review_hash is not None
    assert "changed_after_review" not in review.reasons


def test_missing_review_hash_without_baseline_line_is_flagged(session: Session) -> None:
    """已审、指纹为空、连重算前的当前版本订单行都没有：没法比，按有变标。"""
    calculator, review = _first_passed_after_recalc(session)
    review.review_hash = None
    session.flush()
    for line in current_lines(session):
        line.is_current = False
    session.flush()
    session.refresh(review)
    assert review.review_hash is None
    calculator.recalc_period(STORE, PERIOD)
    session.refresh(review)
    assert "changed_after_review" in review.reasons


def test_full_recalc_commit_requires_pause_and_no_running_period(session: Session) -> None:
    """刘云龙终审：真写全量重算前强制检查——没暂停、或还有租约内在算的期，都拒绝。"""
    control = session.get(OpsSettlementRecalcControl, RECALC_CONTROL_KEY)
    assert control is not None
    control.paused = False
    session.flush()
    assert commit_blockers(session) == ["RECALC_NOT_PAUSED"]
    control.paused = True
    session.flush()
    assert commit_blockers(session) == []

    seed_all(session)
    enqueue_all_periods(session, source_account_ref=ACCOUNT)
    queued = session.scalars(select(SettlementRecalcQueue)).one()
    queued.status = "running"
    queued.started_at = queued.heartbeat_at = datetime.now(UTC)
    session.flush()
    assert commit_blockers(session) == ["RECALC_RUNNING=1"]
    # 租约早过期的 running（worker 已退出）不算在算
    queued.started_at = queued.heartbeat_at = datetime(2026, 1, 1, tzinfo=UTC)
    session.flush()
    assert commit_blockers(session) == []


def test_full_recalc_backfills_review_hash_then_queues_all_periods(session: Session) -> None:
    """PR-B §6-2：补齐复审指纹只写为空的（幂等），按订单行表算出的和计算时写的一样；
    再全部期入队。"""
    seed_all(session)
    OrderReviewCalculator(session, source_account_ref=ACCOUNT).recalc_period(STORE, PERIOD)
    review = session.scalars(select(SettlementOrderReview)).one()
    written = review.review_hash
    review.review_hash = None
    session.flush()
    assert backfill_review_hash(session, source_account_ref=ACCOUNT) == 1
    session.refresh(review)
    assert review.review_hash == written
    assert backfill_review_hash(session, source_account_ref=ACCOUNT) == 0
    assert enqueue_all_periods(session, source_account_ref=ACCOUNT) == 1
    queued = session.scalars(select(SettlementRecalcQueue)).all()
    assert [(q.store_id, q.period_key, q.status, q.reason) for q in queued] == [
        (STORE, PERIOD, "queued", FULL_RECALC_REASON)
    ]


def test_every_recalc_stamps_review_rows_even_when_nothing_changed(session: Session) -> None:
    """审核AI P1-1：每轮重算都给本期审核行写 calculated_at（内容没变、没出新版本也写），
    「录过成本还没重算」拿录入时间和它比，不拿订单行版本时间。"""
    seed_all(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)
    review = session.scalars(select(SettlementOrderReview)).one()
    assert review.calculated_at is not None
    review.calculated_at = None
    session.flush()
    again = calculator.recalc_period(STORE, PERIOD)
    assert again.lines_new_version == 0
    session.refresh(review)
    assert review.calculated_at is not None


def test_line_gone_from_bill_is_retired(session: Session) -> None:
    seed_all(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)
    for row in session.scalars(select(WalmartBillLine)).all():
        row.missing_since = NOW
    session.flush()
    result = calculator.recalc_period(STORE, PERIOD)
    assert (result.lines_total, result.lines_retired) == (0, 1)
    assert current_lines(session) == []
    assert session.scalar(select(func.count()).select_from(SettlementOrderReview)) == 0


def test_pending_reason_and_owner_from_tag_rule(session: Session) -> None:
    seed_period(session)
    seed_bill(session, SALE)
    seed_shipment(session)
    seed_listing(session, owner=None, tags=[{"name": "合成标签"}])
    seed_fx(session)
    session.add(OwnerTagRule(tag_name="合成标签", owner_id="owner-tag", updated_by="tester"))
    FLOWS[ORDER] = [last_received_flow()]
    session.flush()
    # 最近签收 → 待审
    result = OrderReviewCalculator(session, source_account_ref=ACCOUNT).recalc_period(STORE, PERIOD)
    assert (result.auto_passed, result.pending) == (0, 1)
    line = current_lines(session)[0]
    assert line.reasons == ["last_received"]
    assert line.owner_id == "owner-tag"
    review = session.scalars(select(SettlementOrderReview)).one()
    assert review.review_status == "pending"


def test_owner_comes_from_product_info_by_local_sku(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 产品资料表带多层外键，这里不造；只换掉"按账号 + 本地 SKU 取负责人"这一步
    calls: list[tuple[str, str]] = []

    def product_owner(self: DbLookups, account: str, local_sku: str) -> str | None:
        calls.append((account, local_sku))
        return "owner-product"

    monkeypatch.setattr(DbLookups, "_product_owner", product_owner)
    seed_all(session)
    OrderReviewCalculator(session, source_account_ref=ACCOUNT).recalc_period(STORE, PERIOD)
    line = current_lines(session)[0]
    # 算的时候取一次、输入摘要再读一次（P0-03），都只按这个账号 + 本地 SKU 取
    assert set(calls) == {(ACCOUNT, LOCAL_SKU)}
    assert line.owner_id == "owner-product"  # 优先于 Listing 业务填写的 owner-a


def test_bill_sku_without_listing_keeps_sku_as_msku_and_leaves_owner_blank(
    session: Session,
) -> None:
    seed_period(session)
    seed_bill(session, SALE)
    seed_shipment(session)
    seed_fx(session)
    seed_settings(session)
    FLOWS[ORDER] = [flow()]
    session.flush()
    OrderReviewCalculator(session, source_account_ref=ACCOUNT).recalc_period(STORE, PERIOD)
    line = current_lines(session)[0]
    assert (line.item_id, line.sku, line.msku, line.owner_id) == (None, None, BILL_SKU, None)
    assert "owner_missing" not in line.reasons  # 没有负责人留空、不待审（Rocky 2026-12-12）


def test_store_listing_index_keeps_the_per_item_matching_rule(session: Session) -> None:
    # 同一 MSKU 多条 Listing（大小写 / 空格不同）：按 item_id 取第一条，和逐条查询时一样
    for item_id, msku in (("30000000009", "syn-001 "), ("30000000002", "SYN-001")):
        session.add(
            ListingManagementCurrentMart(
                source_account_ref=ACCOUNT,
                store_id=STORE,
                item_id=item_id,
                msku=msku,
                local_sku=LOCAL_SKU,
                calculated_at=NOW,
            )
        )
    session.flush()
    index = load_store_listings(session, source_account_ref=ACCOUNT, store_id=STORE)
    assert list(index.by_msku) == ["syn-001"]
    assert index.by_msku["syn-001"].item_id == "30000000002"
    assert index.owners == {}  # 产品资料里没有这个本地 SKU


def test_listing_and_owner_are_loaded_once_per_store_not_per_line(session: Session) -> None:
    second_period, second_date = "2026-11-17", date(2026, 11, 17)
    for n in range(30):
        session.add(
            ListingManagementCurrentMart(
                source_account_ref=ACCOUNT,
                store_id=STORE,
                item_id=f"3{n:010d}",
                msku=f"SYN-{n:03d}",
                local_sku=f"SYN-L{n:03d}",
                calculated_at=NOW,
            )
        )
    seed_period(session)
    seed_period(session, report_key=second_period, report_date=second_date)
    for i in range(300):
        first = i % 2 == 0
        seed_bill(
            session,
            SALE[:1],
            report_key=PERIOD if first else second_period,
            report_date=REPORT if first else second_date,
            order=f"9{i:017d}",
            item=f"syn-{i % 30:03d}",
        )
    seed_fx(session)
    seed_settings(session)
    session.flush()

    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    engine = session.get_bind().engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
        for period in (PERIOD, second_period):
            assert calculator.recalc_period(STORE, period).lines_total == 150
            # 和队列任务 / 页面重算一样每期提交：提交后缓存不能退回逐个查
            session.commit()
    finally:
        event.remove(engine, "before_cursor_execute", record)

    listing_reads = [s for s in statements if "FROM mart_listing_management_current" in s]
    owner_reads = [s for s in statements if "FROM dwd_lingxing_sku_product_info_current" in s]
    # 300 行订单、30 个 MSKU、两期：Listing 和产品负责人各只查 1 次（一个店一次）
    assert (len(listing_reads), len(owner_reads)) == (1, 1)
    lines = current_lines(session)
    assert len(lines) == 300
    assert {line.msku for line in lines} == {f"SYN-{n:03d}" for n in range(30)}
    assert {line.sku for line in lines} == {f"SYN-L{n:03d}" for n in range(30)}
    assert all(line.item_id is not None for line in lines)


def test_cost_entry_is_picked_up_on_recalc(session: Session) -> None:
    seed_all(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)
    assert current_lines(session)[0].reasons == []
    session.add(
        SettlementCostEntry(
            store_id=STORE,
            msku=MSKU,
            shipping_list_code=CODE,
            scope_ref=f"shipping:{CODE}",
            purchase_cny=Decimal("3"),
            head_cny=Decimal("3.5"),
            entry_kind="confirm",
            actor_id="tester",
            actor_role="finance",
            idempotency_key="idem-1",
        )
    )
    session.flush()
    result = calculator.recalc_period(STORE, PERIOD)
    line = current_lines(session)[0]
    assert line.reasons == ["manual_entry"]
    assert len(line.cost_entry_ids) == 1
    # 人工录入的段不自动通过：留在待审，等初审 / 终审（#373 复审 P1）
    assert line.auto_passed is False
    assert (result.auto_passed, result.pending, result.calc_version) == (0, 1, 2)


def test_closed_month_is_skipped(session: Session) -> None:
    seed_all(session)
    session.add(
        SettlementMonthClose(
            store_id=STORE,
            bill_month=date(2026, 10, 1),
            seq=1,
            action="close",
            actor_id="tester",
            actor_role="finance",
        )
    )
    session.flush()
    result = OrderReviewCalculator(session, source_account_ref=ACCOUNT).recalc_period(STORE, PERIOD)
    assert result.status == "skipped_closed"
    assert current_lines(session) == []
    assert (
        OrderReviewCalculator(session, source_account_ref=ACCOUNT)
        .recalc_period(STORE, "missing")
        .status
        == "no_period"
    )


LATER = "2026-11-17"
LATER_REPORT = date(2026, 11, 17)


def seed_refund_period(session: Session) -> str:
    """后一期退货退款，冲回 PERIOD 里的原行。"""
    seed_period(session, report_key=LATER, report_date=LATER_REPORT)
    seed_bill(
        session,
        [
            ("Refund", "Return Refund", "Product Price", "-20.00", 1),
            ("Refund", "Return Refund", "Commission on Product", "3.00", 1),
        ],
        report_key=LATER,
        report_date=LATER_REPORT,
    )
    session.flush()
    return LATER


def test_refund_in_later_period_does_not_reverse_the_original_line(session: Session) -> None:
    """Rocky 2026-12-12：退款行一律不冲回成本（按 0），原销售行在不在、成本多少都一样。"""
    seed_all(session)
    later = seed_refund_period(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)
    calculator.recalc_period(STORE, later)
    refund = next(line for line in current_lines(session) if line.period_key == later)
    assert refund.line_kind == "refund"
    assert refund.quantity == Decimal("-1")
    assert refund.cost_total_cny == Decimal("0")
    assert refund.auto_passed is True


def test_flow_lookup_only_takes_outbound_rows() -> None:
    """流水表全类型入库：退货入库行（quantity > 0）带同一个订单号，不能当成发货段。"""
    from sqlalchemy.dialects import postgresql

    captured: list[str] = []

    class Empty:
        def all(self) -> list[Any]:
            return []

    class Capture:
        def scalars(self, statement: Any) -> Empty:
            captured.append(str(statement.compile(dialect=postgresql.dialect())))
            return Empty()

    lookups = DbLookups.__new__(DbLookups)
    lookups.session = Capture()  # type: ignore[assignment]
    lookups.account = ACCOUNT
    lookups.store_id = STORE
    lookups._flows_by_order = None  # 没预载：走逐条查的 SQL（重算修复 P0-07 前的路径）
    assert ORIGINAL_FLOW_SEGMENTS(lookups, [ORDER], GTIN) == []
    assert captured and "ods_lingxing_wfs_cost_valuation_flow.quantity < " in captured[0]
    assert "is_current IS true" in captured[0]


def test_outbound_lookup_returns_every_outbound_of_the_order(session: Session) -> None:
    """一单拆多个包裹：全部出库单都取回，items 按 seller_sku（= MSKU）解析。

    #373 P1，不再 limit 1。
    """
    for number, freight, at in (("WO1", "3.00", 1), ("WO2", "1.00", 2)):
        session.add(
            FinWmsOutboundOrder(
                source_account_ref=ACCOUNT,
                store_id=STORE,
                outbound_order_no=number,
                platform_order_no=ORDER,
                order_status="已出库",
                logistics_fee=Decimal(freight),
                currency_code="USD",
                outbound_at=datetime(2026, 10, at, tzinfo=UTC),
                items=[{"seller_sku": MSKU, "count": 1, "apportion_freight": freight}],
                synced_at=NOW,
                row_hash=number.ljust(64, "0"),
                raw_row={},
            )
        )
    session.flush()
    lookups = DbLookups(
        session,
        source_account_ref=ACCOUNT,
        store_id=STORE,
        period_key=PERIOD,
        report_date=REPORT,
    )
    orders = lookups.outbound_orders(ORDER)
    assert [o.outbound_order_no for o in orders] == ["WO1", "WO2"]
    assert {o.order_status for o in orders} == {"已出库"}  # 状态带到计算层（#373 终审）
    assert [(i.msku, i.count, i.apportion_freight) for i in orders[1].items] == [
        (MSKU, Decimal("1"), Decimal("1.00"))
    ]
    assert lookups.outbound_orders("900000000000000099") == []


def test_periods_for_recalc_defaults_to_october_onwards(session: Session) -> None:
    seed_period(session, report_key="2026-09-22", report_date=date(2026, 9, 22))
    seed_period(session)
    session.flush()
    assert periods_for_recalc(session, source_account_ref=ACCOUNT) == [(STORE, PERIOD)]
    assert periods_for_recalc(session, source_account_ref=ACCOUNT, store_ids=["x"]) == []
    assert (
        len(
            periods_for_recalc(
                session, source_account_ref=ACCOUNT, report_date_from=date(2026, 9, 1)
            )
        )
        == 2
    )


# --------------------------------------------------------------- 重算修复 P0-03 / P0-07


def seed_outbound_and_entry(session: Session) -> None:
    session.add(
        FinWmsOutboundOrder(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            outbound_order_no="WO9",
            platform_order_no=ORDER,
            order_status="已出库",
            logistics_fee=Decimal("2.00"),
            currency_code="USD",
            outbound_at=datetime(2026, 10, 3, tzinfo=UTC),
            items=[{"seller_sku": MSKU, "count": 1, "apportion_freight": "2.00"}],
            synced_at=NOW,
            row_hash="9" * 64,
            raw_row={},
        )
    )
    session.add(
        SettlementCostEntry(
            store_id=STORE,
            msku=MSKU,
            scope_ref=f"shipping:{CODE}",
            shipping_list_code=CODE,
            purchase_cny=Decimal("3.10"),
            head_cny=Decimal("3.40"),
            entry_kind="override",
            reason="合成",
            prefilled={},
            status="pending_first",
            idempotency_key=f"syn-{CODE}",
            actor_id="tester",
            actor_role="finance",
        )
    )
    session.flush()


def period_lookups(
    session: Session, *, preload: bool, period_key: str = PERIOD, report_date: date = REPORT
) -> tuple[DbLookups, list[Any], Any]:
    rows = load_bill_rows(
        session, source_account_ref=ACCOUNT, store_id=STORE, period_key=period_key
    )
    groups = group_order_rows(rows)
    lookups = DbLookups(
        session,
        source_account_ref=ACCOUNT,
        store_id=STORE,
        period_key=period_key,
        report_date=report_date,
        listings=load_store_listings(session, source_account_ref=ACCOUNT, store_id=STORE),
    )
    if preload:
        lookups.preload(n for g in groups for n in g.lookup_numbers())
        lookups.preload_originals(groups)
    return lookups, groups, rows


def test_split_po_reacts_to_later_flow_and_repeated_recalc(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_all(session)
    extra = session.scalar(
        select(WalmartBillLine).where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.report_key == PERIOD,
            WalmartBillLine.lx_line_id == "1",
        )
    )
    assert extra
    extra.amount_type = "Product Price"
    extra.amount = Decimal("12")
    extra.purchase_order_no = "PO-B"
    session.flush()
    original = DbLookups.preload

    def preload(lookups: DbLookups, numbers: Any) -> None:
        requested = set(numbers)
        assert requested == {ORDER, "PO-B"}
        original(lookups, requested)

    monkeypatch.setattr(DbLookups, "preload", preload)
    calc = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    first = calc.recalc_period(STORE, PERIOD)
    assert current_lines(session)[0].cost_total_cny is None
    FLOWS["PO-B"] = [flow()]
    second = calc.recalc_period(STORE, PERIOD, skip_if_fingerprint=first.fingerprint)
    assert second.status == "calculated" and second.fingerprint != first.fingerprint
    assert current_lines(session)[0].cost_total_cny == Decimal("13")
    again = calc.recalc_period(STORE, PERIOD, skip_if_fingerprint=second.fingerprint)
    assert again.status == "unchanged"


def test_preloaded_lookups_give_the_same_lines_without_per_row_queries(session: Session) -> None:
    """P0-07：批量预载后算出的每行 content_hash 和逐条查完全一样；算的时候不再逐条回库查
    发货单 / 出库单 / 成本录入（旧的逐条查询路径保留做对照）。"""
    seed_all(session)
    seed_outbound_and_entry(session)
    settings = load_settings(session, bill_month=REPORT)
    old, groups, _ = period_lookups(session, preload=False)
    expected = [
        compute_line(g, store_id=STORE, lookups=old, settings=settings).content_hash for g in groups
    ]
    new, groups, _ = period_lookups(session, preload=True)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        actual = [
            compute_line(g, store_id=STORE, lookups=new, settings=settings).content_hash
            for g in groups
        ]
    finally:
        event.remove(bind, "before_cursor_execute", record)
    assert actual == expected and actual
    per_row = [
        s
        for s in statements
        if any(t in s for t in ("fin_shipping", "fin_wms_outbound", "settlement_cost_entries"))
    ]
    assert per_row == []


def test_input_fingerprint_follows_calc_inputs_only(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-03：输入摘要只随计算读的输入变——流水 row_hash 变了不变；发货单单价不再读（PR-B），
    变了也不变；流水成本、CALC_VERSION 变了就变。"""
    seed_all(session)
    settings = load_settings(session, bill_month=REPORT)

    def fingerprint() -> str:
        lookups, groups, rows = period_lookups(session, preload=True)
        return lookups.fingerprint(
            rows=rows, groups=groups, settings=settings, bill_month=date(2026, 11, 1)
        )

    first = fingerprint()
    assert fingerprint() == first
    FLOWS[ORDER] = [replace(flow(), row_hash="b" * 64)]
    assert fingerprint() == first
    detail = session.scalars(select(FinShippingDetailItem)).one()
    detail.purchase_price = Decimal("3.01")
    session.flush()
    assert fingerprint() == first
    FLOWS[ORDER] = [replace(flow(), row_hash="b" * 64, purchase_total=Decimal("-3.01"))]
    second = fingerprint()
    assert second != first
    monkeypatch.setattr(calc_module, "CALC_VERSION", "test-bump")
    assert fingerprint() != second


def test_preloaded_refund_original_matches_per_row_lookup(session: Session) -> None:
    """P0-07 补：退款行的原行也一次取齐，算出的每行和逐条查一样；算的时候不再查订单结果行。"""
    seed_all(session)
    later = seed_refund_period(session)
    OrderReviewCalculator(session, source_account_ref=ACCOUNT).recalc_period(STORE, PERIOD)
    settings = load_settings(session, bill_month=LATER_REPORT)
    old, groups, _ = period_lookups(
        session, preload=False, period_key=later, report_date=LATER_REPORT
    )
    expected = [
        compute_line(g, store_id=STORE, lookups=old, settings=settings).content_hash for g in groups
    ]
    new, groups, _ = period_lookups(
        session, preload=True, period_key=later, report_date=LATER_REPORT
    )
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        actual = [
            compute_line(g, store_id=STORE, lookups=new, settings=settings).content_hash
            for g in groups
        ]
    finally:
        event.remove(bind, "before_cursor_execute", record)
    assert actual == expected and actual
    assert any(v is not None for v in new._originals.values())
    assert [s for s in statements if "settlement_order_lines" in s] == []


@pytest.mark.parametrize(
    "change", ["settings", "fx", "cost_entry", "listing_owner", "refund_original"]
)
def test_input_fingerprint_changes_with_each_calc_input(session: Session, change: str) -> None:
    """评审 P3-4：设置、汇率、本店成本录入、Listing 负责人、退款原行，各改一项摘要都必须变
    （防以后有人从摘要里漏掉某项输入）。"""
    seed_all(session)
    later = seed_refund_period(session)
    settings = load_settings(session, bill_month=REPORT)

    def fingerprints(current: Any = settings) -> tuple[str, str]:
        out = []
        for key, report_date in ((PERIOD, REPORT), (later, LATER_REPORT)):
            lookups, groups, rows = period_lookups(
                session, preload=True, period_key=key, report_date=report_date
            )
            out.append(
                lookups.fingerprint(
                    rows=rows, groups=groups, settings=current, bill_month=date(2026, 11, 1)
                )
            )
        return out[0], out[1]

    before = fingerprints()
    assert fingerprints() == before
    current = settings
    if change == "settings":
        current = replace(settings, bill_month_cutoff_day=7)
    elif change == "fx":
        session.scalars(select(LingxingFxRate)).one().my_rate = Decimal("7.3")
    elif change == "cost_entry":
        session.add(
            SettlementCostEntry(
                store_id=STORE,
                msku=MSKU,
                scope_ref=f"shipping:{CODE}",
                shipping_list_code=CODE,
                purchase_cny=Decimal("3.10"),
                head_cny=Decimal("3.40"),
                entry_kind="override",
                reason="合成",
                prefilled={},
                status="pending_first",
                idempotency_key=f"syn-fp-{CODE}",
                actor_id="tester",
                actor_role="finance",
            )
        )
    elif change == "listing_owner":
        session.scalars(select(ListingManagementCurrentMart)).one().owner_ref = "owner-b"
    else:
        OrderReviewCalculator(session, source_account_ref=ACCOUNT).recalc_period(STORE, PERIOD)
    session.flush()
    after = fingerprints(current)
    # 退款原行只影响退款那一期；其余几项两期都读
    changed = [a != b for a, b in zip(before, after, strict=True)]
    assert changed == ([False, True] if change == "refund_original" else [True, True])


def test_unchanged_input_skips_the_period_and_writes_nothing(session: Session) -> None:
    """P0-03：上次的输入摘要相同 → 返回 unchanged，不出新版本；不给摘要（页面手动重算）照常算。"""
    seed_all(session)
    calculator = OrderReviewCalculator(session, source_account_ref=ACCOUNT)
    first = calculator.recalc_period(STORE, PERIOD)
    assert first.status == "calculated" and first.fingerprint
    version = first.calc_version
    again = calculator.recalc_period(STORE, PERIOD, skip_if_fingerprint=first.fingerprint)
    assert (again.status, again.fingerprint, again.lines_new_version) == (
        "unchanged",
        first.fingerprint,
        0,
    )
    forced = calculator.recalc_period(STORE, PERIOD)
    assert forced.status == "calculated" and forced.calc_version == version
