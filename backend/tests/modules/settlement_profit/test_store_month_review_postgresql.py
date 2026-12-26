"""结算利润 SP-2：店铺级审核、指定商品 / 备注调整（真库，导师回复 44）。

没配测试库就跳过。数据沿用 SP-1 计算用例的合成店：返还、调拨费（待审）、
另加一笔没有报表的仓储费（分不出 → 待指定）和第二个商品 222（指定的目标）。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, delete, func, select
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
from app.modules.settlement_profit.store_month.calc import CHANGED_AFTER_REVIEW, recalc_store_month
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


def current_versions(session, target, ids) -> dict:
    model = SettlementStoreMonthItem if target == "store_item" else SettlementOrderAdjustment
    session.expire_all()
    return dict(session.execute(select(model.id, model.version).where(model.id.in_(ids))).all())


def do_review(session, target, ids, stage, decision, actor, key, comment=None, versions=None):
    """审核；不传 versions 就用库里当前版本（等于「刚刷新的列表」）。"""
    known = current_versions(session, target, ids)
    versions = {**known, **(versions or {})}
    return review.review(
        session,
        target,
        ReviewRequest(
            items=[{"id": i, "expected_version": versions.get(i, 1)} for i in ids],
            stage=stage,
            decision=decision,
            comment=comment,
        ),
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
    seen = {target: item(session, "transfer_fee").version}  # 列表里看到的版本
    first = do_review(session, "store_item", [target], "first", "pass", "u1", "same", versions=seen)
    again = do_review(session, "store_item", [target], "first", "pass", "u1", "same", versions=seen)
    assert again == first
    # 同一个请求编号、同一批、换了版本：算另一个请求（终审 P1 用例 3）
    with pytest.raises(StoreMonthError) as other_version:
        do_review(
            session,
            "store_item",
            [target],
            "first",
            "pass",
            "u1",
            "same",
            versions={target: seen[target] + 1},
        )
    assert other_version.value.code == review.ERR_IDEMPOTENCY_REUSED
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


# ---------------------------------------------------------------- 终审 P1：审核逐行带版本


def _actions(session, target_id) -> int:
    return session.scalar(select(func.count()).where(SettlementReviewAction.target_id == target_id))


def test_a_stale_version_fails_only_that_row_and_records_nothing(session):
    """用例 1：A 读到旧版本，后台已经变了；A 用旧版本审 → 这一行 STALE_VERSION，状态、版本不动、
    没有审核动作；同批另一行照常通过。"""
    seed(session)
    stale = item(session, "discount_back")
    fresh = item(session, "transfer_fee")
    seen = {stale.id: stale.version, fresh.id: fresh.version}
    stale.version += 1  # 后台改了（重算或别人审过）
    session.flush()
    result = do_review(
        session, "store_item", [stale.id, fresh.id], "first", "pass", "u1", "sv-1", versions=seen
    )
    by_id = {row.id: row for row in result.items}
    assert by_id[stale.id].ok is False and by_id[stale.id].error_code == review.ERR_STALE_VERSION
    assert by_id[stale.id].message == "数据已变化，请刷新后再审"
    assert by_id[stale.id].review_status == "pending"
    assert by_id[stale.id].version == seen[stale.id] + 1
    assert by_id[fresh.id].ok is True and result.succeeded == 1 and result.failed == 1
    session.expire_all()
    assert item(session, "discount_back").review_status == "pending"
    assert item(session, "discount_back").version == seen[stale.id] + 1
    assert _actions(session, stale.id) == 0 and _actions(session, fresh.id) == 1


def test_a_recalc_that_changes_the_amount_bumps_versions_so_old_reviews_fail(session):
    """用例 2：重算改了金额 → 店铺级项目 version +1；
    调整对应的那一笔金额变了 → 生效中的调整 version 也 +1。按旧版本审都被拒。"""
    seed(session)
    discount = item(session, "discount_back")
    old_item_version = discount.version
    done = assign(session, "222", "rv-amount")
    old_adjustment_version = done.adjustment.version
    session.execute(
        WalmartBillLine.__table__.update()
        .where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.transaction_description.in_(
                ["WFS DiscountAdjustment", "WFS StorageFee"]
            ),
        )
        .values(amount=WalmartBillLine.amount * 2)
    )
    session.flush()
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    session.expire_all()
    assert item(session, "discount_back").version == old_item_version + 1
    adjusted = session.get(SettlementOrderAdjustment, done.adjustment.id)
    assert adjusted.version == old_adjustment_version + 1
    on_item = do_review(
        session,
        "store_item",
        [discount.id],
        "first",
        "pass",
        "u1",
        "rv-i",
        versions={discount.id: old_item_version},
    )
    on_adjustment = do_review(
        session,
        "adjustment",
        [adjusted.id],
        "first",
        "pass",
        "u2",
        "rv-a",
        versions={adjusted.id: old_adjustment_version},
    )
    assert on_item.items[0].error_code == review.ERR_STALE_VERSION
    assert on_adjustment.items[0].error_code == review.ERR_STALE_VERSION


def test_duplicate_rows_in_one_review_are_rejected():
    """用例 7：同一行出现两次 → 校验失败（接口层 422 VALIDATION_ERROR）。"""
    same = uuid4()
    with pytest.raises(ValidationError):
        ReviewRequest(
            items=[{"id": same, "expected_version": 1}, {"id": same, "expected_version": 2}],
            stage="first",
            decision="pass",
        )
    with pytest.raises(ValidationError):
        ReviewRequest(items=[{"id": same, "expected_version": 0}], stage="first", decision="pass")


# ---------------------------------------------------------------- 终审 P2：双人审核统一


def test_the_first_reviewer_cannot_reject_the_adjustment_at_the_final_stage(session, monkeypatch):
    """用例 4：A 初审通过调整 → A 终审驳回 → SAME_REVIEWER，调整仍生效、没有重算；
    B 终审驳回 → 成功、当场重算。"""
    seed(session)
    done = assign(session, "222", "tp-1")
    do_review(session, "adjustment", [done.adjustment.id], "first", "pass", "u1", "tp-f")
    calls: list[str] = []
    real_lock, real_recalc = review.try_lock, review._recalc_in_transaction
    monkeypatch.setattr(
        review, "try_lock", lambda *a, **k: calls.append("lock") or real_lock(*a, **k)
    )
    monkeypatch.setattr(
        review,
        "_recalc_in_transaction",
        lambda *a, **k: calls.append("recalc") or real_recalc(*a, **k),
    )
    refused = do_review(
        session,
        "adjustment",
        [done.adjustment.id],
        "final",
        "reject",
        "u1",
        "tp-r1",
        comment="不对",
    )
    assert refused.items[0].error_code == review.ERR_SAME_REVIEWER
    session.expire_all()
    still = session.get(SettlementOrderAdjustment, done.adjustment.id)
    assert (still.status, still.review_status) == ("active", "first_passed")
    # 审核会先拿店铺月锁（和重算互斥，终审第 4 轮 P2-01）；被拦下时没有重算
    assert "recalc" not in calls
    assert item(session, "unassigned_bill").assign_status == "assigned"
    ok = do_review(
        session,
        "adjustment",
        [done.adjustment.id],
        "final",
        "reject",
        "u2",
        "tp-r2",
        comment="不对",
    )
    assert ok.items[0].ok is True
    session.expire_all()
    gone = session.get(SettlementOrderAdjustment, done.adjustment.id)
    assert (gone.status, gone.review_status, gone.revoked_by) == ("revoked", "rejected", "u2")
    assert calls.count("recalc") == 1 and calls.index("lock") < calls.index("recalc")
    assert item(session, "unassigned_bill").assign_status == "pending"  # 当场重算回到待指定


def test_the_first_reviewer_cannot_reject_a_final_passed_adjustment(session):
    """用例 5：A 初审、B 终审通过的调整 → A 在终审道驳回 → SAME_REVIEWER。"""
    seed(session)
    done = assign(session, "222", "tp-5")
    do_review(session, "adjustment", [done.adjustment.id], "first", "pass", "u1", "tp5-f")
    do_review(session, "adjustment", [done.adjustment.id], "final", "pass", "u2", "tp5-p")
    refused = do_review(
        session,
        "adjustment",
        [done.adjustment.id],
        "final",
        "reject",
        "u1",
        "tp5-r",
        comment="不对",
    )
    assert refused.items[0].error_code == review.ERR_SAME_REVIEWER
    session.expire_all()
    assert session.get(SettlementOrderAdjustment, done.adjustment.id).status == "active"


def test_the_first_reviewer_cannot_send_back_a_store_item_at_the_final_stage(session):
    """用例 6：店铺级项目 A 初审通过 → A 终审退回 → SAME_REVIEWER；B 终审退回可以。"""
    seed(session)
    target = item(session, "discount_back").id
    do_review(session, "store_item", [target], "first", "pass", "u1", "tp6-f")
    refused = do_review(
        session, "store_item", [target], "final", "reject", "u1", "tp6-r1", comment="金额不对"
    )
    assert refused.items[0].error_code == review.ERR_SAME_REVIEWER
    assert item(session, "discount_back").review_status == "first_passed"
    ok = do_review(
        session, "store_item", [target], "final", "reject", "u2", "tp6-r2", comment="金额不对"
    )
    assert ok.items[0].ok is True and item(session, "discount_back").review_status == "rejected"


# ---------------------------------------------------------------- 终审第 3 轮：重算不清已审结果


def _final_pass(session, kind: str, key: str) -> None:
    target = item(session, kind).id
    do_review(session, "store_item", [target], "first", "pass", "u1", f"{key}-f")
    do_review(session, "store_item", [target], "final", "pass", "u2", f"{key}-p")
    assert item(session, kind).review_status == "final_passed"


def _recalc(session):
    return recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)


def test_a_new_calc_version_alone_keeps_final_review_and_version(session, monkeypatch):
    """第 3 轮用例 1：只换 CALC_VERSION、金额和分摊都不变 →
    仍 final_passed、没有「审核后数据有变」、version 不变、calc_version +1。"""
    from app.modules.settlement_profit.store_month import calc as calc_module

    seed(session)
    _final_pass(session, "discount_back", "cv")
    before = item(session, "discount_back")
    version, calc_version = before.version, before.calc_version
    monkeypatch.setattr(calc_module, "CALC_VERSION", "2099-01-01.1")
    assert _recalc(session).status == "calculated"
    after = item(session, "discount_back")
    assert after.review_status == "final_passed"
    assert CHANGED_AFTER_REVIEW not in after.reasons
    assert after.version == version and after.calc_version == calc_version + 1


def test_a_fx_change_shows_but_keeps_the_review(session):
    """第 3 轮用例 2：只变汇率状态（不是审核依据）→ 仍已审、页面值变了 version +1。"""
    from app.modules.fx_rates.models import LingxingFxRate

    seed(session)
    _final_pass(session, "discount_back", "fx")
    version = item(session, "discount_back").version
    session.execute(delete(LingxingFxRate).where(LingxingFxRate.source == "seed"))
    session.flush()
    _recalc(session)
    after = item(session, "discount_back")
    assert after.fx_status == "missing" and after.review_status == "final_passed"
    assert CHANGED_AFTER_REVIEW not in after.reasons and after.version == version + 1


def test_an_amount_change_sends_a_final_review_back(session):
    """第 3 轮用例 3：amount_usd 变 → 回到 pending、带「审核后数据有变」、version +1。"""
    seed(session)
    _final_pass(session, "discount_back", "amt")
    version = item(session, "discount_back").version
    session.execute(
        WalmartBillLine.__table__.update()
        .where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.transaction_description == "WFS DiscountAdjustment",
        )
        .values(amount=WalmartBillLine.amount * 2)
    )
    session.flush()
    _recalc(session)
    after = item(session, "discount_back")
    assert after.review_status == "pending" and CHANGED_AFTER_REVIEW in after.reasons
    assert after.version == version + 1


def test_an_allocation_change_with_the_same_amount_sends_it_back(session):
    """第 3 轮用例 4：金额不变、分到的商品比例变了
    （调拨费按件数分，222 多卖了一单）→ 回到 pending。"""
    seed(session)
    _final_pass(session, "transfer_fee", "alloc")
    before = item(session, "transfer_fee")
    amount, allocation = before.amount_usd, dict(before.allocation)
    _bill(session, "o4a", "Sale", "Purchase", "Product Price", "5.00", "O4")
    _bill(session, "o4b", "Sale", "Purchase", "Commission on Product", "-0.75", "O4")
    seed_line(session, P1, "O4", "222", "5", "-0.75")
    session.flush()
    _recalc(session)
    after = item(session, "transfer_fee")
    assert after.amount_usd == amount and dict(after.allocation) != allocation
    assert after.review_status == "pending" and CHANGED_AFTER_REVIEW in after.reasons


def test_an_old_row_without_a_review_hash_keeps_its_review(session):
    """第 3 轮用例 5：老行 review_hash 为空 + 已审 → 重算后补上指纹、审核状态和 version 不变。"""
    seed(session)
    _final_pass(session, "discount_back", "old")
    row = item(session, "discount_back")
    version = row.version
    row.review_hash = None
    session.flush()
    _recalc(session)
    after = item(session, "discount_back")
    assert after.review_hash is not None and len(after.review_hash) == 64
    assert after.review_status == "final_passed" and after.version == version


def test_items_that_leave_the_bill_keep_reviews_and_revoke_adjustments(session):
    """第 3 轮用例 6（含原 FU-8）：已审项目不在账单里了 → 行保留、带「不在账单里」、version +1、
    不算进店铺合计单列；没审过的照删；挂在被删项目上的生效中调整 → revoked / source_removed /
    system:recalc / 版本 +1；不在账单里的项目不能再调整。"""
    from app.modules.settlement_profit.store_month.calc import (
        NOT_IN_BILL,
        SOURCE_REMOVED,
        SOURCE_REMOVED_ACTOR,
    )
    from app.modules.settlement_profit.store_month.service import summary

    seed(session)
    _final_pass(session, "discount_back", "gone")
    kept_version = item(session, "discount_back").version
    done = assign(session, "222", "gone-a")
    adjustment_id, adjustment_version = done.adjustment.id, done.adjustment.version
    session.execute(
        WalmartBillLine.__table__.update()
        .where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.transaction_description.in_(
                ["WFS DiscountAdjustment", "WFS StorageFee"]
            ),
        )
        .values(delete_flag=1)
    )
    session.flush()
    _recalc(session)
    kept = item(session, "discount_back")
    assert NOT_IN_BILL in kept.reasons and kept.review_status == "final_passed"
    assert kept.version == kept_version + 1
    assert (
        session.scalar(
            select(func.count()).where(
                SettlementStoreMonthItem.store_id == STORE,
                SettlementStoreMonthItem.source_kind == "unassigned_bill",
            )
        )
        == 0
    )
    gone = session.get(SettlementOrderAdjustment, adjustment_id)
    assert (gone.status, gone.review_status) == ("revoked", "revoked")
    assert (gone.revoke_reason, gone.revoked_by) == (SOURCE_REMOVED, SOURCE_REMOVED_ACTOR)
    assert gone.version == adjustment_version + 1
    data = summary(session, bill_month=MONTH, store_ids=[STORE], page=1, page_size=50)
    assert "discount_back" not in {column.kind for column in data.store_columns}
    with pytest.raises(StoreMonthError) as refused:
        review.create_adjustment(
            session,
            AdjustmentCreate(
                store_item_id=kept.id,
                kind="note",
                note="看一下",
                reason="核对",
                expected_version=kept.version,
            ),
            actor="u1",
            actor_role="t",
            request_id="r",
            idempotency_key="gone-n",
        )
    assert refused.value.code == review.ERR_NOT_ASSIGNABLE
    # 再算一次：已标记的行不再加版本
    _recalc(session)
    assert item(session, "discount_back").version == kept_version + 1


def test_recalculating_a_month_twice_changes_no_review_state(session, monkeypatch):
    """第 3 轮用例 7：整月连续重算两次 → 第二次没有任何行改审核状态、没有 version 变化。"""
    from app.modules.settlement_profit.store_month import calc as calc_module

    seed(session)
    _final_pass(session, "discount_back", "twice-d")
    _final_pass(session, "transfer_fee", "twice-t")
    monkeypatch.setattr(calc_module, "CALC_VERSION", "2099-01-01.1")

    def snapshot():
        session.expire_all()
        return {
            row.source_kind: (row.review_status, row.version, tuple(row.reasons))
            for row in session.scalars(
                select(SettlementStoreMonthItem).where(SettlementStoreMonthItem.store_id == STORE)
            )
        }

    _recalc(session)
    first = snapshot()
    assert _recalc(session).status == "unchanged"
    assert snapshot() == first
    assert (
        first["discount_back"][0] == "final_passed" and first["transfer_fee"][0] == "final_passed"
    )


# ---------------------------------------------------------------- 终审第 4 轮


def _seed_ra(session, item_id: str = "111") -> None:
    """评价加速器 -8，报名商品 item_id 当期新增 3 条评论但取不到售价 → 缺售价、待指定。"""
    from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot

    _bill(session, "ra", "Adjustment", "Review Accelerator", "Fee/Reimbursement", "-8.00")
    session.add(
        ReviewAcceleratorSnapshot(
            source_account_ref="primary",
            store_id=STORE,
            snapshot_date=date(2026, 10, 10),
            item_id=item_id,
            reviews_collected=3,
            date_range="7DAYS",
            synced_at=NOW,
            row_hash=f"ra-{item_id}",
            raw_row={},
        )
    )
    session.flush()
    _recalc(session)


def _ra_row(session):
    session.expire_all()
    return session.scalars(
        select(SettlementStoreMonthItem).where(
            SettlementStoreMonthItem.store_id == STORE,
            SettlementStoreMonthItem.source_ref.like("%:review_accelerator"),
        )
    ).one()


def _confirm_by_sales(session, key: str):
    pending = _ra_row(session)
    assert pending.source_kind == "unassigned_bill" and "price_missing" in pending.reasons
    return review.create_adjustment(
        session,
        AdjustmentCreate(
            store_item_id=pending.id,
            kind="note",
            action="sales_weight",
            note="改按销售额分",
            reason="缺售价，按销售额",
            expected_version=pending.version,
        ),
        actor="u1",
        actor_role="t",
        request_id="r",
        idempotency_key=key,
    )


def test_a_confirmed_sales_split_survives_later_recalcs(session):
    """第 4 轮用例 1（P1-01）：确认按销售额分后连着重算两次——调整一直生效、两次分摊相同、
    line_key 不变、行仍是那一笔（unassigned_bill，已分出）、没有 source_removed。"""
    seed(session)
    _seed_ra(session)
    line_key = _ra_row(session).line_key
    done = _confirm_by_sales(session, "p101")
    first = _ra_row(session)
    assert first.line_key == line_key and first.assign_status == "assigned"
    assert first.allocation_method == "review_sales_confirmed" and first.allocation
    allocations = []
    for _ in range(2):
        _recalc(session)
        row = _ra_row(session)
        assert row.line_key == line_key and row.source_kind == "unassigned_bill"
        allocations.append(dict(row.allocation))
    assert allocations[0] == allocations[1] == dict(first.allocation)
    adjustment = session.get(SettlementOrderAdjustment, done.adjustment.id)
    assert adjustment.status == "active" and adjustment.revoke_reason is None
    assert not session.scalar(
        select(func.count()).where(SettlementOrderAdjustment.revoke_reason == "source_removed")
    )


def test_a_confirmed_sales_split_with_no_sales_stays_pending_with_the_adjustment(session):
    """第 4 轮用例 2（P1-01）：报名商品当月都没销售额 →
    仍是待指定那一行、调整生效、带 sales_weight_no_sales。"""
    seed(session)
    _seed_ra(session, item_id="999")
    done = _confirm_by_sales(session, "p102")
    _recalc(session)
    row = _ra_row(session)
    assert row.source_kind == "unassigned_bill" and row.assign_status == "pending"
    assert "sales_weight_no_sales" in row.notes and f"adjustment:{done.adjustment.id}" in row.notes
    assert session.get(SettlementOrderAdjustment, done.adjustment.id).status == "active"


def test_a_month_that_loses_all_periods_keeps_reviewed_items(session):
    """第 4 轮用例 3（P1-02）：整月账期被撤 → 已终审项目保留并标 not_in_bill，未审的删，
    挂着的生效中调整 revoked / source_removed；返回值三个计数对得上。"""
    from app.modules.settlement_profit.store_month.calc import NOT_IN_BILL, SOURCE_REMOVED
    from app.modules.walmart_bills.models import WalmartBillPeriod

    seed(session)
    _final_pass(session, "discount_back", "p12")
    done = assign(session, "222", "p12-a")
    session.execute(delete(WalmartBillPeriod).where(WalmartBillPeriod.store_id == STORE))
    session.flush()
    result = _recalc(session)
    assert result.status == "no_period"
    assert result.reviewed_marked_not_in_bill == 1  # 已终审的返还
    assert result.adjustments_auto_revoked == 1 and result.reviewed_deleted == 0
    kept = item(session, "discount_back")
    assert NOT_IN_BILL in kept.reasons and kept.review_status == "final_passed"
    left = {
        row.source_kind
        for row in session.scalars(
            select(SettlementStoreMonthItem).where(SettlementStoreMonthItem.store_id == STORE)
        )
    }
    assert left == {"discount_back"}  # 没审过的（调拨费、待指定）删了
    gone = session.get(SettlementOrderAdjustment, done.adjustment.id)
    assert (gone.status, gone.revoke_reason) == ("revoked", SOURCE_REMOVED)


def test_an_old_row_without_a_review_hash_still_goes_back_when_the_amount_changes(session):
    """第 4 轮用例 4（P1-03）：老行指纹为空 + 已终审，金额变（×10）→
    回到待审、带「审核后数据有变」。
    金额不变的老行仍终审、补上指纹，见 test_an_old_row_without_a_review_hash_keeps_its_review。"""
    seed(session)
    _final_pass(session, "discount_back", "p13")
    row = item(session, "discount_back")
    row.review_hash = None
    session.execute(
        WalmartBillLine.__table__.update()
        .where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.transaction_description == "WFS DiscountAdjustment",
        )
        .values(amount=WalmartBillLine.amount * 10)
    )
    session.flush()
    result = _recalc(session)
    after = item(session, "discount_back")
    assert after.review_status == "pending" and CHANGED_AFTER_REVIEW in after.reasons
    assert after.review_hash is not None and result.reviewed_to_pending == 1


def test_a_review_records_the_basis_it_saw(session):
    """第 4 轮 P1-03：审核动作把当时的审核依据指纹写进 review_hash。"""
    from app.modules.settlement_profit.store_month.calc import stored_store_review_hash

    seed(session)
    row = item(session, "discount_back")
    row.review_hash = None
    session.flush()
    do_review(session, "store_item", [row.id], "first", "pass", "u1", "p13-r")
    after = item(session, "discount_back")
    assert after.review_hash == stored_store_review_hash(after)


def test_the_full_recalc_report_counts_review_effects(session):
    """第 4 轮用例 7：全量重算演练按店铺 × 月输出四个计数——一个月账期全撤（已审保留 + 调整作废），
    另一个月已审项目金额变（已审 → 待审）。"""
    from app.modules.settlement_profit.store_month.full_recalc import run

    seed(session)
    _final_pass(session, "discount_back", "fr")
    # 另一个月（2026-09，没有账期）留着一行已终审项目 + 一行待指定和挂在上面的调整
    september = date(2026, 9, 1)
    kept = SettlementStoreMonthItem(
        store_id=STORE,
        bill_month=september,
        source_kind="discount_back",
        source_ref="2026-09-21",
        line_key=f"{STORE}|2026-09-01|discount_back|2026-09-21",
        amount_usd=Decimal("1.00"),
        review_status="final_passed",
        assign_status="not_applicable",
        calc_version=1,
        content_hash="old",
        version=3,
    )
    waiting = SettlementStoreMonthItem(
        store_id=STORE,
        bill_month=september,
        source_kind="unassigned_bill",
        source_ref="2026-09-21:storage_fee",
        line_key=f"{STORE}|2026-09-01|unassigned_bill|2026-09-21:storage_fee",
        amount_usd=Decimal("-2.00"),
        review_status="auto",
        assign_status="pending",
        calc_version=1,
        content_hash="old",
        version=1,
    )
    session.add_all([kept, waiting])
    session.add(
        SettlementOrderAdjustment(
            store_id=STORE,
            bill_month=september,
            line_key=waiting.line_key,
            kind="assign_item",
            target_item_id="111",
            reason="r",
            status="active",
            review_status="pending_first",
            version=1,
            idempotency_key="fr-sep",
            actor_id="u1",
            actor_role="t",
        )
    )
    session.execute(
        WalmartBillLine.__table__.update()
        .where(
            WalmartBillLine.store_id == STORE,
            WalmartBillLine.transaction_description == "WFS DiscountAdjustment",
        )
        .values(amount=WalmartBillLine.amount * 10)
    )
    session.commit()
    report = run(session, [(STORE, september), (STORE, MONTH)], commit=False, log=lambda _: None)
    assert report.failed == []
    assert report.review_counts[f"{STORE}:2026-09-01"] == {
        "reviewed_to_pending": 0,
        "reviewed_deleted": 0,
        "reviewed_marked_not_in_bill": 1,
        "adjustments_auto_revoked": 1,
    }
    assert report.review_counts[f"{STORE}:{MONTH.isoformat()}"]["reviewed_to_pending"] == 1
    assert report.totals == {
        "reviewed_to_pending": 1,
        "reviewed_deleted": 0,
        "reviewed_marked_not_in_bill": 1,
        "adjustments_auto_revoked": 1,
    }


# ---------------------------------------------------------------- 终审第 5 轮


DECEMBER = date(2026, 12, 1)


def _old_december_results(session) -> SettlementOrderAdjustment:
    """12 月原来算过（一行已终审、一行待指定 + 挂在上面的生效中调整），现在一个账期都没有。"""
    kept = SettlementStoreMonthItem(
        store_id=STORE,
        bill_month=DECEMBER,
        source_kind="discount_back",
        source_ref="2026-12-21",
        line_key=f"{STORE}|2026-12-01|discount_back|2026-12-21",
        amount_usd=Decimal("1.00"),
        review_status="final_passed",
        assign_status="not_applicable",
        calc_version=1,
        content_hash="old",
        version=3,
    )
    waiting = SettlementStoreMonthItem(
        store_id=STORE,
        bill_month=DECEMBER,
        source_kind="unassigned_bill",
        source_ref="2026-12-21:storage_fee",
        line_key=f"{STORE}|2026-12-01|unassigned_bill|2026-12-21:storage_fee",
        amount_usd=Decimal("-2.00"),
        review_status="auto",
        assign_status="pending",
        calc_version=1,
        content_hash="old",
        version=1,
    )
    adjustment = SettlementOrderAdjustment(
        store_id=STORE,
        bill_month=DECEMBER,
        line_key=waiting.line_key,
        kind="assign_item",
        target_item_id="111",
        reason="r",
        status="active",
        review_status="pending_first",
        version=1,
        idempotency_key="dec-a",
        actor_id="u1",
        actor_role="t",
    )
    session.add_all([kept, waiting, adjustment])
    session.flush()
    return adjustment


def test_full_recalc_scope_includes_months_whose_periods_are_gone(session):
    """第 5 轮用例 1、2（P2-01）：从正式入口 scope_with_origin 进——12 月没有账期、只有旧结果，
    也在范围里并标 results_only；演练：已审保留标记 1、调整作废 1、已审被删 0。
    单独指定 12 月：范围 1 个，不是 0。"""
    from app.modules.settlement_profit.store_month.full_recalc import run, scope_with_origin

    seed(session)
    adjustment = _old_december_results(session)
    session.commit()
    pairs, results_only = scope_with_origin(session, store_ids=[STORE])
    assert (STORE, MONTH) in pairs and (STORE, DECEMBER) in pairs
    assert results_only == [(STORE, DECEMBER)]
    only_december, _ = scope_with_origin(session, store_ids=[STORE], months=[DECEMBER])
    assert only_december == [(STORE, DECEMBER)]
    report = run(session, pairs, commit=False, log=lambda _: None)
    assert report.failed == [] and report.review_count_mismatch == []
    assert report.review_counts[f"{STORE}:2026-12-01"] == {
        "reviewed_to_pending": 0,
        "reviewed_deleted": 0,
        "reviewed_marked_not_in_bill": 1,
        "adjustments_auto_revoked": 1,
    }
    # 演练回滚：库里没变
    assert session.get(SettlementOrderAdjustment, adjustment.id).status == "active"


def test_a_closed_month_whose_periods_are_gone_is_in_scope_and_skipped(session):
    """第 5 轮用例 3：已结账、账期撤回的月份 → 进范围、skipped_closed、什么都不写。"""
    from app.modules.settlement_profit.store_month.full_recalc import run, scope_with_origin

    seed(session)
    adjustment = _old_december_results(session)
    session.add(
        SettlementMonthClose(
            store_id=STORE, bill_month=DECEMBER, seq=1, action="close", actor_id="t", actor_role="t"
        )
    )
    session.commit()
    pairs, results_only = scope_with_origin(session, store_ids=[STORE], months=[DECEMBER])
    assert pairs == results_only == [(STORE, DECEMBER)]
    report = run(session, pairs, commit=True, log=lambda _: None)
    assert report.by_status == {"skipped_closed": 1} and report.review_count_mismatch == []
    session.expire_all()
    rows = session.scalars(
        select(SettlementStoreMonthItem).where(
            SettlementStoreMonthItem.store_id == STORE,
            SettlementStoreMonthItem.bill_month == DECEMBER,
        )
    ).all()
    assert len(rows) == 2 and all("not_in_bill" not in row.reasons for row in rows)
    assert session.get(SettlementOrderAdjustment, adjustment.id).status == "active"


def test_the_reviewed_deleted_count_is_observed_not_hard_coded(session, monkeypatch):
    """第 5 轮用例 4（P2-02）：让「不在账单里」那一步直接删掉一行已审项目 →
    报告 reviewed_deleted = 1，且和计算内部计数对不上 → review_count_mismatch 列出这个店铺月。"""
    from app.modules.settlement_profit.store_month import calc as calc_module
    from app.modules.settlement_profit.store_month.full_recalc import run

    seed(session)
    _old_december_results(session)
    session.commit()

    def careless_retire(session_, rows, at, result):
        for row in rows:
            session_.delete(row)  # 不区分审没审过，计数也不记
        return len(rows)

    monkeypatch.setattr(calc_module, "_retire_store_items", careless_retire)
    report = run(session, [(STORE, DECEMBER)], commit=False, log=lambda _: None)
    assert report.review_counts[f"{STORE}:2026-12-01"]["reviewed_deleted"] == 1
    assert report.totals["reviewed_deleted"] == 1
    assert report.review_count_mismatch and report.review_count_mismatch[0].startswith(
        f"{STORE}:2026-12-01:deleted=1/0"
    )


# ---------------------------------------------------------------- FU-13（定 A：以人工为准）


def _storage_report_arrives(monkeypatch, item_id: str = "111") -> None:
    """仓储费报表后来到了：这一期有 item_id 的一行（只替换仓储费来源，其余照常读库）。"""
    from types import SimpleNamespace

    from app.modules.settlement_profit.store_month import sources

    original = sources.wfs_lines

    def with_report(session, *, store_id, period_keys, fee_source):
        if fee_source != "storage":
            return original(
                session, store_id=store_id, period_keys=period_keys, fee_source=fee_source
            )
        return [
            SimpleNamespace(
                id=uuid4(),
                parent_line_id=None,
                report_key=P1,
                fee_type="StorageFee",
                item_id=item_id,
                quantity=None,
                amount_usd=Decimal("-6.00"),
            )
        ]

    monkeypatch.setattr(sources, "wfs_lines", with_report)


def test_an_assignment_survives_the_report_arriving_and_revoking_switches_to_auto(
    session, monkeypatch
):
    """FU-13 A：指定商品、调整审完后仓储费报表到了——仍按指定算、调整不失效、行身份不变，
    只加提示 auto_available；财务撤销指定后才改按报表分。"""
    seed(session)
    done = assign(session, "222", "f13-a")
    do_review(session, "adjustment", [done.adjustment.id], "first", "pass", "u2", "f13-1")
    do_review(session, "adjustment", [done.adjustment.id], "final", "pass", "u3", "f13-2")
    before = item(session, "unassigned_bill")
    line_key, version = before.line_key, before.version

    _storage_report_arrives(monkeypatch)
    _recalc(session)
    kept = item(session, "unassigned_bill")
    assert kept.line_key == line_key and kept.assign_status == "assigned"
    assert kept.allocation_method == "assigned_item"
    assert {k: Decimal(v) for k, v in kept.allocation.items()} == {"222": Decimal("-6.00")}
    assert CHANGED_AFTER_REVIEW not in kept.reasons
    assert "auto_available" in kept.reasons and kept.version == version + 1
    by_item = {r.item_id: r for r in rows(session)}
    assert by_item["222"].storage_fee_usd == Decimal("-6.00")
    assert not by_item["111"].storage_fee_usd
    adjustment = session.get(SettlementOrderAdjustment, done.adjustment.id)
    assert adjustment.status == "active" and adjustment.revoke_reason is None
    assert reconcile_status(session) == "ok"
    # 再算一次不再动（提示已在，版本不再加）
    _recalc(session)
    assert item(session, "unassigned_bill").version == version + 1

    # 财务撤销指定 → 按报表分（待指定那一行本来不用人审，撤销后没了；
    # 调整是财务撤的，不是 source_removed）
    session.expire_all()
    current = session.get(SettlementOrderAdjustment, done.adjustment.id)
    review.revoke_adjustment(
        session,
        done.adjustment.id,
        AdjustmentRevoke(reason="数据已到齐，改自动分摊", expected_version=current.version),
        actor="u1",
        actor_role="t",
        request_id="r",
    )
    session.expire_all()
    assert not session.scalar(
        select(func.count()).where(SettlementStoreMonthItem.source_kind == "unassigned_bill")
    )
    auto = item(session, "storage_fee")
    assert {k: Decimal(v) for k, v in auto.allocation.items()} == {"111": Decimal("-6.00")}
    by_item = {r.item_id: r for r in rows(session)}
    assert by_item["111"].storage_fee_usd == Decimal("-6.00")
    assert not by_item["222"].storage_fee_usd
    session.expire_all()
    revoked = session.get(SettlementOrderAdjustment, done.adjustment.id)
    assert revoked.status == "revoked" and revoked.revoke_reason != "source_removed"
    assert reconcile_status(session) == "ok"


def test_super_admin_can_finish_own_store_review(session):
    seed(session)
    target = item(session, "discount_back").id
    do_review(session, "store_item", [target], "first", "pass", "17", "first")
    result = review.review(
        session,
        "store_item",
        ReviewRequest(
            items=[{"id": target, "expected_version": item(session, "discount_back").version}],
            stage="final",
            decision="pass",
        ),
        actor="17",
        actor_role="review2",
        request_id="req",
        idempotency_key="final",
        allow_same_reviewer=True,
    )
    assert result.items[0].review_status == "final_passed"
