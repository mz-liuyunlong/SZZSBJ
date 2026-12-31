"""订单审核服务层：期列表、订单行查询、录成本 / 撤销、初审 / 终审 / 退回。合成数据。"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
import test_order_review_calc_postgresql as base
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session
from test_order_review_export import read_xlsx

from app.modules.data_pages.models import LingxingStoreDimension, ListingManagementCurrentMart
from app.modules.settlement_profit import tasks as tasks_module
from app.modules.settlement_profit.models import (
    OpsSettlementRecalcControlLog,
    SettlementCostEntry,
    SettlementMonthClose,
    SettlementOrderLine,
    SettlementOrderReview,
    SettlementRecalcQueue,
    SettlementReviewAction,
    SettlementSetting,
)
from app.modules.settlement_profit.order_review import recalc_control, recalc_queue, service
from app.modules.settlement_profit.order_review.calc import OrderReviewCalculator
from app.modules.settlement_profit.order_review.recalc_lock import lock_key
from app.modules.settlement_profit.order_review.schemas import (
    CostEntryBatchItem,
    CostEntryBatchRequest,
    CostEntryBatchResult,
    CostEntryCreate,
    CostEntryRevoke,
    CostEntryScope,
    LineCostResult,
    LineCostUpdate,
    RecalcRequest,
    ReviewRequest,
)

session = base.session  # fixture re-export
fake_flows = base.fake_flows
STORE, PERIOD, MSKU, CODE = base.STORE, base.PERIOD, base.MSKU, base.CODE


@pytest.fixture(autouse=True)
def queued_recalc_runs_inline(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """录成本后只入队、提交后踢任务；用例里把「踢任务」换成当场扫一遍队列（不看暂停、不比输入
    指纹），这样录入之后的断言照旧能看到重算结果。入队本身、暂停、指纹由专门的用例和 #414 的
    队列真库用例覆盖；专门测入队的用例自己再换掉这里。"""

    def drain_now(*, reason: str = "", countdown: int | None = None) -> bool:
        calculator = OrderReviewCalculator(session, source_account_ref="primary")
        recalc_queue.drain(
            session, source_account_ref="primary", recalc=calculator.recalc_period, max_items=50
        )
        return True

    monkeypatch.setattr(tasks_module, "kick_order_review_recalc", drain_now)


def prepare_pending(session: Session) -> SettlementOrderReview:
    """审核流程用例的起点：一行待审。成本照常（发货单来源、shipping:CODE），不触发 PR-B 的成本为 0
    审核拦截。以前靠「Listing 没填负责人 → owner_missing 待审」造待审行；2026-12-12 起没有负责人
    不再待审（Rocky），这里算完后直接把审核行置成待审（没有待审原因）。之后再重算这一期、又没有
    待审原因的，会按计算结果回到自动通过——用例里录了成本的会因 manual_entry 留在待审。"""
    base.seed_all(session)
    session.scalars(select(ListingManagementCurrentMart)).one().owner_ref = None
    OrderReviewCalculator(session, source_account_ref=base.ACCOUNT).recalc_period(STORE, PERIOD)
    review = session.scalars(select(SettlementOrderReview)).one()
    review.review_status = "pending"
    session.flush()
    return review


def entry_payload(**overrides: object) -> CostEntryCreate:
    values: dict[str, object] = {
        "store_id": STORE,
        "scope": CostEntryScope(msku=MSKU, shipping_list_code=CODE),
        "entry_kind": "confirm",
        "purchase_cny": Decimal("3"),
        "head_cny": Decimal("3.5"),
    }
    values.update(overrides)
    return CostEntryCreate.model_validate(values)


def test_periods_and_lines_listing(session: Session) -> None:
    prepare_pending(session)
    periods = service.list_periods(session)
    assert len(periods) == 1
    assert (periods[0].pending_count, periods[0].auto_count, periods[0].calc_version) == (1, 0, 1)
    assert periods[0].bill_month == date(2026, 10, 1)

    rows, total = service.list_lines(
        session, filters=service.LineFilters(period_keys=[PERIOD]), page=1, page_size=50
    )
    assert total == 1
    line = rows[0]
    assert line.review_status == "pending"
    assert line.reasons == []
    assert line.sales.amount == "20.0000"
    assert line.cost_total is not None and line.cost_total.amount == "6.5000"
    assert line.profit_usd is not None
    assert line.cost_sources[0].scope_ref == f"shipping:{CODE}"

    _, filtered = service.list_lines(
        session, filters=service.LineFilters(reasons=["cost_missing"]), page=1, page_size=10
    )
    assert filtered == 0
    _, by_type = service.list_lines(
        session,
        filters=service.LineFilters(transaction_types=["Sale|Purchase|Product Price"]),
        page=1,
        page_size=10,
    )
    assert by_type == 1
    _, by_keyword = service.list_lines(
        session, filters=service.LineFilters(keyword=base.ORDER[-6:]), page=1, page_size=10
    )
    assert by_keyword == 1
    with pytest.raises(service.OrderReviewError, match="排序"):
        service.list_lines(
            session, filters=service.LineFilters(), page=1, page_size=10, sort_by="x"
        )

    lookup = service.lookup(session, kind="msku", q="SYN", limit=10)
    assert lookup.items == [MSKU]
    types = service.transaction_types(session)
    assert {t.code for t in types} >= {"Sale|Purchase|Product Price"}
    assert all(t.translated for t in types)


def test_type_options_preserve_long_arrays_duplicates_and_current_scope(session: Session) -> None:
    prepare_pending(session)
    row = session.scalars(select(SettlementOrderLine)).one()
    known = "Sale|Purchase|Product Price"
    # 不可压缩的超宽数组不能因为新增索引导致写入失败。
    unknown = [hashlib.sha256(str(i).encode()).hexdigest() for i in range(100)]
    for values in ([], [known, known], unknown + [known, known]):
        row.transaction_types = values
        session.flush()
        options = service.transaction_types(session)
        assert [item.code for item in options] == sorted(set(values))
        assert {item.code for item in options if item.translated} == set(values) & {known}
    row.source_account_ref = "other"
    session.flush()
    assert not service.transaction_types(session)
    row.source_account_ref = base.ACCOUNT
    row.is_current = False
    session.flush()
    assert not service.transaction_types(session)


def test_type_groups_seek_across_duplicates_and_overflow(session: Session) -> None:
    prepare_pending(session)
    line = SettlementOrderLine
    row = session.scalars(select(line)).one()
    row.transaction_types = []
    values = {
        c.name: getattr(row, c.name)
        for c in line.__table__.columns
        if c.name not in {"id", "line_key", "transaction_types"}
    }
    long_code = "x" * 800
    groups = [["b"], ["b"], ["a", "b"], ["b", "c"], ["b", long_code]]
    for i, group in enumerate(groups):
        session.add(line(**values, line_key=f"test-{i}", transaction_types=group))
    session.flush()
    assert [t.code for t in service.transaction_types(session)] == ["a", "b", "c", long_code]
    row.is_current = False
    for other in session.scalars(select(line).where(line.line_key != row.line_key)):
        other.is_current = long_code in other.transaction_types
    session.flush()
    assert [t.code for t in service.transaction_types(session)] == ["b", long_code]


def test_period_store_name_comes_from_store_dimension_only(session: Session) -> None:
    """期列表的店铺名只从店铺维表取；维表没有这家店时为空，页面显示店铺 ID（Rocky 2026-12-01）。"""
    prepare_pending(session)
    assert service.list_periods(session)[0].store_name is None
    session.add(
        LingxingStoreDimension(
            source_account_ref=base.ACCOUNT,
            platform_code_raw="walmart",
            store_id=STORE,
            store_name="SYN01 合成店铺",
            synced_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
    )
    session.flush()
    assert service.list_periods(session)[0].store_name == "SYN01 合成店铺"


def test_line_filters_fulfillment_source_and_search(session: Session) -> None:
    prepare_pending(session)  # 一行：WFS、发货单来源（shipping:CODE）

    def count(**kwargs: object) -> int:
        filters = service.LineFilters(**kwargs)  # type: ignore[arg-type]
        return service.list_lines(session, filters=filters, page=1, page_size=10)[1]

    assert count(fulfillment_types=["wfs"]) == 1
    assert count(fulfillment_types=["seller"]) == 0
    assert count(source_kinds=["shipment"]) == 1
    assert count(source_kinds=["fixed_value", "missing"]) == 0
    assert count(has_source="yes") == 1
    assert count(has_source="no") == 0
    # 一个值模糊、多个值（批量粘贴）精确
    assert count(search_field="order_no", search_values=[base.ORDER[-6:]]) == 1
    assert count(search_field="order_no", search_values=[base.ORDER], search_exact=True) == 1
    assert (
        count(search_field="order_no", search_values=[base.ORDER[-6:], "x"], search_exact=True) == 0
    )
    assert count(search_field="msku", search_values=[MSKU, "SYN-404"], search_exact=True) == 1
    assert count(search_field="document_no", search_values=[CODE], search_exact=True) == 1
    assert count(search_field="document_no", search_values=[CODE[-4:]]) == 1
    assert count(search_field="document_no", search_values=["NOPE"], search_exact=True) == 0
    # 单据号只比录入范围里的单号，不碰 MSKU 等其他字段（终审 P2）
    assert count(search_field="document_no", search_values=[MSKU]) == 0
    assert count(search_field="document_no", search_values=[MSKU], search_exact=True) == 0
    # 期按 (店铺, 期编号) 成对筛：别的店同一个期编号不算（终审 P2）
    assert count(periods=[(STORE, PERIOD)]) == 1
    assert count(periods=[("990000000000000099", PERIOD)]) == 0
    # 新加的排序字段可用（store_name 按店铺维表的名字排，维表没有时按店铺 ID）
    for sort_by in ("store_id", "store_name", "fulfillment_type", "sku"):
        rows, _ = service.list_lines(
            session, filters=service.LineFilters(), page=1, page_size=10, sort_by=sort_by
        )
        assert len(rows) == 1
    # 模糊搜索里的 % _ 按字面匹配，不当通配符
    assert count(search_field="order_no", search_values=["%"]) == 0
    assert count(search_field="msku", search_values=["SYN_001"]) == 0

    for bad in (
        {"fulfillment_types": ["fba"]},
        {"source_kinds": ["x"]},
        {"source_kinds": ["outbound"]},
        {"search_field": "gtin", "search_values": ["1"]},
        {"search_field": "order_no", "search_values": [str(i) for i in range(1001)]},
        {"search_field": "order_no", "search_values": ["9" * 129]},
    ):
        with pytest.raises(service.OrderReviewError):
            count(**bad)


def test_seller_statement_is_a_document_and_refreshes_cost_only(session: Session) -> None:
    base.seed_period(session)
    base.seed_bill(session, base.SALE[:2], fulfillment="Seller Fulfilled")
    base.seed_listing(session)
    base.seed_fx(session)
    base.seed_outbound_and_entry(session)
    session.flush()
    calculator = OrderReviewCalculator(session, source_account_ref=base.ACCOUNT)
    before = calculator.recalc_period(STORE, base.PERIOD)
    original = base.current_lines(session)[0]
    assert original.purchase_cny is original.head_cny is None
    assert original.last_leg_cny == Decimal("14.4")
    order = session.scalars(select(base.FinWmsOutboundOrder)).one()
    order.items = [
        dict(
            order.items[0],
            seller_statement=dict(
                wid="warehouse",
                sku=base.LOCAL_SKU,
                currency_code="CNY",
                statement_ids=["s1"],
                single_cg_price="56",
                head_stock_price="27.28",
            ),
        )
    ]
    session.flush()
    result = calculator.recalc_period(STORE, base.PERIOD, skip_if_fingerprint=before.fingerprint)
    assert result.lines_new_version == 1 and result.pending == 1
    line = base.current_lines(session)[0]
    assert (line.purchase_cny, line.head_cny, line.last_leg_cny) == (
        Decimal("56"),
        Decimal("27.28"),
        Decimal("14.4"),
    )
    assert line.cost_total_cny == Decimal("97.68")
    assert line.reasons == ["self_fulfilled"]
    assert (
        service.list_lines(
            session, filters=service.LineFilters(has_source="yes"), page=1, page_size=10
        )[1]
        == 1
    )


def test_has_source_no_and_mixed_segments(session: Session) -> None:
    """有一段是固定值的行算无源单；混合行（发货单 + 固定值）也算无源单。"""
    review = prepare_pending(session)
    line = session.scalars(
        select(SettlementOrderLine).where(
            SettlementOrderLine.line_key == review.line_key,
            SettlementOrderLine.is_current.is_(True),
        )
    ).one()
    line.cost_sources = [*line.cost_sources, {"kind": "fixed_value", "quantity": "1"}]
    session.flush()

    def count(**kwargs: object) -> int:
        filters = service.LineFilters(**kwargs)  # type: ignore[arg-type]
        return service.list_lines(session, filters=filters, page=1, page_size=10)[1]

    assert count(has_source="no") == 1
    assert count(has_source="yes") == 0
    assert count(source_kinds=["fixed_value"]) == 1
    assert count(source_kinds=["shipment"]) == 1


def test_cost_entry_confirm_then_review_flow(session: Session) -> None:
    review = prepare_pending(session)
    result = service.create_cost_entry(
        session,
        entry_payload(),
        actor="u-cost",
        actor_role="cost",
        request_id="r1",
        idempotency_key="idem-1",
    )
    # 录成本后不当场重算：只入队（用例里踢任务 = 当场扫队列）
    assert (result.affected_lines, result.recalculated_periods, result.replayed) == (1, 0, False)
    assert result.queued_periods == 1
    assert result.entry.status == "pending_first"
    replay = service.create_cost_entry(
        session,
        entry_payload(),
        actor="u-cost",
        actor_role="cost",
        request_id="r2",
        idempotency_key="idem-1",
    )
    assert replay.replayed is True and replay.entry.id == result.entry.id
    with pytest.raises(service.OrderReviewError, match="先撤销"):
        service.create_cost_entry(
            session,
            entry_payload(),
            actor="u",
            actor_role="c",
            request_id=None,
            idempotency_key=None,
        )

    session.refresh(review)
    line = base.current_lines(session)[0]
    assert line.reasons == ["manual_entry"]
    assert line.cost_entry_ids == [str(result.entry.id)]
    # 录入后不自动通过，进初审 / 终审（§8.4；#373 复审 P1）
    assert review.review_status == "pending"
    version_before = review.version  # 录入触发重算，内容变了版本已 +1
    first = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u-first",
        actor_role="r1",
        request_id=None,
        idempotency_key="rev-1",
    )
    assert first.items[0].review_status == "first_passed"
    entry = session.get(SettlementCostEntry, result.entry.id)
    assert entry is not None and entry.status == "first_passed"  # 录入记录状态同步
    # 同一个 Idempotency-Key 重放：按当时的记录返回，不再改状态
    replayed = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u-first",
        actor_role="r1",
        request_id=None,
        idempotency_key="rev-1",
    )
    assert replayed.items[0].review_status == "first_passed"
    session.refresh(review)
    # 首次初审 +1；同 key 重放不再 +1
    assert review.review_status == "first_passed" and review.version == version_before + 1

    # 撤销录入：已初审的行退回待审、录入记录撤销；同 key 重放返回首次结果
    revoked = service.revoke_cost_entry(
        session,
        result.entry.id,
        CostEntryRevoke(reason="重录", expected_version=1),
        actor="u-cost",
        actor_role="cost",
        request_id=None,
        idempotency_key="revoke-1",
    )
    assert revoked.replayed is False
    session.refresh(review)
    # 撤销后按计算结果回去：这一行发货单来源、没有待审原因 → 自动通过（2026-12-12 起没有负责人
    # 不再待审；以前这里靠 owner_missing 留在待审）
    assert review.review_status == "auto"
    again = service.revoke_cost_entry(
        session,
        result.entry.id,
        CostEntryRevoke(reason="重录", expected_version=2),
        actor="u-cost",
        actor_role="cost",
        request_id=None,
        idempotency_key="revoke-1",
    )
    assert again.replayed is True


def test_changed_after_review_filter_and_replay_is_per_actor(session: Session) -> None:
    review = prepare_pending(session)
    service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
        idempotency_key="same-key",
    )
    # 模拟重算写下的差异提示：它在审核行上，筛选要查审核行（#373 第 2 轮 P3-2）
    review.reasons = [service.CHANGED_AFTER_REVIEW]
    session.flush()
    _, flagged = service.list_lines(
        session,
        filters=service.LineFilters(reasons=[service.CHANGED_AFTER_REVIEW]),
        page=1,
        page_size=10,
    )
    assert flagged == 1
    _, other = service.list_lines(
        session, filters=service.LineFilters(reasons=["cost_missing"]), page=1, page_size=10
    )
    assert other == 0
    # 另一个人用了同一个 key：不当重放，照常终审（重放按 操作人 + key，P3-4）
    final = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="final", decision="pass"),
        actor="u2",
        actor_role="r2",
        request_id=None,
        idempotency_key="same-key",
    )
    assert final.items[0].review_status == "final_passed"
    session.refresh(review)
    assert service.CHANGED_AFTER_REVIEW not in review.reasons


def test_reviewed_line_gone_from_bill_keeps_review_record(session: Session) -> None:
    # 刘云龙终审：审核过的订单行这次不在账单里，重算不能删掉审核记录
    review = prepare_pending(session)
    service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u-first",
        actor_role="r1",
        request_id=None,
    )
    calculator = OrderReviewCalculator(session, source_account_ref=base.ACCOUNT)
    bill_lines = session.scalars(select(base.WalmartBillLine)).all()
    for row in bill_lines:
        row.missing_since = base.NOW
    session.flush()
    result = calculator.recalc_period(STORE, PERIOD)
    assert result.lines_kept_for_audit == 1
    session.refresh(review)
    # 谁、什么时候、什么结论都还在
    assert review.review_status == "first_passed"
    assert review.first_reviewed_by == "u-first" and review.first_reviewed_at is not None
    assert service.LINE_NOT_IN_BILL in review.reasons
    # 期计数不算它；再审被拒
    period = next(p for p in service.list_periods(session) if p.period_key == PERIOD)
    assert period.first_passed_count == 0
    again = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="final", decision="pass"),
        actor="u-final",
        actor_role="r2",
        request_id=None,
    )
    assert again.items[0].error_code == service.ERR_LINE_NOT_IN_BILL

    # 行回到账单：沿用同一条审核行，标记清掉，初审结论保留
    for row in bill_lines:
        row.missing_since = None
    session.flush()
    calculator.recalc_period(STORE, PERIOD)
    session.refresh(review)
    assert review.review_status == "first_passed"
    assert service.LINE_NOT_IN_BILL not in review.reasons


def test_review_retry_returns_full_first_result_and_rejects_key_reuse(session: Session) -> None:
    # 刘云龙终审：重试原样返回第一次的完整结果（失败的也在）；同一编号不能换一批订单
    review = prepare_pending(session)
    missing = uuid4()
    request = ReviewRequest(review_ids=[review.id, missing], stage="first", decision="pass")
    first = service.review_lines(
        session, request, actor="u1", actor_role="r1", request_id=None, idempotency_key="k-1"
    )
    assert (first.succeeded, first.failed) == (1, 1)
    retry = service.review_lines(
        session, request, actor="u1", actor_role="r1", request_id=None, idempotency_key="k-1"
    )
    assert retry.model_dump() == first.model_dump()
    with pytest.raises(service.OrderReviewError) as caught:
        service.review_lines(
            session,
            ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
            actor="u1",
            actor_role="r1",
            request_id=None,
            idempotency_key="k-1",
        )
    assert caught.value.code == service.ERR_IDEMPOTENCY_REUSED


def test_review_stage_order_same_reviewer_and_revert(session: Session) -> None:
    review = prepare_pending(session)
    # 待审且没录成本：货本不为空（预填了四项）→ 允许初审
    first = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
    )
    assert (first.succeeded, first.items[0].review_status) == (1, "first_passed")
    same = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="final", decision="pass"),
        actor="u1",
        actor_role="r2",
        request_id=None,
    )
    assert (same.failed, same.items[0].error_code) == (1, service.ERR_SAME_REVIEWER)
    final = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="final", decision="pass"),
        actor="u2",
        actor_role="r2",
        request_id=None,
    )
    assert final.items[0].review_status == "final_passed"
    again = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u3",
        actor_role="r1",
        request_id=None,
    )
    assert again.items[0].error_code == service.ERR_STAGE_ORDER
    reverted = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="final", decision="revert", comment="x"),
        actor="u2",
        actor_role="r2",
        request_id=None,
    )
    assert reverted.items[0].review_status == "first_passed"
    rejected = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="reject", comment="不对"),
        actor="u1",
        actor_role="r1",
        request_id=None,
    )
    assert rejected.items[0].review_status == "rejected"
    with pytest.raises(service.OrderReviewError, match="退回必须填原因"):
        service.review_lines(
            session,
            ReviewRequest(review_ids=[review.id], stage="first", decision="reject"),
            actor="u1",
            actor_role="r1",
            request_id=None,
        )
    missing = service.review_lines(
        session,
        ReviewRequest(review_ids=[uuid4()], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
    )
    assert missing.items[0].error_code == service.ERR_NOT_FOUND
    # ≥ 20 行要 confirm_token（PRP §5）
    many = [uuid4() for _ in range(service.BATCH_CONFIRM_THRESHOLD)]
    with pytest.raises(service.OrderReviewError, match="二次确认"):
        service.review_lines(
            session,
            ReviewRequest(review_ids=many, stage="first", decision="pass"),
            actor="u1",
            actor_role="r1",
            request_id=None,
        )
    confirmed = service.review_lines(
        session,
        ReviewRequest(
            review_ids=many,
            stage="first",
            decision="pass",
            confirm_token=service.BATCH_CONFIRM_TOKEN,
        ),
        actor="u1",
        actor_role="r1",
        request_id=None,
    )
    assert confirmed.failed == len(many)
    actions = session.scalars(
        select(SettlementReviewAction).order_by(SettlementReviewAction.acted_at)
    ).all()
    assert [(a.stage, a.decision) for a in actions] == [
        ("first", "pass"),
        ("final", "pass"),
        ("final", "revert"),
        ("first", "reject"),
    ]
    session.refresh(review)
    assert review.version == 5


def test_closed_month_blocks_writes_and_auto_rows_need_no_review(session: Session) -> None:
    review = prepare_pending(session)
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
    with pytest.raises(service.OrderReviewError, match="已结账"):
        service.create_cost_entry(
            session,
            entry_payload(),
            actor="u",
            actor_role="c",
            request_id=None,
            idempotency_key=None,
        )
    blocked = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
    )
    assert blocked.items[0].error_code == service.ERR_MONTH_CLOSED
    assert (
        service.recalc(session, RecalcRequest(store_ids=[STORE])).items[0].status
        == "skipped_closed"
    )


def test_auto_passed_row_cannot_be_reviewed(session: Session) -> None:
    base.seed_all(session)
    OrderReviewCalculator(session, source_account_ref=base.ACCOUNT).recalc_period(STORE, PERIOD)
    review = session.scalars(select(SettlementOrderReview)).one()
    assert review.review_status == "auto"
    result = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
    )
    assert result.items[0].error_code == service.ERR_ALREADY_PASSED


def test_override_without_reason_records_default_and_revoke_checks_version(
    session: Session,
) -> None:
    """修正不填原因也能录（Rocky 2026-12-08），记默认原因；撤销照旧核对版本。"""
    prepare_pending(session)
    created = service.create_cost_entry(
        session,
        entry_payload(entry_kind="override", reason="  ", purchase_cny=Decimal("4")),
        actor="u",
        actor_role="c",
        request_id=None,
        idempotency_key=None,
    )
    assert created.entry.reason == service.DEFAULT_OVERRIDE_REASON
    assert base.current_lines(session)[0].purchase_cny == Decimal("4")
    with pytest.raises(service.OrderReviewError, match="刷新"):
        service.revoke_cost_entry(
            session,
            created.entry.id,
            CostEntryRevoke(reason="x", expected_version=9),
            actor="u",
            actor_role="c",
            request_id=None,
        )
    entry = session.get(SettlementCostEntry, created.entry.id)
    assert entry is not None and entry.status == "pending_first"


def test_manual_recalc_resolves_failed_queue_rows_of_that_period(session: Session) -> None:
    # 迁移 0105 的回滚保护挡 failed 的期：页面手动重算成功后，这一期的 failed 要变 done
    base.seed_all(session)
    other_period = "2026-11-17"
    recalc_queue.enqueue(
        session,
        source_account_ref=base.ACCOUNT,
        pairs=[(STORE, PERIOD), (STORE, other_period)],
        reason="test",
    )
    session.flush()
    session.execute(
        SettlementRecalcQueue.__table__.update()
        .where(SettlementRecalcQueue.period_key == PERIOD)
        .values(status="failed", last_error="RuntimeError")
    )
    result = service.recalc(session, RecalcRequest(store_ids=[STORE]))
    assert [item.period_key for item in result.items] == [PERIOD]
    session.expire_all()
    rows = {
        row.period_key: (row.status, row.last_error)
        for row in session.scalars(select(SettlementRecalcQueue)).all()
    }
    assert rows[PERIOD] == ("done", None)
    # 没被手动重算的期不动（queued 照常由 sweep 处理）
    assert rows[other_period] == ("queued", None)


def test_closed_month_recalc_keeps_failed_queue_row_and_its_error(session: Session) -> None:
    # 已结账跳过不算算成功：failed 和失败原因都要留着（要补算走解锁 → 重算 → 再结账）
    base.seed_all(session)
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
    recalc_queue.enqueue(
        session, source_account_ref=base.ACCOUNT, pairs=[(STORE, PERIOD)], reason="test"
    )
    session.flush()
    session.execute(
        SettlementRecalcQueue.__table__.update().values(status="failed", last_error="RuntimeError")
    )
    result = service.recalc(session, RecalcRequest(store_ids=[STORE]))
    assert [item.status for item in result.items] == ["skipped_closed"]
    session.expire_all()
    row = session.scalars(select(SettlementRecalcQueue)).one()
    assert (row.status, row.last_error) == ("failed", "RuntimeError")


def test_periods_filter_is_scoped_by_store_when_period_keys_collide(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #387 终审：期编号只在店铺内唯一。A、B 两店同一个期编号，A 1 行、B 2 行；
    选 (A, 期) 只能回 A 的 1 行，选 (B, 期) 只回 B 的 2 行，两对都选回 3 行。"""
    store_b = "990000000000000002"
    base.seed_all(session)
    # 用同一套造数函数给 B 店造同一期：改模块里的店铺编号再造，造完改回来
    monkeypatch.setattr(base, "STORE", store_b)
    base.seed_period(session)
    base.seed_bill(session, base.SALE, order="900000000000000002")
    base.seed_bill(session, base.SALE, order="900000000000000003")
    monkeypatch.setattr(base, "STORE", STORE)
    session.flush()
    calculator = OrderReviewCalculator(session, source_account_ref=base.ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)
    calculator.recalc_period(store_b, PERIOD)

    def count(pairs: list[tuple[str, str]]) -> tuple[int, set[str]]:
        rows, total = service.list_lines(
            session, filters=service.LineFilters(periods=pairs), page=1, page_size=50
        )
        return total, {row.store_id for row in rows}

    assert count([(STORE, PERIOD)]) == (1, {STORE})
    assert count([(store_b, PERIOD)]) == (2, {store_b})
    assert count([(STORE, PERIOD), (store_b, PERIOD)]) == (3, {STORE, store_b})
    # 期列表也按店分开：同一个期编号两条，各自的行数
    periods = {(p.store_id, p.period_key): p.line_count for p in service.list_periods(session)}
    assert periods == {(STORE, PERIOD): 1, (store_b, PERIOD): 2}
    selected = service.list_periods(session, store_ids=[store_b])
    assert [(r.store_id, r.line_count) for r in selected] == [(store_b, 2)]
    assert service.list_periods(session, store_ids=["000000000000000000"]) == []


def test_period_month_and_version_keep_independent_source_rules(session: Session) -> None:
    prepare_pending(session)
    line = session.scalars(select(SettlementOrderLine)).one()
    line.source_account_ref = "another"
    session.flush()
    (period,) = service.list_periods(session)
    assert period.bill_month == line.bill_month
    assert period.calc_version is None and period.calculated_at is None


def test_last_review_note_on_rows_and_in_export(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """订单审核第二批：每行带最近一次审核动作和备注（通过可填可不填、退回必填）；
    导出 Excel 同筛选同排序，带审核状态、最近审核和备注；超过上限拒绝。"""
    review = prepare_pending(session)

    def act(stage: str, decision: str, comment: str | None, actor: str, key: str) -> None:
        result = service.review_lines(
            session,
            ReviewRequest(
                review_ids=[review.id],
                stage=stage,  # type: ignore[arg-type]
                decision=decision,  # type: ignore[arg-type]
                comment=comment,
            ),
            actor=actor,
            actor_role="r",
            request_id=None,
            idempotency_key=key,
        )
        assert result.succeeded == 1, result

    def last() -> tuple[str, str, str | None, str, str | None] | None:
        rows, _ = service.list_lines(session, filters=service.LineFilters(), page=1, page_size=10)
        action = rows[0].last_action
        if action is None:
            return None
        return (action.stage, action.decision, action.comment, action.actor_id, action.actor_name)

    assert last() is None
    act("first", "pass", "  核对过发货单  ", "u1", "k1")
    # 备注去掉首尾空格；用户表里查不到显示名时只给编号
    assert last() == ("first", "pass", "核对过发货单", "u1", None)
    act("first", "revert", None, "u2", "k2")
    assert last() == ("first", "revert", None, "u2", None)
    act("first", "reject", "头程不对", "u3", "k3")
    assert last() == ("first", "reject", "头程不对", "u3", None)

    content, total = service.export_lines(session, filters=service.LineFilters())
    assert total == 1
    (row,) = read_xlsx(content)
    assert row["客户订单号"] == base.ORDER
    assert row["店铺"] == f"{STORE}（店铺维表无此店）"
    assert row["销售（USD）"] == Decimal("20.0000")
    assert row["货本合计（CNY）"] == Decimal("6.5000")
    assert row["来源类型"] == "发货单"  # 只列类型、不带件数（Rocky 2026-12-08）
    assert row["单据号"] == CODE
    # 没有负责人不再是待审原因（Rocky 2026-12-12）：单元格为空，读表时整列不出现
    assert not row.get("待审原因")
    assert (row["审核状态"], row["最近审核"], row["审核备注"], row["备注人"]) == (
        "退回",
        "初审退回",
        "头程不对",
        "u3",
    )

    # 只导页面选中的列、按页面顺序（Rocky 2026-12-08）
    picked, _ = service.export_lines(
        session, filters=service.LineFilters(), columns=["purchaseOrder", "msku", "sourceKind"]
    )
    (picked_row,) = read_xlsx(picked)
    assert list(picked_row) == ["采购订单号", "MSKU", "来源类型"]

    _, none = service.export_lines(session, filters=service.LineFilters(statuses=["auto"]))
    assert none == 0
    with pytest.raises(service.OrderReviewError, match="排序"):
        service.export_lines(session, filters=service.LineFilters(), sort_by="x")
    monkeypatch.setattr(service, "EXPORT_MAX_ROWS", 0)
    with pytest.raises(service.OrderReviewError) as too_many:
        service.export_lines(session, filters=service.LineFilters())
    assert too_many.value.code == service.ERR_EXPORT_TOO_LARGE
    # 计数时没超、读的时候超了（计数后又进来行）：读到第 EXPORT_MAX_ROWS + 1 行同样拒绝
    monkeypatch.setattr(service, "EXPORT_MAX_ROWS", 1)
    assert service.export_lines(session, filters=service.LineFilters())[1] == 1
    with pytest.raises(service.OrderReviewError) as late:
        list(service._capped(iter([object(), object()])))
    assert late.value.code == service.ERR_EXPORT_TOO_LARGE


def test_batch_cost_entries_each_item_stands_alone(session: Session) -> None:
    """批量 / 导入录成本：预览只校验不写；提交每条各自成败、合并重算一次；重试原样返回。"""
    review = prepare_pending(session)
    good = CostEntryBatchItem(
        store_id=STORE,
        scope=CostEntryScope(msku=MSKU, shipping_list_code=CODE),
        purchase_cny=Decimal("4"),
        head_cny=Decimal("3.5"),
    )
    unused = CostEntryBatchItem(
        store_id=STORE,
        scope=CostEntryScope(msku="SYN-NOPE", shipping_list_code="SP2026T9999"),
        purchase_cny=Decimal("1"),
    )
    request = CostEntryBatchRequest(items=[good, unused], reason="导入核对")

    preview = service.create_cost_entries(
        session,
        request.model_copy(update={"dry_run": True}),
        actor="u-cost",
        actor_role="cost",
        request_id="r0",
        idempotency_key="batch-k",
    )
    assert (preview.succeeded, preview.failed, preview.dry_run, preview.recalculated_periods) == (
        1,
        1,
        True,
        0,
    )
    assert preview.items[0].ok and preview.items[0].affected_lines == 1
    assert preview.items[0].entry is None  # 预览不建录入
    assert preview.items[1].error_code == service.ERR_SCOPE_UNUSED
    assert session.scalars(select(SettlementCostEntry)).all() == []

    result = service.create_cost_entries(
        session,
        request,
        actor="u-cost",
        actor_role="cost",
        request_id="r1",
        idempotency_key="batch-k",
    )
    assert (result.succeeded, result.failed, result.recalculated_periods) == (1, 1, 0)
    assert result.queued_periods == 1
    entry = result.items[0].entry
    assert entry is not None and entry.entry_kind == "override" and entry.reason == "导入核对"
    assert base.current_lines(session)[0].purchase_cny == Decimal("4")
    session.refresh(review)
    assert review.review_status == "pending"

    # 同一批次重试：已成功的那条原样返回 replayed，失败的那条再试仍失败，不重复建录入
    again = service.create_cost_entries(
        session,
        request,
        actor="u-cost",
        actor_role="cost",
        request_id="r2",
        idempotency_key="batch-k",
    )
    assert again.items[0].replayed is True and again.items[0].entry is not None
    assert again.items[0].entry.id == entry.id
    assert again.items[1].ok is False
    assert len(session.scalars(select(SettlementCostEntry)).all()) == 1

    # 换批次再录同一范围：撞「已有未撤销的录入」，整条失败，其他条不受影响
    third = service.create_cost_entries(
        session,
        CostEntryBatchRequest(items=[good], reason="再来一次"),
        actor="u-cost",
        actor_role="cost",
        request_id="r3",
        idempotency_key="batch-k2",
    )
    assert third.items[0].error_code == service.ERR_ENTRY_EXISTS
    assert len(session.scalars(select(SettlementCostEntry)).all()) == 1

    # 同一批次编号只发失败那条（子集）、或改了价格 / 原因：内容变了，整批 409、一条不写
    # （#399 复审第 2 项：同一编号内容有任何变化都拒收）
    for changed_items, reason in (
        ([unused], "导入核对"),
        ([good.model_copy(update={"purchase_cny": Decimal("5")}), unused], "导入核对"),
        ([good, unused], "改了原因"),
    ):
        with pytest.raises(service.OrderReviewError) as reused:
            service.create_cost_entries(
                session,
                CostEntryBatchRequest(items=changed_items, reason=reason),
                actor="u-cost",
                actor_role="cost",
                request_id="r6",
                idempotency_key="batch-k",
            )
        assert reused.value.status_code == 409
        assert reused.value.code == service.ERR_IDEMPOTENCY_REUSED
    stored = session.scalars(select(SettlementCostEntry)).one()
    assert stored.purchase_cny == Decimal("4")


def test_batch_item_key_keeps_document_types_apart() -> None:
    """同店同 MSKU，发货单号和出库单号刚好一样：是两张单据，条目键不能相同（#399 复审）。"""
    shipping = CostEntryBatchItem(
        store_id=STORE, scope=CostEntryScope(msku=MSKU, shipping_list_code="SYN-ABC001")
    )
    outbound = CostEntryBatchItem(
        store_id=STORE, scope=CostEntryScope(msku=MSKU, outbound_order_no="SYN-ABC001")
    )
    assert service._batch_item_key("k", shipping, 0, "s") != service._batch_item_key(
        "k", outbound, 0, "s"
    )


def test_batch_key_reuse_with_changed_items_is_rejected(session: Session) -> None:
    """同一批次编号：店铺 / MSKU / 单据类型 / 单号 / 价格 / 原因任何一项变了都整批 409、不写；
    整批原样重发照常重放和再试；只发子集也 409；换新编号不拦（#399 复审第 2 项）。"""
    prepare_pending(session)
    good = CostEntryBatchItem(
        store_id=STORE,
        scope=CostEntryScope(msku=MSKU, shipping_list_code=CODE),
        purchase_cny=Decimal("4"),
    )
    unused = CostEntryBatchItem(
        store_id=STORE,
        scope=CostEntryScope(msku="SYN-NOPE", shipping_list_code="SP2026T9999"),
        purchase_cny=Decimal("1"),
    )

    def submit(items: list[CostEntryBatchItem], key: str = "batch-r", reason: str = "导入核对"):
        return service.create_cost_entries(
            session,
            CostEntryBatchRequest(items=items, reason=reason),
            actor="u-cost",
            actor_role="cost",
            request_id="r7",
            idempotency_key=key,
        )

    first = submit([good, unused])
    assert first.items[0].ok is True and first.items[1].error_code == service.ERR_SCOPE_UNUSED
    entry_id = first.items[0].entry.id if first.items[0].entry else None

    other_msku = CostEntryScope(msku="SYN-M2", shipping_list_code=CODE)
    outbound_same_no = CostEntryScope(msku=MSKU, outbound_order_no=CODE)  # 发货单改出库单，同单号
    other_no = CostEntryScope(msku=MSKU, shipping_list_code="SYN-S2")
    variants: list[tuple[list[CostEntryBatchItem], str]] = [
        ([good.model_copy(update={"store_id": "9000002"}), unused], "导入核对"),
        ([good.model_copy(update={"scope": other_msku}), unused], "导入核对"),
        ([good.model_copy(update={"scope": outbound_same_no}), unused], "导入核对"),
        ([good.model_copy(update={"scope": other_no}), unused], "导入核对"),
        ([good.model_copy(update={"purchase_cny": Decimal("5")}), unused], "导入核对"),
        ([good, unused], "改了原因"),
        ([good], "导入核对"),  # 只发子集
        ([good, unused.model_copy(update={"scope": good.scope})], "导入核对"),  # 失败那条改了范围
    ]
    for items, reason in variants:
        with pytest.raises(service.OrderReviewError) as reused:
            submit(items, reason=reason)
        assert reused.value.status_code == 409
        assert reused.value.code == service.ERR_IDEMPOTENCY_REUSED
    assert len(session.scalars(select(SettlementCostEntry)).all()) == 1

    # 整批原样重发：已录的重放，失败的照常再试、仍报自己的错
    again = submit([good, unused])
    assert again.items[0].replayed is True and again.items[0].entry is not None
    assert again.items[0].entry.id == entry_id
    assert again.items[1].error_code == service.ERR_SCOPE_UNUSED
    # 金额写法不同（4 和 4.0000）不算内容变了
    same = submit([good.model_copy(update={"purchase_cny": Decimal("4.0000")}), unused])
    assert same.items[0].replayed is True

    # 换新编号：不拦，走逐条校验（这个范围已有录入，报已存在）
    fresh = submit([good], key="batch-r2")
    assert fresh.items[0].error_code == service.ERR_ENTRY_EXISTS
    assert len(session.scalars(select(SettlementCostEntry)).all()) == 1


def test_single_entry_replay_needs_same_content(session: Session) -> None:
    """单条录成本：同一请求编号内容相同才重放（金额按数值、原因去空格比）；
    内容不同报 409（#399 复审）。"""
    prepare_pending(session)

    def create(**overrides: object) -> service.CostEntryResult:
        return service.create_cost_entry(
            session,
            entry_payload(**overrides),
            actor="u",
            actor_role="c",
            request_id=None,
            idempotency_key="single-k",
        )

    first = create(entry_kind="override", reason="领星值不对", purchase_cny=Decimal("29"))
    again = create(entry_kind="override", reason=" 领星值不对 ", purchase_cny=Decimal("29.0000"))
    assert again.replayed is True and again.entry.id == first.entry.id
    for changed in (
        {"purchase_cny": Decimal("35")},
        {"reason": "改了原因"},
        {"head_cny": None},
        {"entry_kind": "confirm", "reason": None},
    ):
        values: dict[str, object] = {
            "entry_kind": "override",
            "reason": "领星值不对",
            "purchase_cny": Decimal("29"),
        }
        values.update(changed)
        with pytest.raises(service.OrderReviewError) as reused:
            create(**values)
        assert reused.value.status_code == 409
        assert reused.value.code == service.ERR_IDEMPOTENCY_REUSED
    assert len(session.scalars(select(SettlementCostEntry)).all()) == 1


def test_concurrent_same_scope_entry_still_rolls_back_with_409(session: Session) -> None:
    """撞唯一索引（另一个请求抢先录了同一范围）时仍然回滚并报 409（#373 的并发保护，#399 复审）。"""
    prepare_pending(session)
    session.add(
        SettlementSetting(
            setting_key="wfs_carrier_provider_ids",
            effective_month=date(2026, 4, 1),
            value={"provider_ids": ["9998"]},
            updated_by="tester",
        )
    )
    session.flush()
    fired: list[bool] = []

    def other_request_wins(sess: Session, *_: object) -> None:
        # 这次录入写库前一刻，另一个请求在同一事务外抢先写进了同一范围（这里用同连接模拟）
        if fired:
            return
        fired.append(True)
        sess.connection().execute(
            SettlementCostEntry.__table__.insert().values(
                store_id=STORE,
                msku=MSKU,
                shipping_list_code=base.CODE,
                scope_ref=f"shipping:{base.CODE}",
                entry_kind="confirm",
                actor_id="other",
                actor_role="cost",
            )
        )

    event.listen(session, "before_flush", other_request_wins)
    try:
        with pytest.raises(service.OrderReviewError) as raced:
            service.create_cost_entry(
                session,
                entry_payload(),
                actor="u",
                actor_role="c",
                request_id=None,
                idempotency_key="race-k",
            )
    finally:
        event.remove(session, "before_flush", other_request_wins)
    assert fired == [True]
    assert (raced.value.status_code, raced.value.code) == (409, service.ERR_ENTRY_EXISTS)
    # 回滚了：同一事务里之前的改动也撤掉，这次的录入没写进去
    assert (
        session.scalars(
            select(SettlementSetting).where(SettlementSetting.effective_month == date(2026, 4, 1))
        ).one_or_none()
        is None
    )
    assert (
        session.scalars(
            select(SettlementCostEntry).where(SettlementCostEntry.idempotency_key == "race-k")
        ).one_or_none()
        is None
    )


def test_entries_without_reason_replay_and_batch_uses_default(session: Session) -> None:
    """不填原因：单条同一请求编号重试认得出（比对的是补好的默认原因）；批量整批没填原因、
    这条也没填，记默认原因（Rocky 2026-12-08）。"""
    prepare_pending(session)
    first = service.create_cost_entry(
        session,
        entry_payload(entry_kind="override", reason=None, purchase_cny=Decimal("29")),
        actor="u",
        actor_role="c",
        request_id=None,
        idempotency_key="no-reason-k",
    )
    again = service.create_cost_entry(
        session,
        entry_payload(entry_kind="override", reason=" ", purchase_cny=Decimal("29")),
        actor="u",
        actor_role="c",
        request_id=None,
        idempotency_key="no-reason-k",
    )
    assert again.replayed is True and again.entry.id == first.entry.id
    assert first.entry.reason == service.DEFAULT_OVERRIDE_REASON

    revoked = service.revoke_cost_entry(
        session,
        first.entry.id,
        CostEntryRevoke(reason="重录", expected_version=1),
        actor="u",
        actor_role="c",
        request_id=None,
    )
    assert revoked.entry.status == "revoked"
    item = CostEntryBatchItem(
        store_id=STORE,
        scope=CostEntryScope(msku=MSKU, shipping_list_code=CODE),
        purchase_cny=Decimal("4"),
        head_cny=Decimal("3.5"),
    )
    result = service.create_cost_entries(
        session,
        CostEntryBatchRequest(items=[item]),
        actor="u",
        actor_role="c",
        request_id=None,
        idempotency_key="batch-no-reason",
    )
    assert result.succeeded == 1
    entry = result.items[0].entry
    assert entry is not None and entry.reason == service.DEFAULT_OVERRIDE_REASON


def test_failed_single_entry_keeps_earlier_changes_in_same_transaction(session: Session) -> None:
    """单条录成本校验不过：不回滚同一事务里之前的改动，提交后还在（#399 复审第 3 项）。"""
    review = prepare_pending(session)
    session.add(
        SettlementSetting(
            setting_key="wfs_carrier_provider_ids",
            effective_month=date(2026, 3, 1),
            value={"provider_ids": ["9999"]},
            updated_by="tester",
        )
    )
    session.flush()
    with pytest.raises(service.OrderReviewError, match="至少录一项成本"):
        service.create_cost_entry(
            session,
            entry_payload(entry_kind="override", purchase_cny=None, head_cny=None),
            actor="u",
            actor_role="c",
            request_id=None,
            idempotency_key=None,
        )
    session.commit()
    session.expire_all()
    kept = session.scalars(
        select(SettlementSetting).where(SettlementSetting.effective_month == date(2026, 3, 1))
    ).one()
    assert kept.value == {"provider_ids": ["9999"]}
    assert session.get(SettlementOrderReview, review.id) is not None


def test_batch_cost_entries_reject_duplicate_scope_in_same_batch(session: Session) -> None:
    """同一批里同一范围两条：第二条预览就标「已存在」，提交也一样；只建一条录入（审核 P3-2）。"""
    prepare_pending(session)
    item = CostEntryBatchItem(
        store_id=STORE,
        scope=CostEntryScope(msku=MSKU, shipping_list_code=CODE),
        purchase_cny=Decimal("4"),
    )
    request = CostEntryBatchRequest(items=[item, item.model_copy()], reason="重复行")
    for dry_run in (True, False):
        result = service.create_cost_entries(
            session,
            request.model_copy(update={"dry_run": dry_run}),
            actor="u-cost",
            actor_role="cost",
            request_id="r5",
            idempotency_key="batch-dup",
        )
        assert result.items[0].ok is True
        assert result.items[1].ok is False
        assert result.items[1].error_code == service.ERR_ENTRY_EXISTS
    assert len(session.scalars(select(SettlementCostEntry)).all()) == 1


def seed_order_item(
    session: Session,
    *,
    order_no: str,
    purchase_raw: str | None,
    store_id: str = STORE,
    ordinal: int = 0,
) -> None:
    """领星订单明细一行（只填订单时间要用的列）：客户订单号 reference_no + 10 位秒级时间戳。"""
    session.execute(
        text(
            "INSERT INTO fact_walmart_order_items (id, source_account_ref, store_id, "
            "source_order_id, source_order_line_id, source_line_hash, canonical_identity_hash, "
            "is_identity_current, source_line_ordinal, reference_no, source_purchase_at_raw, "
            "synced_at, created_at, updated_at) VALUES (:id, :account, :store, :source_order, "
            ":line, :line_hash, :identity, true, :ordinal, :order_no, :raw, now(), now(), now())"
        ),
        {
            "id": uuid4(),
            "account": base.ACCOUNT,
            "store": store_id,
            "source_order": f"103{order_no[-15:]}",
            "line": f"{order_no}-{ordinal}",
            # 唯一键是 账号 + 领星单号 + 行摘要：不同店同一订单号也要各是各的行
            "line_hash": hashlib.sha256(f"{store_id}|{order_no}|{ordinal}".encode()).hexdigest(),
            "identity": f"{uuid4().int:064x}",
            "ordinal": ordinal,
            "order_no": order_no,
            "raw": purchase_raw,
        },
    )


def test_order_time_comes_from_lingxing_order_items(session: Session) -> None:
    """订单时间：按店铺 + 客户订单号取领星订单明细里最早的下单时间，只留北京日期；

    对不上 / 写法不对为空；可排序、进导出。
    """
    prepare_pending(session)
    # 同一订单两行（两个 SKU）：取最早；别的店同号不算；时间戳写法不对的当没有
    seed_order_item(session, order_no=base.ORDER, purchase_raw="1796000000", ordinal=0)
    seed_order_item(session, order_no=base.ORDER, purchase_raw="1795990000", ordinal=1)
    seed_order_item(
        session, order_no=base.ORDER, purchase_raw="1700000000", store_id="990000000000000009"
    )
    seed_order_item(session, order_no="900000000000000009", purchase_raw="2026-11-01 00:00:00")
    session.flush()

    rows, _ = service.list_lines(session, filters=service.LineFilters(), page=1, page_size=10)
    assert rows[0].order_date == date(2026, 11, 30)  # 1795990000 = 北京 11-30 06:06，UTC 还是 11-29
    by_time, _ = service.list_lines(
        session, filters=service.LineFilters(), page=1, page_size=10, sort_by="order_date"
    )
    assert [r.platform_order_no for r in by_time] == [base.ORDER]
    content, _ = service.export_lines(session, filters=service.LineFilters())
    (row,) = read_xlsx(content)
    assert row["订单时间"] == "2026-11-30"


def test_order_time_is_empty_when_no_order_item(session: Session) -> None:
    prepare_pending(session)
    rows, _ = service.list_lines(session, filters=service.LineFilters(), page=1, page_size=10)
    assert rows[0].order_date is None
    content, _ = service.export_lines(session, filters=service.LineFilters())
    (row,) = read_xlsx(content)
    assert "订单时间" not in row  # 空值不写格子


def test_purchase_order_no_is_stored_searched_sorted_and_exported(session: Session) -> None:
    """两个单号（Rocky 2026-12-07）：结果行带采购订单号；订单号搜索两个号都认；可排序；导出两列。"""
    purchase_order = "129000000000000001"
    base.seed_period(session)
    base.seed_bill(session, base.SALE, purchase_order=purchase_order)
    base.seed_shipment(session)
    base.seed_listing(session)
    base.seed_fx(session)
    base.seed_settings(session)
    session.flush()
    calculator = OrderReviewCalculator(session, source_account_ref=base.ACCOUNT)
    calculator.recalc_period(STORE, PERIOD)

    def count(**kwargs: object) -> int:
        filters = service.LineFilters(**kwargs)  # type: ignore[arg-type]
        return service.list_lines(session, filters=filters, page=1, page_size=10)[1]

    rows, _ = service.list_lines(
        session, filters=service.LineFilters(), page=1, page_size=10, sort_by="purchase_order_no"
    )
    assert (rows[0].platform_order_no, rows[0].purchase_order_no) == (base.ORDER, purchase_order)
    assert count(search_field="order_no", search_values=[purchase_order[-6:]]) == 1
    assert count(search_field="order_no", search_values=[purchase_order], search_exact=True) == 1
    assert count(search_field="order_no", search_values=[base.ORDER], search_exact=True) == 1
    assert count(keyword=purchase_order[:9]) == 1
    content, _ = service.export_lines(session, filters=service.LineFilters())
    (row,) = read_xlsx(content)
    assert (row["客户订单号"], row["采购订单号"]) == (base.ORDER, purchase_order)

    # 老行没有采购订单号（0112 之前算的）：再算一遍内容没变也补上，不写新版本
    line = session.scalars(
        select(SettlementOrderLine).where(SettlementOrderLine.is_current.is_(True))
    ).one()
    line.purchase_order_no = None
    session.flush()
    result = calculator.recalc_period(STORE, PERIOD)
    session.expire_all()
    line = session.scalars(
        select(SettlementOrderLine).where(SettlementOrderLine.is_current.is_(True))
    ).one()
    assert (result.lines_unchanged, result.lines_new_version) == (1, 0)
    assert line.purchase_order_no == purchase_order


def control_logs(session: Session, *actions: str) -> list[OpsSettlementRecalcControlLog]:
    log = OpsSettlementRecalcControlLog
    return list(
        session.scalars(
            select(log).where(log.action.in_(actions)).order_by(log.occurred_at, log.request_id)
        ).all()
    )


def test_manual_recalc_skips_periods_while_auto_recalc_holds_the_lock(session: Session) -> None:
    """重算修复 §6-3：页面手动重算和自动重算抢同一把锁；自动重算正拿着锁时这一期记
    skipped_busy、不算；放锁后照常算。每次手动重算记一笔操作日志（审核 P3-2）。"""
    base.seed_all(session)
    with session.get_bind().engine.connect() as holder:
        holder.execute(text("SELECT pg_advisory_lock(:key)"), {"key": lock_key()})
        try:
            busy = service.recalc(
                session, RecalcRequest(store_ids=[STORE]), actor="u9", request_id="r1"
            )
        finally:
            holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key()})
    assert [item.status for item in busy.items] == ["skipped_busy"]
    assert base.current_lines(session) == []
    done = service.recalc(session, RecalcRequest(store_ids=[STORE]), actor="u9", request_id="r2")
    assert [item.status for item in done.items] == ["calculated"]
    logs = control_logs(session, "manual_recalc")
    assert [(log.actor_id, log.request_id, log.details) for log in logs] == [
        ("u9", "r1", {"periods_total": 1, "skipped_busy": 1}),
        ("u9", "r2", {"periods_total": 1, "calculated": 1}),
    ]


def test_cost_entry_only_queues_its_periods_and_never_recalcs_inline(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生产 2026-12-09：录成本后当场重算跨 5 期，超过网关 60 秒（实际已录上，页面报失败）。
    改为只把受影响的期写进重算队列（马上可领），和录入一起提交，再踢任务；不当场重算。
    暂停期间返回 queued_until_resume，页面提示「自动重算恢复后再算」。"""
    prepare_pending(session)
    kicks: list[dict[str, object]] = []
    monkeypatch.setattr(
        tasks_module, "kick_order_review_recalc", lambda **kw: kicks.append(kw) or True
    )

    def no_inline(*args: object, **kwargs: object) -> None:
        raise AssertionError("cost entry must not recalc inline")

    monkeypatch.setattr(OrderReviewCalculator, "recalc_period", no_inline)
    result = service.create_cost_entry(
        session,
        entry_payload(),
        actor="u-cost",
        actor_role="cost",
        request_id="r1",
        idempotency_key="idem-queued",
    )
    assert (result.recalculated_periods, result.queued_periods) == (0, 1)
    # 迁移 0115 种子是暂停，排队的期要等恢复才算
    assert result.queued_until_resume is tasks_module.recalc_paused(session) is True
    queue = SettlementRecalcQueue
    row = session.scalars(
        select(queue).where(queue.store_id == STORE, queue.period_key == PERIOD)
    ).one()
    assert (row.status, row.reason) == ("queued", "cost_entry")
    assert row.not_before is not None and row.not_before <= datetime.now(UTC)
    assert session.get(SettlementCostEntry, result.entry.id) is not None
    assert kicks == [{"reason": "cost_entry"}]


def test_lines_waiting_for_a_queued_recalc_are_marked_pending(session: Session) -> None:
    """#415 审核 P2-2：这一期在队列里排着或正在算、且排队晚于这行的计算时间 → recalc_pending；
    算完（done）就不再标。页面据此标「重算中」，批量审核确认框提示。"""
    prepare_pending(session)

    def pending() -> list[bool]:
        items, _ = service.list_lines(session, filters=service.LineFilters(), page=1, page_size=10)
        return [item.recalc_pending for item in items]

    assert pending() == [False]
    recalc_queue.enqueue(
        session, source_account_ref="primary", pairs=[(STORE, PERIOD)], reason="t", due_now=True
    )
    session.flush()
    assert pending() == [True]
    queue = SettlementRecalcQueue
    row = session.scalars(select(queue).where(queue.period_key == PERIOD)).one()
    row.status = "done"
    session.flush()
    assert pending() == [False]


def test_cost_entry_also_queues_later_periods_whose_refunds_reverse_the_line(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """录成本后按订单号跨期求期，后面期的退款行那一期也入队。退款行 2026-12-12 起不冲回成本
    （按 0），入队只是多算一期、结果不变；跨期求期的规则不动，保持和同步路径同一个函数。"""
    prepare_pending(session)
    later = base.seed_refund_period(session)
    OrderReviewCalculator(session, source_account_ref=base.ACCOUNT).recalc_period(STORE, later)
    monkeypatch.setattr(tasks_module, "kick_order_review_recalc", lambda **kw: True)
    result = service.create_cost_entry(
        session,
        entry_payload(),
        actor="u-cost",
        actor_role="cost",
        request_id="r1",
        idempotency_key="idem-refund",
    )
    queue = SettlementRecalcQueue
    queued = set(
        session.execute(
            select(queue.store_id, queue.period_key).where(queue.status == "queued")
        ).all()
    )
    assert queued == {(STORE, PERIOD), (STORE, later)} and result.queued_periods == 2


def test_pause_and_resume_are_stored_logged_and_resume_kicks(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重算修复 P0-08：迁移种子是暂停；恢复 / 暂停存库，每个新请求记一笔（状态没变记 changed
    = false）；状态从暂停变成恢复才踢一次扫描任务；任务看到的暂停状态和这里一致。"""
    kicks: list[dict[str, object]] = []
    monkeypatch.setattr(
        tasks_module, "kick_order_review_recalc", lambda **kw: kicks.append(kw) or True
    )
    assert recalc_control.control_status(session).paused is True
    resumed, _ = recalc_control.set_paused(
        session,
        action="resume",
        actor="u1",
        reason="遗留期已核",
        request_id="q1",
        idempotency_key="k1",
    )
    again, _ = recalc_control.set_paused(
        session, action="resume", actor="u1", reason=None, request_id="q2", idempotency_key="k2"
    )
    assert (resumed.paused, again.paused) == (False, False)
    assert tasks_module.recalc_paused(session) is False
    paused, replayed = recalc_control.set_paused(
        session, action="pause", actor="u2", reason="排查", request_id="q3", idempotency_key="k3"
    )
    assert (paused.paused, paused.paused_by, paused.reason, replayed) == (True, "u2", "排查", False)
    assert tasks_module.recalc_paused(session) is True
    logs = control_logs(session, "pause", "resume")
    assert [(log.action, log.actor_id, log.idempotency_key, log.details) for log in logs] == [
        ("resume", "u1", "k1", {"changed": True}),
        ("resume", "u1", "k2", {"changed": False}),
        ("pause", "u2", "k3", {"changed": True}),
    ]
    assert kicks == [{"reason": "resume"}]


def test_late_retry_of_an_old_resume_does_not_reopen_a_new_pause(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """评审 P1-3：恢复（k1）处理过后又被暂停（k2）；k1 迟到的重试只回放当前状态（仍暂停），
    不改状态、不记新记录、不踢任务。同一个编号换了动作 / 原因 → 冲突。"""
    kicks: list[dict[str, object]] = []
    monkeypatch.setattr(
        tasks_module, "kick_order_review_recalc", lambda **kw: kicks.append(kw) or True
    )
    recalc_control.set_paused(
        session, action="resume", actor="u1", reason=None, request_id="q1", idempotency_key="k1"
    )
    recalc_control.set_paused(
        session, action="pause", actor="u2", reason="排查", request_id="q2", idempotency_key="k2"
    )
    late, replayed = recalc_control.set_paused(
        session, action="resume", actor="u1", reason=None, request_id="q3", idempotency_key="k1"
    )
    assert (late.paused, replayed) == (True, True)
    assert tasks_module.recalc_paused(session) is True
    assert [log.idempotency_key for log in control_logs(session, "pause", "resume")] == [
        "k1",
        "k2",
    ]
    assert kicks == [{"reason": "resume"}]
    with pytest.raises(recalc_control.RecalcControlConflict):
        recalc_control.set_paused(
            session, action="pause", actor="u1", reason=None, request_id="q4", idempotency_key="k1"
        )
    with pytest.raises(recalc_control.RecalcControlConflict):
        recalc_control.set_paused(
            session,
            action="pause",
            actor="u2",
            reason="别的",
            request_id="q5",
            idempotency_key="k2",
        )
    assert tasks_module.recalc_paused(session) is True


# --------------------------------------------------------------------------- PR-B 成本格直接录入


def set_cost(
    session: Session,
    field: str,
    value: str,
    key: str,
    expected: object = None,
) -> LineCostResult:
    line = base.current_lines(session)[0]
    return service.set_line_cost(
        session,
        line.line_key,
        LineCostUpdate(field=field, value=Decimal(value), expected_entry_id=expected),
        actor="u-cost",
        actor_role="cost",
        request_id=None,
        idempotency_key=key,
    )


def test_cell_cost_writes_order_entry_and_falls_back_for_other_fields(session: Session) -> None:
    """PR-B §3-1：只录采购价 → 订单范围录入只有这一项，头程回落到来源；格子旁「录」标记带改前值。"""
    prepare_pending(session)
    result = set_cost(session, "purchase", "4.7", "cell-1")
    assert (result.entry.purchase_cny, result.entry.head_cny) == ("4.7000", None)
    assert result.entry.before == {
        "purchase_cny": "3.0000",
        "head_cny": "3.5000",
        "last_leg_cny": None,
    }
    assert (result.review_status, result.queued_periods, result.replayed) == ("pending", 1, False)
    entry = session.get(SettlementCostEntry, result.entry.id)
    assert entry is not None
    assert (entry.scope_ref, entry.platform_order_no) == (f"order:{base.ORDER}", base.ORDER)
    # 用例里踢任务 = 当场重算：订单录入套上，头程仍是来源值
    line = base.current_lines(session)[0]
    assert (line.purchase_cny, line.head_cny) == (Decimal("4.7"), Decimal("3.5"))
    assert line.reasons == ["manual_entry"]
    rows, _ = service.list_lines(session, filters=service.LineFilters(), page=1, page_size=10)
    assert rows[0].cost_entry is not None and rows[0].cost_entry.id == result.entry.id
    assert rows[0].pending_entry is False
    assert rows[0].purchase is not None and rows[0].purchase.amount == "4.7000"


def test_cell_cost_edit_again_replaces_and_guards_concurrent_and_replay(session: Session) -> None:
    """改了又改：旧录入撤销（被新录入替换），新录入沿用旧的另一项；expected_entry_id 对不上 409；
    同一请求编号同内容回放、不同内容 409。"""
    prepare_pending(session)
    first = set_cost(session, "purchase", "4.7", "cell-1")
    second = set_cost(session, "head", "3.6", "cell-2", expected=first.entry.id)
    assert (second.entry.purchase_cny, second.entry.head_cny) == ("4.7000", "3.6000")
    old = session.get(SettlementCostEntry, first.entry.id)
    new = session.get(SettlementCostEntry, second.entry.id)
    assert old is not None and new is not None
    assert (old.status, old.revoke_reason) == ("revoked", service.REPLACED_REASON)
    assert new.replaces_entry_id == first.entry.id
    line = base.current_lines(session)[0]
    assert (line.purchase_cny, line.head_cny) == (Decimal("4.7"), Decimal("3.6"))

    with pytest.raises(service.OrderReviewError) as stale:
        set_cost(session, "purchase", "5", "cell-3", expected=first.entry.id)
    assert (stale.value.status_code, stale.value.code) == (409, service.ERR_STALE_ENTRY)

    replay = set_cost(session, "head", "3.6", "cell-2", expected=first.entry.id)
    assert replay.replayed is True and replay.entry.id == second.entry.id
    with pytest.raises(service.OrderReviewError) as reused:
        set_cost(session, "head", "3.7", "cell-2", expected=first.entry.id)
    assert reused.value.code == service.ERR_IDEMPOTENCY_REUSED


def test_cell_cost_locked_after_review_until_reverted(session: Session) -> None:
    """初审 / 终审通过的行先退回再改（REVIEWED_LOCKED）；撤销初审后能改。尾程只自发货行。"""
    review = prepare_pending(session)

    def act(decision: str, key: str) -> None:
        result = service.review_lines(
            session,
            ReviewRequest(review_ids=[review.id], stage="first", decision=decision),
            actor="u1",
            actor_role="r1",
            request_id=None,
            idempotency_key=key,
        )
        assert result.succeeded == 1, result.items[0].message

    act("pass", "r-1")
    with pytest.raises(service.OrderReviewError) as locked:
        set_cost(session, "purchase", "4.7", "cell-1")
    assert (locked.value.status_code, locked.value.code) == (409, service.ERR_REVIEWED_LOCKED)
    act("revert", "r-2")
    assert set_cost(session, "purchase", "4.7", "cell-1").review_status == "pending"
    with pytest.raises(service.OrderReviewError) as last_leg:
        set_cost(session, "last_leg", "1", "cell-2")
    assert last_leg.value.status_code == 422
    # 审核AI P3-1：退款行不能在成本格里录（订单录入套不到退款行上）
    session.execute(
        text("UPDATE fact_settlement_order_lines SET line_kind = 'refund' WHERE is_current")
    )
    session.expire_all()
    with pytest.raises(service.OrderReviewError) as refund:
        set_cost(session, "purchase", "5", "cell-3")
    assert (refund.value.status_code, refund.value.code) == (422, service.ERR_VALIDATION)


def test_review_blocked_while_cost_is_zero(session: Session) -> None:
    """PR-B §2：头程为 0（cost_zero）不能通过，409 COST_ZERO；成本格补上、重算后能过。"""
    base.seed_all(session)
    base.FLOWS[base.ORDER] = [replace(base.flow(), logistics_total=Decimal("0"))]
    OrderReviewCalculator(session, source_account_ref=base.ACCOUNT).recalc_period(STORE, PERIOD)
    review = session.scalars(select(SettlementOrderReview)).one()
    request = ReviewRequest(review_ids=[review.id], stage="first", decision="pass")
    blocked = service.review_lines(
        session, request, actor="u1", actor_role="r1", request_id=None, idempotency_key="z-1"
    )
    assert blocked.items[0].error_code == service.ERR_COST_ZERO
    set_cost(session, "head", "3.5", "cell-1")
    assert base.current_lines(session)[0].reasons == ["manual_entry"]
    passed = service.review_lines(
        session, request, actor="u1", actor_role="r1", request_id=None, idempotency_key="z-2"
    )
    assert passed.succeeded == 1


def test_review_blocked_until_entry_is_recalculated(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-B §2：录过成本、还没按它重算的行 409 RECALC_PENDING；格子先显示录入的值，货本合计不变。
    用例在一个事务里，数据库时钟都一样，这里把录入时间往后挪 1 秒模拟「录入晚于计算」。"""
    review = prepare_pending(session)
    monkeypatch.setattr(tasks_module, "kick_order_review_recalc", lambda **_kw: True)
    result = set_cost(session, "purchase", "4.7", "cell-1")
    session.execute(
        text(
            "UPDATE manual_settlement_cost_entries "
            "SET created_at = created_at + interval '1 second' WHERE id = :id"
        ),
        {"id": result.entry.id},
    )
    session.expire_all()
    rows, _ = service.list_lines(session, filters=service.LineFilters(), page=1, page_size=10)
    assert rows[0].pending_entry is True
    assert rows[0].purchase is not None and rows[0].purchase.amount == "4.7000"
    assert rows[0].cost_total is not None and rows[0].cost_total.amount == "6.5000"
    blocked = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
        idempotency_key="p-1",
    )
    assert blocked.items[0].error_code == service.ERR_RECALC_PENDING

    # 审核AI P1-1：按这条录入重算过（审核行 calculated_at 晚于录入），哪怕订单行内容没变、
    # 没出新版本（created_at 不动），也放开
    session.execute(
        text(
            "UPDATE mart_settlement_order_review SET calculated_at = "
            "(SELECT created_at FROM manual_settlement_cost_entries WHERE id = :id)"
            " + interval '1 second' WHERE id = :review"
        ),
        {"id": result.entry.id, "review": review.id},
    )
    session.expire_all()
    rows, _ = service.list_lines(session, filters=service.LineFilters(), page=1, page_size=10)
    assert rows[0].pending_entry is False
    passed = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
        idempotency_key="p-2",
    )
    assert passed.succeeded == 1, passed.items[0].message


# ----------------------------------------------------------------------- PR-B 批量 / 导入按订单录

PURCHASE_ORDER = "129000000000000001"


def prepare_with_purchase_order(session: Session) -> SettlementOrderReview:
    """同 prepare_pending，但账单带采购订单号（导入可以只填采购订单号）。"""
    base.seed_period(session)
    base.seed_bill(session, base.SALE, purchase_order=PURCHASE_ORDER)
    base.seed_shipment(session)
    base.seed_listing(session, owner=None)
    base.seed_fx(session)
    base.seed_settings(session)
    base.FLOWS[base.ORDER] = [base.flow()]
    session.flush()
    OrderReviewCalculator(session, source_account_ref=base.ACCOUNT).recalc_period(STORE, PERIOD)
    return session.scalars(select(SettlementOrderReview)).one()


def order_item(number: str, **costs: str) -> CostEntryBatchItem:
    return CostEntryBatchItem(
        store_id=STORE,
        scope=CostEntryScope(msku=MSKU, platform_order_no=number),
        **{f"{name}_cny": Decimal(value) for name, value in costs.items()},
    )


def batch(
    session: Session, items: list[CostEntryBatchItem], key: str, *, dry_run: bool = False
) -> CostEntryBatchResult:
    return service.create_cost_entries(
        session,
        CostEntryBatchRequest(items=items, reason="导入", dry_run=dry_run),
        actor="u-cost",
        actor_role="cost",
        request_id=None,
        idempotency_key=key,
    )


def test_import_by_purchase_order_writes_one_order_entry_per_row(session: Session) -> None:
    """PR-B §3-2：导入只填采购订单号 → 换成客户订单号，按订单录；同一批同一单同一 MSKU 第二条报
    已存在；同一批次编号原样重发回放。"""
    prepare_with_purchase_order(session)
    preview = batch(session, [order_item(PURCHASE_ORDER, purchase="4.7")], "pv-1", dry_run=True)
    assert (preview.succeeded, preview.items[0].affected_lines) == (1, 1)
    assert preview.items[0].scope_ref == f"order:{base.ORDER}"
    items = [order_item(PURCHASE_ORDER, purchase="4.7"), order_item(base.ORDER, head="3.6")]
    result = batch(session, items, "imp-1")
    assert [i.ok for i in result.items] == [True, False]
    assert result.items[1].error_code == service.ERR_ENTRY_EXISTS
    entry = session.get(SettlementCostEntry, result.items[0].entry.id)
    assert entry is not None
    assert (entry.scope_ref, entry.prefilled["submitted_order_no"]) == (
        f"order:{base.ORDER}",
        PURCHASE_ORDER,
    )
    line = base.current_lines(session)[0]
    assert (line.purchase_cny, line.head_cny) == (Decimal("4.7"), Decimal("3.5"))
    assert line.reasons == ["manual_entry"]
    again = batch(session, items, "imp-1")
    assert again.items[0].replayed is True


def test_import_again_replaces_order_entry_keeping_other_fields(session: Session) -> None:
    """已有订单录入再导入：旧录入撤销（被新录入替换），新录入沿用旧的采购价、用这次的头程。"""
    prepare_with_purchase_order(session)
    first = batch(session, [order_item(base.ORDER, purchase="4.7")], "imp-1")
    second = batch(session, [order_item(base.ORDER, head="3.6")], "imp-2")
    assert second.succeeded == 1
    old = session.get(SettlementCostEntry, first.items[0].entry.id)
    new = session.get(SettlementCostEntry, second.items[0].entry.id)
    assert old is not None and new is not None
    assert (old.status, old.revoke_reason) == ("revoked", service.REPLACED_REASON)
    assert (new.purchase_cny, new.head_cny, new.replaces_entry_id) == (
        Decimal("4.7"),
        Decimal("3.6"),
        old.id,
    )
    line = base.current_lines(session)[0]
    assert (line.purchase_cny, line.head_cny) == (Decimal("4.7"), Decimal("3.6"))


def test_import_on_reviewed_order_fails_and_revoke_finds_order_lines(session: Session) -> None:
    """这一单有初审通过的行 → 这一条 REVIEWED_LOCKED，其他条不受影响；撤销订单录入能找到这一单的行
    （段的范围是发货单，按订单号找）。"""
    review = prepare_with_purchase_order(session)
    recorded = batch(session, [order_item(base.ORDER, purchase="4.7")], "imp-1")
    entry_id = recorded.items[0].entry.id
    passed = service.review_lines(
        session,
        ReviewRequest(review_ids=[review.id], stage="first", decision="pass"),
        actor="u1",
        actor_role="r1",
        request_id=None,
        idempotency_key="r-1",
    )
    assert passed.succeeded == 1, passed.items[0].message
    locked = batch(session, [order_item(base.ORDER, head="3.6")], "imp-2")
    assert locked.items[0].error_code == service.ERR_REVIEWED_LOCKED
    entry = session.get(SettlementCostEntry, entry_id)
    assert entry is not None
    revoked = service.revoke_cost_entry(
        session,
        entry_id,
        CostEntryRevoke(reason="录错", expected_version=entry.version),
        actor="u-cost",
        actor_role="cost",
        request_id=None,
        idempotency_key="rv-1",
    )
    assert (revoked.affected_lines, revoked.queued_periods) == (1, 1)
    assert base.current_lines(session)[0].purchase_cny == Decimal("3")


def test_export_has_cost_entry_actor_and_time(session: Session) -> None:
    """PR-B §10-4：导出「成本录入人」「成本录入时间（北京）」，取当前生效的订单录入。"""
    prepare_pending(session)
    content, _ = service.export_lines(session, filters=service.LineFilters())
    (before,) = read_xlsx(content)
    assert "成本录入人" not in before  # 没录过：空格子不写
    set_cost(session, "purchase", "4.7", "cell-1")
    content, _ = service.export_lines(session, filters=service.LineFilters())
    (row,) = read_xlsx(content)
    assert row["成本录入人"] == "u-cost"
    assert row["成本录入时间（北京）"]


def test_cell_cost_guard_covers_refund_lines_in_other_periods(session: Session) -> None:
    """Rocky 2026-12-11：成本格和批量同一套保护——这一单任一行（含后一期的退款行）已审核要先退回，
    任一行所在月已结账要先解锁。2026-12-12 起退款行不冲回成本，保护范围照旧按整单，不放宽。"""
    prepare_pending(session)
    later = base.seed_refund_period(session)
    calculator = OrderReviewCalculator(session, source_account_ref=base.ACCOUNT)
    calculator.recalc_period(STORE, later)
    refund_review = session.scalars(
        select(SettlementOrderReview).where(SettlementOrderReview.period_key == later)
    ).one()
    refund_review.review_status = "final_passed"
    session.flush()
    with pytest.raises(service.OrderReviewError) as locked:
        set_cost(session, "purchase", "4.7", "cell-1")
    assert (locked.value.status_code, locked.value.code) == (409, service.ERR_REVIEWED_LOCKED)
    batched = service.create_cost_entries(
        session,
        CostEntryBatchRequest(
            items=[
                CostEntryBatchItem(
                    store_id=STORE,
                    scope=CostEntryScope(msku=MSKU, platform_order_no=base.ORDER),
                    purchase_cny=Decimal("4.7"),
                )
            ],
            reason="导入",
        ),
        actor="u-cost",
        actor_role="cost",
        request_id=None,
        idempotency_key="imp-locked",
    )
    assert batched.items[0].error_code == service.ERR_REVIEWED_LOCKED

    refund_review.review_status = "pending"
    refund_line = next(line for line in base.current_lines(session) if line.period_key == later)
    session.add(
        SettlementMonthClose(
            store_id=STORE,
            bill_month=refund_line.bill_month,
            seq=1,
            action="close",
            actor_id="tester",
            actor_role="finance",
        )
    )
    session.flush()
    with pytest.raises(service.OrderReviewError) as closed:
        set_cost(session, "purchase", "4.7", "cell-2")
    assert (closed.value.status_code, closed.value.code) == (409, service.ERR_MONTH_CLOSED)


def test_cost_history_lists_every_change_newest_first(session: Session) -> None:
    """Rocky 2026-12-11：页面要看完整修改历史，不只最后一次——改了两次，两条都在，旧的标被替换。"""
    prepare_pending(session)
    first = set_cost(session, "purchase", "4.7", "cell-1")
    second = set_cost(session, "head", "3.6", "cell-2", expected=first.entry.id)
    # 同一事务里三连改：三条录入时间相同，按替换链深度排（审核AI P3-1）
    third = set_cost(session, "purchase", "4.8", "cell-3", expected=second.entry.id)
    line = base.current_lines(session)[0]
    history = service.line_cost_history(session, line.line_key).items
    assert [h.id for h in history][1:] == [second.entry.id, first.entry.id]
    assert history[0].id == third.entry.id
    history = history[1:]
    assert (history[0].field, history[0].replaces_entry_id) == ("head", first.entry.id)
    assert (history[1].status, history[1].revoke_reason) == ("revoked", service.REPLACED_REASON)
    assert history[1].before["purchase_cny"] == "3.0000"


def test_super_admin_can_finish_own_order_review(session: Session) -> None:
    row = prepare_pending(session)
    for stage, status in (("first", "first_passed"), ("final", "final_passed")):
        result = service.review_lines(
            session,
            ReviewRequest(review_ids=[row.id], stage=stage, decision="pass"),
            actor="17",
            actor_role=stage,
            request_id=None,
            allow_same_reviewer=True,
        )
        assert result.items[0].review_status == status
    assert row.first_reviewed_by == row.final_reviewed_by == "17"


def test_fixed_value_averages_are_scoped_read_only_and_weighted(session: Session) -> None:
    review = prepare_pending(session)
    target = base.current_lines(session)[0]
    target.quantity = Decimal(2)
    target.posted_date = date(2027, 1, 15)
    target.cost_sources = [{"kind": "fixed_value", "quantity": "2"}]
    target.purchase_cny = target.head_cny = None
    session.flush()

    def sample(day: date, qty: int, price: int, status: str = "auto") -> SettlementOrderLine:
        key = str(uuid4())
        for original in (target, review):
            data = {col.name: getattr(original, col.name) for col in original.__table__.columns}
            data.update(id=uuid4(), line_key=key)
            if original is target:
                data.update(
                    posted_date=day,
                    quantity=Decimal(qty),
                    purchase_cny=Decimal(price),
                    head_cny=Decimal(0),
                    commission_usd=Decimal(0),
                    wfs_fulfillment_fee_usd=Decimal(-qty),
                    cost_sources=[{"kind": "shipment"}],
                    transaction_types=[],
                )
                item = SettlementOrderLine(**data)
                session.add(item)
            else:
                data.update(review_status=status, calc_version=2)
                session.add(SettlementOrderReview(**data))
        return item

    first = sample(date(2026, 10, 1), 1, 10)
    first.transaction_types = ["Sale|Sale|Commission on Product"]
    last = sample(date(2026, 12, 31), 3, 60, "final_passed")
    last.head_cny = Decimal(9)
    last.commission_usd = Decimal(-6)
    sample(date(2026, 9, 30), 1, 500)
    sample(date(2027, 1, 1), 1, 500)
    sample(first.posted_date, 1, 500, "pending")
    sample(first.posted_date, 1, 500).store_id = "other"
    sample(first.posted_date, 1, 500).msku = "other"
    seller_sample = sample(first.posted_date, 1, 500)
    seller_sample.fulfillment_type = "seller"
    sample(first.posted_date, 1, 500).line_kind = "refund"
    sample(first.posted_date, 1, 500).cost_sources = [
        {"kind": "entry", "source_kind": "fixed_value"}
    ]
    session.flush()

    def get_row():
        rows, _ = service.list_lines(
            session, filters=service.LineFilters(statuses=["pending"]), page=1, page_size=50
        )
        return next(r for r in rows if r.id == target.id)

    second = sample(date(2027, 1, 20), 2, 0, "pending")
    second.cost_sources = target.cost_sources
    second.purchase_cny = None
    session.flush()
    history_queries = []

    def count_history(_conn, _cursor, sql, *_args):
        if "windows.msku" in sql:
            history_queries.append(sql)

    connection = session.connection()
    event.listen(connection, "before_cursor_execute", count_history)
    try:
        row = get_row()
    finally:
        event.remove(connection, "before_cursor_execute", count_history)
    assert len(history_queries) == 1
    assert row.purchase is None and row.review_status == "pending"
    assert Decimal(row.commission.amount) == target.commission_usd
    suggestion = row.fixed_value_suggestion
    assert suggestion and suggestion.start == date(2026, 10, 1)
    amounts = suggestion.amounts
    assert amounts["purchase"].unit.amount == "17.5000"
    assert amounts["purchase"].total.amount == "35.0000"
    assert amounts["head"].unit.amount == "3.0000"
    assert amounts["commission"].total.amount == "-3.0000"
    assert amounts["wfs_fulfillment_fee"].total.amount == "-2.0000"
    assert "last_leg" not in amounts
    target.cost_sources = [
        {"kind": "fixed_value", "quantity": "1"},
        {"kind": "shipment", "quantity": "1"},
    ]
    session.flush()
    mixed = get_row().fixed_value_suggestion.amounts["purchase"]
    assert mixed.total.amount == "17.5000" and not mixed.can_prefill
    target.fulfillment_type = "seller"
    target.cost_sources = [{"kind": "entry", "source_kind": "fixed_value", "quantity": "2"}]
    target.purchase_cny = Decimal("123")
    target.last_leg_cny = None
    session.flush()
    seller = get_row().fixed_value_suggestion.amounts
    assert "purchase" not in seller and "wfs_fulfillment_fee" not in seller
    assert seller["last_leg"].unit is None and seller["last_leg"].reason
    seller_sample.last_leg_cny = Decimal("2.75")
    session.flush()
    leg = get_row().fixed_value_suggestion.amounts["last_leg"]
    assert leg.can_prefill and leg.total.amount == "5.5000"
    target.frozen_at = datetime.now(UTC)
    session.flush()
    assert get_row().fixed_value_suggestion is None
    target.frozen_at = None
    session.add(
        SettlementMonthClose(
            store_id=STORE,
            bill_month=target.bill_month,
            seq=1,
            action="close",
            actor_id="tester",
            actor_role="finance",
        )
    )
    session.flush()
    assert get_row().fixed_value_suggestion is None


def test_missing_reference_is_read_only_and_only_for_missing(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.settlement_profit.order_review import missing_reference as ref

    review = prepare_pending(session)
    line = base.current_lines(session)[0]
    line.purchase_cny = line.head_cny = None
    line.quantity = Decimal(1)
    line.fulfillment_type = "wfs"
    line.cost_sources = [{"kind": "missing", "quantity": "1"}]
    session.flush()
    assert ref.history_lookup(session, line) is None
    called = []

    def fallback(row: SettlementOrderLine) -> ref.CostReference:
        called.append(row.id)
        return ref.CostReference(
            source="order",
            purchase=ref.money(Decimal("7"), "CNY"),
            head=ref.money(Decimal("2"), "CNY"),
        )

    monkeypatch.setattr(ref, "order_lookup", fallback)
    assert ref.lookup(session, line.id).source == "order"
    assert called == [line.id]
    assert not session.dirty and line.purchase_cny is None and line.head_cny is None
    monkeypatch.setattr(
        ref,
        "history_lookup",
        lambda *_: ref.CostReference(source="history", head=ref.money(Decimal("3"), "CNY")),
    )
    assert ref.lookup(session, line.id).source == "history"
    for kind in ("fixed_value", "shipment", "last_received", "entry", "outbound"):
        line.cost_sources = [{"kind": kind}, {"kind": "missing"}]
        session.flush()
        assert ref.lookup(session, line.id).source == "none"
    line.cost_sources = [{"kind": "entry", "source_kind": "missing"}]
    line.purchase_cny = Decimal("9")
    session.flush()
    assert ref.lookup(session, line.id).source == "history"
    review.review_status = "first_passed"
    session.flush()
    assert ref.lookup(session, line.id).source == "none"
    assert called == [line.id]
