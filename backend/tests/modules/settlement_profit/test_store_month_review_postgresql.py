"""结算利润 SP-2：店铺级审核、指定商品 / 备注调整（真库，导师回复 44）。

没配测试库就跳过。数据沿用 SP-1 计算用例的合成店：返还、调拨费（待审）、
另加一笔没有报表的仓储费（分不出 → 待指定）和第二个商品 222（指定的目标）。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.settlement_profit.models import (
    SettlementMonthClose,
    SettlementOrderAdjustment,
    SettlementReconcileStorePeriod,
    SettlementReviewAction,
    SettlementStoreMonthItem,
)
from app.modules.settlement_profit.store_month import review
from app.modules.settlement_profit.store_month.calc import recalc_store_month
from app.modules.settlement_profit.store_month.review_schemas import (
    AdjustmentCreate,
    AdjustmentRevoke,
    ReviewRequest,
)
from app.modules.settlement_profit.store_month.service import StoreMonthError
from app.modules.walmart_bills.models import WalmartBillLine
from tests.modules.settlement_profit.test_store_month_calc_postgresql import (
    ACCOUNT,
    MONTH,
    NOW,
    P1,
    P1_DATE,
    STORE,
    rows,
    seed_line,
    seed_month,
)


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


def _bill(session, suffix: str, ttype: str, desc: str, atype: str, amount: str, order=None):
    session.add(
        WalmartBillLine(
            source_account_ref=ACCOUNT,
            store_id=STORE,
            line_key=f"{P1}-{suffix}",
            lx_line_id=f"{P1}{suffix}",
            report_key=P1,
            report_date=P1_DATE,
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
            row_hash=f"h{P1}{suffix}",
            first_seen_at=NOW,
            last_seen_at=NOW,
        )
    )


def seed(session) -> None:
    seed_month(session)
    # 没有仓储费报表 → 分不出 → 待指定；第二个商品 222 的一单（指定的目标）
    _bill(session, "storage", "Adjustment", "WFS StorageFee", "Fee/Reimbursement", "-6.00")
    _bill(session, "o3a", "Sale", "Purchase", "Product Price", "5.00", "O3")
    _bill(session, "o3b", "Sale", "Purchase", "Commission on Product", "-0.75", "O3")
    seed_line(session, P1, "O3", "222", "5", "-0.75")
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)


def item(session, kind: str) -> SettlementStoreMonthItem:
    session.expire_all()
    return session.scalars(
        select(SettlementStoreMonthItem).where(
            SettlementStoreMonthItem.store_id == STORE,
            SettlementStoreMonthItem.source_kind == kind,
        )
    ).one()


def do_review(session, target, ids, stage, decision, actor, key, comment=None):
    return review.review(
        session,
        target,
        ReviewRequest(ids=ids, stage=stage, decision=decision, comment=comment),
        actor=actor,
        actor_role="t",
        request_id="r",
        idempotency_key=key,
    )


def reconcile_status(session) -> str:
    session.expire_all()
    rec = SettlementReconcileStorePeriod
    return session.scalars(
        select(rec.status).where(rec.store_id == STORE, rec.period_key == P1)
    ).one()


def test_which_items_need_review_after_a_recalc(session):
    seed(session)
    assert item(session, "discount_back").review_status == "pending"
    assert item(session, "transfer_fee").review_status == "pending"
    pending = item(session, "unassigned_bill")
    assert pending.review_status == "auto" and pending.assign_status == "pending"
    data = review.list_store_items(session, bill_month=MONTH, store_ids=[STORE])
    kinds = {r.source_kind: r.needs_review for r in data.items}
    assert kinds["discount_back"] is True and kinds["unassigned_bill"] is False


def test_first_then_final_by_someone_else_with_revert_and_reject(session):
    seed(session)
    target = item(session, "discount_back").id
    first = do_review(session, "store_item", [target], "first", "pass", "u1", "k1")
    assert first.items[0].ok and first.items[0].review_status == "first_passed"
    same = do_review(session, "store_item", [target], "final", "pass", "u1", "k2")
    assert same.items[0].error_code == review.ERR_SAME_REVIEWER
    final = do_review(session, "store_item", [target], "final", "pass", "u2", "k3")
    assert final.items[0].review_status == "final_passed"
    early = do_review(session, "store_item", [target], "first", "revert", "u1", "k4")
    assert early.items[0].error_code == review.ERR_STAGE_ORDER  # 先撤销终审再撤销初审
    back = do_review(session, "store_item", [target], "final", "revert", "u2", "k5")
    assert back.items[0].review_status == "first_passed"
    with pytest.raises(StoreMonthError) as no_reason:
        do_review(session, "store_item", [target], "final", "reject", "u2", "k6")
    assert no_reason.value.code == review.ERR_VALIDATION
    rejected = do_review(session, "store_item", [target], "final", "reject", "u2", "k7", "金额不对")
    assert rejected.items[0].review_status == "rejected"
    actions = session.scalar(select(func.count()).where(SettlementReviewAction.target_id == target))
    assert actions == 4  # 初审、终审、撤销终审、退回；失败的不记
    auto = do_review(
        session, "store_item", [item(session, "unassigned_bill").id], "first", "pass", "u1", "k8"
    )
    assert auto.items[0].error_code == review.ERR_NOT_REVIEWABLE


def test_review_replays_same_key_and_refuses_reuse_and_closed_month(session):
    seed(session)
    target = item(session, "transfer_fee").id
    first = do_review(session, "store_item", [target], "first", "pass", "u1", "same")
    again = do_review(session, "store_item", [target], "first", "pass", "u1", "same")
    assert again == first
    assert (
        session.scalar(select(func.count()).where(SettlementReviewAction.target_id == target)) == 1
    )
    with pytest.raises(StoreMonthError) as reused:
        do_review(session, "store_item", [target], "first", "revert", "u1", "same")
    assert reused.value.code == review.ERR_IDEMPOTENCY_REUSED
    session.add(
        SettlementMonthClose(
            store_id=STORE, bill_month=MONTH, seq=1, action="close", actor_id="t", actor_role="t"
        )
    )
    session.flush()
    closed = do_review(session, "store_item", [target], "final", "pass", "u2", "k-closed")
    assert closed.items[0].error_code == review.ERR_MONTH_CLOSED


def assign(session, target_item: str, key: str, version: int | None = None):
    pending = item(session, "unassigned_bill")
    return review.create_adjustment(
        session,
        AdjustmentCreate(
            store_item_id=pending.id,
            kind="assign_item",
            target_item_id=target_item,
            reason="仓储报表缺这一期，按运营说的商品",
            expected_version=version or pending.version,
        ),
        actor="u1",
        actor_role="t",
        request_id="r",
        idempotency_key=key,
    )


def test_assign_item_recalculates_reconciles_and_revoke_puts_it_back(session):
    seed(session)
    assert reconcile_status(session) == "unassigned_pending"
    with pytest.raises(StoreMonthError) as unknown:
        assign(session, "999", "a-unknown")
    assert unknown.value.code == review.ERR_TARGET_UNKNOWN
    with pytest.raises(StoreMonthError) as stale:
        assign(session, "222", "a-stale", version=99)
    assert stale.value.code == review.ERR_STALE_VERSION
    done = assign(session, "222", "a-1")
    assert done.recalc_status == "calculated" and done.adjustment.review_status == "pending_first"
    assert reconcile_status(session) == "ok"
    moved = item(session, "unassigned_bill")
    assert moved.assign_status == "assigned"
    assert {k: Decimal(v) for k, v in moved.allocation.items()} == {"222": Decimal("-6.00")}
    by_item = {r.item_id: r for r in rows(session)}
    assert by_item["222"].storage_fee_usd == Decimal("-6.00")
    replay = assign(session, "222", "a-1")
    assert replay.replayed is True and replay.adjustment.id == done.adjustment.id
    with pytest.raises(StoreMonthError) as twice:
        assign(session, "222", "a-2")
    assert twice.value.code == review.ERR_ADJUSTMENT_EXISTS
    # 调整本身走初审 / 终审
    first = do_review(session, "adjustment", [done.adjustment.id], "first", "pass", "u2", "ra-1")
    assert first.items[0].review_status == "first_passed"
    final = do_review(session, "adjustment", [done.adjustment.id], "final", "pass", "u3", "ra-2")
    assert final.items[0].review_status == "final_passed"
    revoked = review.revoke_adjustment(
        session,
        done.adjustment.id,
        AdjustmentRevoke(reason="指错了", expected_version=final.items[0].version),
        actor="u1",
        actor_role="t",
        request_id="r",
    )
    assert revoked.adjustment.status == "revoked" and revoked.adjustment.review_status == "revoked"
    assert reconcile_status(session) == "unassigned_pending"
    assert item(session, "unassigned_bill").assign_status == "pending"
    again = review.revoke_adjustment(
        session,
        done.adjustment.id,
        AdjustmentRevoke(reason="指错了", expected_version=1),
        actor="u1",
        actor_role="t",
        request_id="r",
    )
    assert again.replayed is True
    listed = review.list_adjustments(session, bill_month=MONTH, store_ids=[STORE])
    assert [a.status for a in listed.items] == ["revoked"]


def test_only_pending_allocated_items_can_be_assigned_and_by_sales_only_for_price_missing(session):
    seed(session)
    discount = item(session, "discount_back")
    with pytest.raises(StoreMonthError) as not_assignable:
        review.create_adjustment(
            session,
            AdjustmentCreate(
                store_item_id=discount.id,
                kind="assign_item",
                target_item_id="222",
                reason="x",
                expected_version=discount.version,
            ),
            actor="u1",
            actor_role="t",
            request_id="r",
            idempotency_key="n-1",
        )
    assert not_assignable.value.code == review.ERR_NOT_ASSIGNABLE
    pending = item(session, "unassigned_bill")  # 仓储费的待指定，不是评价加速器
    with pytest.raises(StoreMonthError) as wrong_note:
        review.create_adjustment(
            session,
            AdjustmentCreate(
                store_item_id=pending.id,
                kind="note",
                action="sales_weight",
                reason="x",
                expected_version=pending.version,
            ),
            actor="u1",
            actor_role="t",
            request_id="r",
            idempotency_key="n-2",
        )
    assert wrong_note.value.code == review.ERR_NOT_ASSIGNABLE
    plain = review.create_adjustment(
        session,
        AdjustmentCreate(
            store_item_id=discount.id,
            kind="note",
            note="和沃尔玛确认过",
            reason="备注",
            expected_version=discount.version,
        ),
        actor="u1",
        actor_role="t",
        request_id="r",
        idempotency_key="n-3",
    )
    assert plain.adjustment.kind == "note" and plain.recalc_status in {"calculated", "unchanged"}


def test_a_reviewed_item_whose_amount_changes_goes_back_to_pending(session):
    seed(session)
    target = item(session, "discount_back").id
    do_review(session, "store_item", [target], "first", "pass", "u1", "c-1")
    session.execute(
        WalmartBillLine.__table__.update()
        .where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.transaction_description == "WFS DiscountAdjustment",
        )
        .values(amount=Decimal("2.50"))
    )
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    changed = item(session, "discount_back")
    assert changed.review_status == "pending" and "changed_after_review" in changed.reasons


def _assign_and_get(session, key: str):
    done = assign(session, "222", key)
    assert reconcile_status(session) == "ok"
    return done


def test_rejecting_an_adjustment_revokes_it_and_recalculates_at_either_stage(session):
    """方案 §4 状态表（审核 P1-1）：驳回 = 立即失效、当场重算；
    失效后可以对同一笔再建新调整（审核 P3）。"""
    seed(session)
    first = _assign_and_get(session, "j-1")
    rejected = do_review(
        session, "adjustment", [first.adjustment.id], "first", "reject", "u2", "jr-1", "指错商品"
    )
    assert rejected.items[0].ok and rejected.items[0].review_status == "rejected"
    session.expire_all()
    row = session.get(SettlementOrderAdjustment, first.adjustment.id)
    assert (row.status, row.revoked_by, row.revoke_reason) == ("revoked", "u2", "指错商品")
    assert reconcile_status(session) == "unassigned_pending"
    assert item(session, "unassigned_bill").assign_status == "pending"
    again = do_review(session, "adjustment", [first.adjustment.id], "first", "pass", "u2", "jr-2")
    assert again.items[0].error_code == review.ERR_ALREADY_REVOKED
    # 失效后再指定一次（新调整、新 key）
    second = _assign_and_get(session, "j-2")
    do_review(session, "adjustment", [second.adjustment.id], "first", "pass", "u2", "jr-3")
    do_review(session, "adjustment", [second.adjustment.id], "final", "pass", "u3", "jr-4")
    late = do_review(
        session, "adjustment", [second.adjustment.id], "final", "reject", "u3", "jr-5", "领导不同意"
    )
    assert late.items[0].review_status == "rejected"
    assert reconcile_status(session) == "unassigned_pending"


def test_revoking_a_reviewed_adjustment_keeps_the_trail_but_it_no_longer_counts(session):
    """方案 §4（审核 P1-1 b）：撤销已初审的调整，review_status = revoked，初审动作留痕；
    再审 → ALREADY_REVOKED。"""
    seed(session)
    done = _assign_and_get(session, "v-1")
    first = do_review(session, "adjustment", [done.adjustment.id], "first", "pass", "u2", "vr-1")
    revoked = review.revoke_adjustment(
        session,
        done.adjustment.id,
        AdjustmentRevoke(reason="不用指了", expected_version=first.items[0].version),
        actor="u1",
        actor_role="t",
        request_id="r",
    )
    assert revoked.adjustment.review_status == "revoked"
    trail = session.scalar(
        select(func.count()).where(SettlementReviewAction.target_id == done.adjustment.id)
    )
    assert trail == 1
    final = do_review(session, "adjustment", [done.adjustment.id], "final", "pass", "u3", "vr-2")
    assert final.items[0].error_code == review.ERR_ALREADY_REVOKED


def test_sp1_pending_storage_rows_turn_auto_even_when_the_amount_did_not_change(session):
    """方案用例 21（审核 P2-1）：「是否要审」进 hash，SP-1 写入的 pending 行金额不变也翻成 auto。"""
    from app.modules.settlement_profit.store_month.calc import content_hash

    seed(session)
    row = item(session, "unassigned_bill")
    values = {
        "period_key": row.period_key,
        "transaction_type": row.transaction_type,
        "amount_usd": row.amount_usd,
        "amount_cny": row.amount_cny,
        "fx_rate": row.fx_rate,
        "fx_status": row.fx_status,
        "allocation_method": row.allocation_method,
        "allocation": row.allocation,
        "notes": row.notes,
    }
    # 造 SP-1 时的样子：pending、hash 里没有「是否要审」
    row.review_status = "pending"
    row.content_hash = content_hash(
        {**values, "reasons": row.reasons, "assign_status": row.assign_status}
    )
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert item(session, "unassigned_bill").review_status == "auto"


def test_an_assignment_then_two_recalcs_is_unchanged_the_second_time(session):
    """方案用例 23：调整进了计算输入，连着重算不会反复写版本。"""
    seed(session)
    _assign_and_get(session, "u-1")
    version = item(session, "unassigned_bill").version
    first = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    second = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert first.status == "unchanged" and second.status == "unchanged"
    assert item(session, "unassigned_bill").version == version


def test_a_new_calc_version_rewrites_calculated_months(session, monkeypatch):
    """方案用例 24：CALC_VERSION 升级后重算，已算月份全部重写。"""
    from app.modules.settlement_profit.store_month import calc as calc_module

    seed(session)
    assert (
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW).status == "unchanged"
    )
    monkeypatch.setattr(calc_module, "CALC_VERSION", "2099-01-01.1")
    redo = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert redo.status == "calculated" and redo.items_written >= 1


def test_a_held_lock_makes_adjustments_busy_and_leaves_no_active_row(session, monkeypatch):
    """方案用例 22（审核 P2-4）：同一店铺月的锁在别人手里（层一重算 / 另一次调整）时，
    调整 409 BUSY，库里没有多出生效中的调整。

    测试库整段在一个外层事务里，seed 时的重算已经拿着这把事务级锁，另开连接会互相等；
    所以这里模拟「拿不到锁」。"""
    seed(session)
    monkeypatch.setattr(review, "try_lock", lambda *args: False)
    with pytest.raises(StoreMonthError) as busy:
        assign(session, "222", "b-1")
    assert busy.value.code == "STORE_MONTH_RECALC_BUSY"
    active = session.scalar(
        select(func.count()).where(
            SettlementOrderAdjustment.store_id == STORE,
            SettlementOrderAdjustment.status == "active",
        )
    )
    assert active == 0


def test_closed_month_refuses_adjustments_and_big_batches_need_confirmation(session):
    """方案用例 7（结账行直接造，结账在 SP-4）与用例 5（≥ 20 行要 confirm_token）。"""
    from uuid import uuid4

    seed(session)
    with pytest.raises(StoreMonthError) as big:
        do_review(session, "store_item", [uuid4() for _ in range(20)], "first", "pass", "u1", "big")
    assert big.value.code == review.ERR_CONFIRM_REQUIRED
    session.add(
        SettlementMonthClose(
            store_id=STORE, bill_month=MONTH, seq=1, action="close", actor_id="t", actor_role="t"
        )
    )
    session.flush()
    with pytest.raises(StoreMonthError) as closed:
        assign(session, "222", "closed-1")
    assert closed.value.code == review.ERR_MONTH_CLOSED


def test_a_key_used_by_order_review_is_refused_here(session):
    """方案用例 6 末条：订单审核用过的 key（同一操作人）在店铺级审核里 → 409。

    请求摘要含板块标记，两边的摘要不会相同。"""
    from app.modules.settlement_profit.models import SettlementReviewRequest

    seed(session)
    session.add(
        SettlementReviewRequest(
            actor_id="u1", idempotency_key="shared", request_hash="0" * 64, response={}
        )
    )
    session.flush()
    with pytest.raises(StoreMonthError) as reused:
        do_review(
            session,
            "store_item",
            [item(session, "transfer_fee").id],
            "first",
            "pass",
            "u1",
            "shared",
        )
    assert reused.value.code == review.ERR_IDEMPOTENCY_REUSED
    assert (
        session.scalar(
            select(func.count()).where(
                SettlementReviewAction.target_id == item(session, "transfer_fee").id
            )
        )
        == 0
    )


def test_revoking_again_with_another_reason_or_person_is_refused(session):
    """方案用例 11 末条：同人同原因再撤是回放（上面的用例）；换原因或换人 → 409 ALREADY_REVOKED。"""
    seed(session)
    done = assign(session, "222", "rv-1")
    review.revoke_adjustment(
        session,
        done.adjustment.id,
        AdjustmentRevoke(reason="指错了", expected_version=done.adjustment.version),
        actor="u1",
        actor_role="t",
        request_id="r",
    )
    for actor, reason in (("u1", "换个原因"), ("u2", "指错了")):
        with pytest.raises(StoreMonthError) as refused:
            review.revoke_adjustment(
                session,
                done.adjustment.id,
                AdjustmentRevoke(reason=reason, expected_version=2),
                actor=actor,
                actor_role="t",
                request_id="r",
            )
        assert refused.value.code == review.ERR_ALREADY_REVOKED


def test_revoking_in_a_closed_month_is_refused(session):
    """方案用例 7：已结账月撤销调整 → MONTH_CLOSED，调整仍生效。"""
    seed(session)
    done = assign(session, "222", "cl-1")
    session.add(
        SettlementMonthClose(
            store_id=STORE, bill_month=MONTH, seq=1, action="close", actor_id="t", actor_role="t"
        )
    )
    session.flush()
    with pytest.raises(StoreMonthError) as closed:
        review.revoke_adjustment(
            session,
            done.adjustment.id,
            AdjustmentRevoke(reason="指错了", expected_version=done.adjustment.version),
            actor="u1",
            actor_role="t",
            request_id="r",
        )
    assert closed.value.code == review.ERR_MONTH_CLOSED
    session.expire_all()
    assert session.get(SettlementOrderAdjustment, done.adjustment.id).status == "active"


def test_a_recalc_timeout_is_503_and_leaves_no_adjustment(session, monkeypatch):
    """方案用例 17 后半：重算超时（PostgreSQL 57014）→ 503 RECALC_TIMEOUT，整次回滚，不留下调整。"""
    from sqlalchemy.exc import OperationalError

    class _Cancelled(Exception):
        sqlstate = "57014"

    seed(session)

    def _timeout(*args):
        raise OperationalError("SELECT 1", {}, _Cancelled())

    monkeypatch.setattr(review, "_recalc_after_change", _timeout)
    with pytest.raises(StoreMonthError) as slow:
        assign(session, "222", "to-1")
    assert slow.value.status_code == 503 and slow.value.code == review.ERR_TIMEOUT
    active = session.scalar(
        select(func.count()).where(
            SettlementOrderAdjustment.store_id == STORE,
            SettlementOrderAdjustment.status == "active",
        )
    )
    assert active == 0


def test_the_database_index_backs_up_adjustment_exists(session, monkeypatch):
    """应用层的「已有生效中的调整」检查漏掉时（例如以后新加的写入口），数据库部分唯一索引兜底，
    翻成 409 ADJUSTMENT_EXISTS，不冒 500。"""
    seed(session)
    assign(session, "222", "db-1")
    monkeypatch.setattr(review, "_active_adjustment_ids", lambda *args: {})
    with pytest.raises(StoreMonthError) as twice:
        assign(session, "222", "db-2")
    assert twice.value.status_code == 409 and twice.value.code == review.ERR_ADJUSTMENT_EXISTS
    active = session.scalar(
        select(func.count()).where(
            SettlementOrderAdjustment.store_id == STORE,
            SettlementOrderAdjustment.status == "active",
        )
    )
    assert active == 1
