"""结算利润 SP-2：店铺级项目审核、指定商品 / 备注调整。

依据：方案 v0.8 §5，主方案 §8.11、§8.12，导师回复 44。

- 店铺级项目：只有要人审的种类（review_rules.NEEDS_REVIEW）能审；初审 → 终审，终审前须初审，
  普通用户不能两道都审（从审核记录里找初审人），退回必填原因，撤销先撤终审再撤初审；
- 调整：指定商品（待指定 → ItemID）、备注（含评价加速器缺售价「改按销售额分」）。调整立刻进计算
  （写完同步重算这家店这个月，和层一拿同一把锁），调整记录本身走初审 / 终审；撤销后回到待指定；
- 已结账月一律 MONTH_CLOSED；批量审核 ≥ 20 行要 confirm_token；写接口都带 Idempotency-Key：
  审核的幂等记录共用 manual_settlement_review_requests
  （请求摘要前加 store_month: 板块标记，方案 §5），
  调整用调整表自己的 idempotency_key（唯一）。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any, Final, Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import (
    ADJUSTMENT_ONE_ACTIVE_INDEX,
    SettlementOrderAdjustment,
    SettlementProfitItemMonth,
    SettlementReviewAction,
    SettlementReviewRequest,
    SettlementStoreMonthItem,
)
from app.modules.settlement_profit.order_review.calc import month_is_closed
from app.modules.settlement_profit.store_month.bill_types import ALLOCATED
from app.modules.settlement_profit.store_month.calc import (
    CHANGED_AFTER_REVIEW,
    NOT_IN_BILL,
    StoreMonthBusy,
    recalc_store_month,
    stored_store_review_hash,
    try_lock,
)
from app.modules.settlement_profit.store_month.compute import SALES_WEIGHT_ACTION
from app.modules.settlement_profit.store_month.review_rules import needs_review
from app.modules.settlement_profit.store_month.review_schemas import (
    AdjustmentCreate,
    AdjustmentResult,
    AdjustmentRevoke,
    AdjustmentRow,
    AdjustmentsData,
    LastAction,
    ReviewItemResult,
    ReviewRequest,
    ReviewResultData,
    StoreItemRow,
    StoreItemsData,
)
from app.modules.settlement_profit.store_month.service import (
    ERR_BUSY,
    ERR_TIMEOUT,
    RECALC_TIMEOUT_MS,
    StoreMonthError,
    _names,
    _s,
)

ERR_NOT_FOUND: Final = "NOT_FOUND"
ERR_VALIDATION: Final = "VALIDATION_ERROR"
ERR_MONTH_CLOSED: Final = "MONTH_CLOSED"
ERR_STALE_VERSION: Final = "STALE_VERSION"
ERR_STAGE_ORDER: Final = "STAGE_ORDER"
ERR_SAME_REVIEWER: Final = "SAME_REVIEWER"
ERR_NOT_REVIEWABLE: Final = "NOT_REVIEWABLE"
ERR_ALREADY_REVOKED: Final = "ALREADY_REVOKED"
ERR_CONFIRM_REQUIRED: Final = "CONFIRM_REQUIRED"
ERR_IDEMPOTENCY_REUSED: Final = "IDEMPOTENCY_KEY_REUSED"
ERR_NOT_ASSIGNABLE: Final = "NOT_ASSIGNABLE"
ERR_TARGET_UNKNOWN: Final = "TARGET_ITEM_UNKNOWN"
ERR_ADJUSTMENT_EXISTS: Final = "ADJUSTMENT_EXISTS"
BATCH_CONFIRM_THRESHOLD: Final = 20
BATCH_CONFIRM_TOKEN: Final = "CONFIRM_BATCH_REVIEW"  # 同订单审核
BOARD: Final = "store_month"
__all__ = [
    "AdjustmentCreate",
    "AdjustmentResult",
    "AdjustmentRevoke",
    "AdjustmentsData",
    "ReviewRequest",
    "ReviewResultData",
    "StoreItemsData",
]
Target = Literal["store_item", "adjustment"]


def _now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- 读


def _last_actions(session: Session, target: Target, ids: list[UUID]) -> dict[UUID, LastAction]:
    if not ids:
        return {}
    act = SettlementReviewAction
    out: dict[UUID, LastAction] = {}
    for row in session.scalars(
        select(act)
        .where(act.target_kind == target, act.target_id.in_(ids))
        .order_by(act.target_id, act.acted_at.desc(), act.id.desc())
    ).all():
        if row.target_id is not None and row.target_id not in out:
            out[row.target_id] = LastAction(
                stage=row.stage,
                decision=row.decision,
                actor_id=row.actor_id,
                acted_at=row.acted_at,
                comment=row.comment,
            )
    return out


def _violates(exc: IntegrityError, name: str) -> bool:
    """撞的是不是这个约束 / 唯一索引（psycopg 的 diag 优先，取不到再看报错文字）。"""
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    return constraint == name if constraint else name in str(getattr(exc, "orig", exc))


def _active_adjustment_ids(session: Session, line_keys: list[str]) -> dict[str, UUID]:
    if not line_keys:
        return {}
    adj = SettlementOrderAdjustment
    out: dict[str, UUID] = {}
    for row in session.scalars(
        select(adj)
        .where(
            adj.line_key.in_(line_keys),
            adj.status == "active",
            adj.kind.in_(("assign_item", "note")),
        )
        .order_by(adj.created_at.desc(), adj.id.desc())
    ).all():
        if row.kind == "assign_item" or row.amount_field == SALES_WEIGHT_ACTION:
            out.setdefault(row.line_key, row.id)
    return out


def list_store_items(
    session: Session,
    *,
    bill_month: date,
    store_ids: list[str] | None = None,
    kinds: list[str] | None = None,
    review_statuses: list[str] | None = None,
    assign_statuses: list[str] | None = None,
    page: int = 1,
    page_size: int = 100,
) -> StoreItemsData:
    item = SettlementStoreMonthItem
    query = select(item).where(item.bill_month == bill_month)
    if store_ids:
        query = query.where(item.store_id.in_(store_ids))
    if kinds:
        query = query.where(item.source_kind.in_(kinds))
    if review_statuses:
        query = query.where(item.review_status.in_(review_statuses))
    if assign_statuses:
        query = query.where(item.assign_status.in_(assign_statuses))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(item.store_id, item.period_key, item.source_kind, item.source_ref)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    names = _names(session, {r.store_id for r in rows})
    actions = _last_actions(session, "store_item", [r.id for r in rows])
    adjustments = _active_adjustment_ids(session, [r.line_key for r in rows])
    return StoreItemsData(
        items=[
            StoreItemRow(
                id=r.id,
                store_id=r.store_id,
                store_name=names.get(r.store_id),
                bill_month=r.bill_month,
                period_key=r.period_key,
                source_kind=r.source_kind,
                source_ref=r.source_ref,
                line_key=r.line_key,
                transaction_type=r.transaction_type,
                amount_usd=_s(r.amount_usd) or "0.0000",
                allocation_method=r.allocation_method,
                allocation={str(k): str(v) for k, v in (r.allocation or {}).items()},
                assign_status=r.assign_status,
                review_status=r.review_status,
                needs_review=needs_review(r.source_kind),
                reasons=list(r.reasons or []),
                notes=list(r.notes or []),
                version=r.version,
                last_action=actions.get(r.id),
                active_adjustment_id=adjustments.get(r.line_key),
            )
            for r in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


def _adjustment_row(row: SettlementOrderAdjustment, last: LastAction | None) -> AdjustmentRow:
    return AdjustmentRow(
        id=row.id,
        store_id=row.store_id,
        bill_month=row.bill_month,
        period_key=row.period_key,
        line_key=row.line_key,
        kind=row.kind,
        target_item_id=row.target_item_id,
        action=row.amount_field if row.kind == "note" else None,
        note=row.note,
        reason=row.reason,
        status=row.status,
        review_status=row.review_status,
        version=row.version,
        actor_id=row.actor_id,
        created_at=row.created_at,
        revoked_by=row.revoked_by,
        revoked_at=row.revoked_at,
        revoke_reason=row.revoke_reason,
        last_action=last,
    )


def list_adjustments(
    session: Session, *, bill_month: date, store_ids: list[str] | None = None
) -> AdjustmentsData:
    adj = SettlementOrderAdjustment
    query = select(adj).where(adj.bill_month == bill_month)
    if store_ids:
        query = query.where(adj.store_id.in_(store_ids))
    rows = session.scalars(query.order_by(adj.store_id, adj.created_at, adj.id)).all()
    actions = _last_actions(session, "adjustment", [r.id for r in rows])
    return AdjustmentsData(items=[_adjustment_row(r, actions.get(r.id)) for r in rows])


# --------------------------------------------------------------------------- 审核


def _request_hash(target: Target, payload: ReviewRequest, months: list[list[str]]) -> str:
    """请求摘要：板块标记 + 对象种类 + 涉及的（店铺, 账单月）+ 哪些行和各行版本（按 id 排序）
    + 哪一道 + 结论 + 意见；
    confirm_token 不算。同一个请求编号换了版本也算另一个请求（409）。

    板块标记让同一个 key 被订单审核用过时摘要不同、被拒，不会错把对方的结果返回（方案 §5）；
    带上店铺月，写明不跨月重放（SP-2 方案审核第 4 问）。"""
    body = {
        "board": f"{BOARD}:{target}",
        "months": months,
        "items": sorted([str(ref.id), ref.expected_version] for ref in payload.items),
        "stage": payload.stage,
        "decision": payload.decision,
        "comment": (payload.comment or "").strip(),
    }
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _first_reviewer(session: Session, target: Target, target_id: UUID) -> str | None:
    """这一行当前的初审人：最近一条初审动作是「通过」就是它的人（撤销 / 退回后就没有）。"""
    act = SettlementReviewAction
    last = session.scalars(
        select(act)
        .where(act.target_kind == target, act.target_id == target_id, act.stage == "first")
        .order_by(act.acted_at.desc(), act.id.desc())
        .limit(1)
    ).first()
    return last.actor_id if last is not None and last.decision == "pass" else None


def _check_two_person(
    stage: str, first_reviewer: str | None, actor: str, *, allow_same_reviewer: bool = False
) -> None:
    """普通账号双人审核：同一行的终审道动作（终审通过、终审退回 / 驳回）
    不能由这一行当前的初审人做。撤销不受限：撤销是收回自己的结论，不产生新结论。"""
    if stage == "final" and first_reviewer == actor and not allow_same_reviewer:
        raise StoreMonthError(409, ERR_SAME_REVIEWER, "同一人不能既初审又终审")


def _next_status(
    status: str,
    pending: str,
    payload: ReviewRequest,
    first_reviewer: str | None,
    actor: str,
    *,
    allow_same_reviewer: bool = False,
) -> str:
    """初审 / 终审 / 退回 / 撤销的状态推进（照订单审核 _apply_review）。

    pending = 待初审的状态名。"""
    if payload.decision == "revert":
        if status not in {"first_passed", "final_passed", "rejected"}:
            raise StoreMonthError(409, ERR_STAGE_ORDER, "这一行没有可撤销的审核")
        if payload.stage == "final":
            if status != "final_passed":
                raise StoreMonthError(409, ERR_STAGE_ORDER, "这一行没有终审可撤销")
            return "first_passed"
        if status == "final_passed":
            raise StoreMonthError(409, ERR_STAGE_ORDER, "先撤销终审再撤销初审")
        return pending
    if payload.decision == "reject":
        if status == "final_passed":
            raise StoreMonthError(409, ERR_STAGE_ORDER, "已终审的先撤销终审")
        if payload.stage == "final" and status != "first_passed":
            raise StoreMonthError(409, ERR_STAGE_ORDER, "终审前须初审")
        _check_two_person(
            payload.stage, first_reviewer, actor, allow_same_reviewer=allow_same_reviewer
        )
        return "rejected"
    if payload.stage == "first":
        if status not in {pending, "rejected"}:
            raise StoreMonthError(409, ERR_STAGE_ORDER, "这一行不在待初审状态")
        return "first_passed"
    if status != "first_passed":
        raise StoreMonthError(409, ERR_STAGE_ORDER, "终审前须初审")
    _check_two_person(payload.stage, first_reviewer, actor, allow_same_reviewer=allow_same_reviewer)
    return "final_passed"


def review(
    session: Session,
    target: Target,
    payload: ReviewRequest,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str,
    allow_same_reviewer: bool = False,
) -> ReviewResultData:
    """批量初审 / 终审 / 退回 / 撤销店铺级项目或调整；每行单独成败，整批一次提交。

    每行带列表里看到的版本：拿到行锁后先比版本，不一致这一行 STALE_VERSION（终审 P1）。"""
    if payload.decision == "reject" and not (payload.comment or "").strip():
        raise StoreMonthError(422, ERR_VALIDATION, "退回必须填原因")
    if (
        len(payload.items) >= BATCH_CONFIRM_THRESHOLD
        and payload.confirm_token != BATCH_CONFIRM_TOKEN
    ):
        raise StoreMonthError(
            409, ERR_CONFIRM_REQUIRED, f"批量审核 {BATCH_CONFIRM_THRESHOLD} 行以上要二次确认"
        )
    key = idempotency_key.strip()
    model: Any = SettlementStoreMonthItem if target == "store_item" else SettlementOrderAdjustment
    months = sorted(
        [store_id, month.isoformat()]
        for store_id, month in set(
            session.execute(
                select(model.store_id, model.bill_month).where(model.id.in_(list(payload.ids)))
            ).all()
        )
    )
    request_hash = _request_hash(target, payload, months)
    record = session.scalars(
        select(SettlementReviewRequest).where(
            SettlementReviewRequest.actor_id == actor,
            SettlementReviewRequest.idempotency_key == key,
        )
    ).one_or_none()
    if record is not None:
        if record.request_hash != request_hash:
            raise StoreMonthError(
                409, ERR_IDEMPOTENCY_REUSED, "这个请求编号已用于另一批或另一种审核动作"
            )
        session.rollback()
        return ReviewResultData.model_validate(record.response)

    # 审核和重算互斥（终审第 4 轮 P2-01）：先拿本批涉及的每个（店铺, 月）的重算锁（不等待），
    # 拿到的月份再按 id 排序锁行（和重算一样：先店铺月锁、再按 id 锁行）；拿不到的月份那些行 BUSY
    where_month = {
        r_id: (store_id, month)
        for r_id, store_id, month in session.execute(
            select(model.id, model.store_id, model.bill_month).where(
                model.id.in_(list(payload.ids))
            )
        ).all()
    }
    locked = {
        month
        for month in sorted(set(where_month.values()))
        if try_lock(session, month[0], month[1])
    }
    lockable = [r_id for r_id, month in where_month.items() if month in locked]
    rows = {
        r.id: r
        for r in session.scalars(
            select(model).where(model.id.in_(lockable)).order_by(model.id).with_for_update()
        ).all()
    }
    closed: dict[tuple[str, date], bool] = {}
    to_recalc: set[tuple[str, date]] = set()  # 驳回调整后要当场重算的店铺月
    items: list[ReviewItemResult] = []
    for ref in payload.items:
        target_id = ref.id
        row = rows.get(target_id)
        if row is None and target_id in where_month:
            items.append(
                ReviewItemResult(
                    id=target_id,
                    ok=False,
                    review_status="",
                    version=0,
                    error_code=ERR_BUSY,
                    message="这家店这个月正在重算，稍后再试",
                )
            )
            continue
        if row is None:
            items.append(
                ReviewItemResult(
                    id=target_id,
                    ok=False,
                    review_status="",
                    version=0,
                    error_code=ERR_NOT_FOUND,
                    message="没有这一行",
                )
            )
            continue
        try:
            if row.version != ref.expected_version:
                # 先比版本再做任何状态判断：列表里看到的数据已经变了（重算改了金额、别人审过）
                raise StoreMonthError(409, ERR_STALE_VERSION, "数据已变化，请刷新后再审")
            month = (row.store_id, row.bill_month)
            if month not in closed:
                closed[month] = month_is_closed(
                    session, store_id=row.store_id, bill_month=row.bill_month
                )
            if closed[month]:
                raise StoreMonthError(409, ERR_MONTH_CLOSED, "该月已结账，先解锁")
            if target == "store_item":
                if not needs_review(row.source_kind) or row.review_status == "auto":
                    raise StoreMonthError(409, ERR_NOT_REVIEWABLE, "这一项不需要审核")
                pending = "pending"
            else:
                if row.status == "revoked":
                    raise StoreMonthError(409, ERR_ALREADY_REVOKED, "这条调整已撤销或已驳回")
                pending = "pending_first"
            before = {"review_status": row.review_status, "version": row.version}
            rejects_adjustment = target == "adjustment" and payload.decision == "reject"
            if rejects_adjustment:
                # 调整：任一道都能驳回（终审通过后也能，SP-2 方案 §4 状态表）；
                # 驳回 = 立即失效、当场重算
                allowed = (
                    {"pending_first"}
                    if payload.stage == "first"
                    else {
                        "first_passed",
                        "final_passed",
                    }
                )
                if row.review_status not in allowed:
                    raise StoreMonthError(409, ERR_STAGE_ORDER, "这一道不能驳回这条调整")
                # 双人：终审道驳回不能由初审人做；在拿锁、重算之前拦
                _check_two_person(
                    payload.stage,
                    _first_reviewer(session, target, row.id),
                    actor,
                    allow_same_reviewer=allow_same_reviewer,
                )
                if not try_lock(session, row.store_id, row.bill_month):
                    raise StoreMonthError(409, ERR_BUSY, "这家店这个月正在重算或被修改，稍后再试")
                new_status = "rejected"
            else:
                new_status = _next_status(
                    row.review_status,
                    pending,
                    payload,
                    _first_reviewer(session, target, row.id),
                    actor,
                    allow_same_reviewer=allow_same_reviewer,
                )
            row.review_status = new_status
            if rejects_adjustment:
                row.status = "revoked"
                row.revoked_by = actor
                row.revoked_at = _now()
                row.revoke_reason = (payload.comment or "").strip()
                to_recalc.add((row.store_id, row.bill_month))
            row.version = (row.version or 1) + 1
            row.updated_at = _now()
            if target == "store_item":
                # 任何一次审核动作都算「财务看过了」：清掉「审核后数据有变」；
                # 并记下审的是哪份依据（审核依据指纹，终审第 4 轮 P1-03）
                row.reasons = [r for r in (row.reasons or []) if r != CHANGED_AFTER_REVIEW]
                row.review_hash = stored_store_review_hash(row)
            session.add(
                SettlementReviewAction(
                    id=uuid4(),
                    store_id=row.store_id,
                    bill_month=row.bill_month,
                    period_key=row.period_key,
                    idempotency_key=key,
                    target_kind=target,
                    target_id=row.id,
                    line_key=row.line_key,
                    stage=payload.stage,
                    decision=payload.decision,
                    comment=(payload.comment or "").strip() or None,
                    before=before,
                    after={"review_status": new_status, "version": row.version},
                    acted_at=_now(),
                    actor_id=actor,
                    actor_role=actor_role,
                    request_id=request_id,
                )
            )
            session.flush()
        except StoreMonthError as exc:
            items.append(
                ReviewItemResult(
                    id=row.id,
                    ok=False,
                    review_status=row.review_status,
                    version=row.version,
                    error_code=exc.code,
                    message=exc.message,
                )
            )
            continue
        items.append(
            ReviewItemResult(
                id=row.id, ok=True, review_status=row.review_status, version=row.version
            )
        )
    succeeded = sum(1 for i in items if i.ok)
    result = ReviewResultData(items=items, succeeded=succeeded, failed=len(items) - succeeded)
    for store_id, bill_month in sorted(to_recalc):
        # 驳回的调整已失效：同一事务里重算，项目回到待指定 / 原分法（锁在上面已拿到）
        _recalc_in_transaction(session, store_id, bill_month)
    session.add(
        SettlementReviewRequest(
            id=uuid4(),
            actor_id=actor,
            idempotency_key=key,
            request_hash=request_hash,
            response=result.model_dump(mode="json"),
        )
    )
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise StoreMonthError(
            409, ERR_IDEMPOTENCY_REUSED, "同一个请求正在处理或已处理，请刷新后查看结果"
        ) from None
    session.commit()
    return result


# --------------------------------------------------------------------------- 调整


def _recalc_after_change(session: Session, store_id: str, bill_month: date) -> str:
    """调整 / 撤销写完，同一个事务里同步重算这家店这个月（锁已在调用方拿到）。"""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text(f"SET LOCAL statement_timeout = {RECALC_TIMEOUT_MS}"))
    from app.modules.settlement_profit.store_month.wfs_gate import WfsApprovalRequired

    try:
        result = recalc_store_month(session, store_id=store_id, bill_month=bill_month, lock=False)
    except WfsApprovalRequired as exc:
        session.rollback()
        raise StoreMonthError(409, "WFS_APPROVAL_REQUIRED", str(exc)) from None
    return result.status


def _lock_month(session: Session, store_id: str, bill_month: date) -> None:
    if month_is_closed(session, store_id=store_id, bill_month=bill_month):
        raise StoreMonthError(409, ERR_MONTH_CLOSED, "该月已结账，先解锁")
    if not try_lock(session, store_id, bill_month):
        raise StoreMonthError(409, ERR_BUSY, "这家店这个月正在重算或被修改，稍后再试")


def _store_item_version(session: Session, line_key: str) -> int | None:
    item = SettlementStoreMonthItem
    return session.scalar(select(item.version).where(item.line_key == line_key))


def _recalc_in_transaction(session: Session, store_id: str, bill_month: date) -> str:
    """同一事务里重算（锁已在调用方拿到），超时 → 整次回滚、503；不提交。"""
    try:
        status = _recalc_after_change(session, store_id, bill_month)
        session.flush()
    except StoreMonthBusy:
        session.rollback()
        raise StoreMonthError(409, ERR_BUSY, "这家店这个月正在重算或被修改，稍后再试") from None
    except IntegrityError:
        raise
    except DBAPIError as exc:
        session.rollback()
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == "57014":
            raise StoreMonthError(
                503, ERR_TIMEOUT, "重算超过 60 秒，已取消；请稍后再试或找管理员"
            ) from None
        raise
    return status


def _commit_with_recalc(session: Session, store_id: str, bill_month: date) -> str:
    try:
        status = _recalc_after_change(session, store_id, bill_month)
        session.flush()
        session.commit()
    except StoreMonthBusy:
        session.rollback()
        raise StoreMonthError(409, ERR_BUSY, "这家店这个月正在重算或被修改，稍后再试") from None
    except IntegrityError:
        raise
    except DBAPIError as exc:
        session.rollback()
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == "57014":
            raise StoreMonthError(
                503, ERR_TIMEOUT, "重算超过 60 秒，已取消；请稍后再试或找管理员"
            ) from None
        raise
    return status


def _same_adjustment(
    row: SettlementOrderAdjustment, item_line_key: str, payload: AdjustmentCreate
) -> bool:
    return (
        row.line_key == item_line_key
        and row.kind == payload.kind
        and (row.target_item_id or None) == (payload.target_item_id or None)
        and (row.amount_field or None) == (payload.action or None)
        and (row.note or "").strip() == (payload.note or "").strip()
        and row.reason == payload.reason
    )


def create_adjustment(
    session: Session,
    payload: AdjustmentCreate,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str,
) -> AdjustmentResult:
    key = idempotency_key.strip()
    adj = SettlementOrderAdjustment
    item = session.get(SettlementStoreMonthItem, payload.store_item_id)
    existing = session.scalars(select(adj).where(adj.idempotency_key == key)).one_or_none()
    if existing is not None:
        if (
            existing.actor_id == actor
            and item is not None
            and _same_adjustment(existing, item.line_key, payload)
        ):
            session.rollback()
            return AdjustmentResult(
                adjustment=_adjustment_row(existing, None),
                store_item_version=_store_item_version(session, existing.line_key),
                recalc_status="replayed",
                replayed=True,
            )
        raise StoreMonthError(409, ERR_IDEMPOTENCY_REUSED, "这个请求编号已用于另一条调整")
    if item is None:
        raise StoreMonthError(404, ERR_NOT_FOUND, "没有这一项店铺级费用")
    _lock_month(session, item.store_id, item.bill_month)
    session.refresh(item, with_for_update=True)
    if item.version != payload.expected_version:
        raise StoreMonthError(409, ERR_STALE_VERSION, "数据已被他人修改，请刷新")
    if NOT_IN_BILL in (item.reasons or []):
        raise StoreMonthError(422, ERR_NOT_ASSIGNABLE, "这一笔已不在账单里，不能再调整")
    note = (payload.note or "").strip() or None
    if payload.kind == "assign_item":
        # 只有「分不出、待指定」的仓储费 / 调拨费 / 评价加速器能指定商品；没见过的账单类型先补对照表
        if (
            item.source_kind != "unassigned_bill"
            or item.transaction_type not in ALLOCATED
            or item.assign_status == "not_applicable"
        ):
            raise StoreMonthError(422, ERR_NOT_ASSIGNABLE, "这一笔不能指定商品")
        if not payload.target_item_id:
            raise StoreMonthError(422, ERR_VALIDATION, "指定商品要填 ItemID")
        profit = SettlementProfitItemMonth
        known = session.scalar(
            select(func.count()).where(
                profit.store_id == item.store_id,
                profit.bill_month == item.bill_month,
                profit.item_id == payload.target_item_id,
            )
        )
        if not known:
            raise StoreMonthError(
                422, ERR_TARGET_UNKNOWN, "这家店这个月没有这个 ItemID（只能指定本店本月已有的商品）"
            )
    elif payload.action == SALES_WEIGHT_ACTION:
        # 改按销售额分：只认结构化字段，正文只是说明（SP-2 方案审核 P2-3）
        if not (
            item.source_kind == "unassigned_bill"
            and item.transaction_type == "review_accelerator"
            and "price_missing" in (item.reasons or [])
        ):
            raise StoreMonthError(422, ERR_NOT_ASSIGNABLE, "只有缺售价的评价加速器能改按销售额分")
    elif note is None:
        raise StoreMonthError(422, ERR_VALIDATION, "备注不能为空")
    if payload.kind == "assign_item" and payload.action:
        raise StoreMonthError(422, ERR_VALIDATION, "指定商品不带动作标记")
    exclusive = payload.kind == "assign_item" or payload.action == SALES_WEIGHT_ACTION
    if exclusive and _active_adjustment_ids(session, [item.line_key]):
        raise StoreMonthError(409, ERR_ADJUSTMENT_EXISTS, "这一笔已经有生效中的调整，先撤销")
    row = adj(
        id=uuid4(),
        store_id=item.store_id,
        bill_month=item.bill_month,
        period_key=item.period_key,
        line_key=item.line_key,
        kind=payload.kind,
        target_item_id=payload.target_item_id if payload.kind == "assign_item" else None,
        amount_field=payload.action if payload.kind == "note" else None,
        note=note,
        reason=payload.reason,
        status="active",
        review_status="pending_first",
        version=1,
        idempotency_key=key,
        actor_id=actor,
        actor_role=actor_role,
        request_id=request_id,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        if _violates(exc, ADJUSTMENT_ONE_ACTIVE_INDEX):
            # 数据库兜底（迁移 0123 的部分唯一索引）：同一笔已有生效中的指定 / 改按销售额分
            raise StoreMonthError(
                409, ERR_ADJUSTMENT_EXISTS, "这一笔已经有生效中的调整，先撤销"
            ) from None
        raise StoreMonthError(
            409, ERR_IDEMPOTENCY_REUSED, "同一个请求正在处理或已处理，请刷新后查看结果"
        ) from None
    status = _commit_with_recalc(session, row.store_id, row.bill_month)
    return AdjustmentResult(
        adjustment=_adjustment_row(row, None),
        store_item_version=_store_item_version(session, row.line_key),
        recalc_status=status,
    )


def revoke_adjustment(
    session: Session,
    adjustment_id: UUID,
    payload: AdjustmentRevoke,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
) -> AdjustmentResult:
    """撤销调整：回到待指定 / 恢复原分法，同步重算。同一人同一原因再撤一次按回放处理。"""
    del actor_role, request_id
    row = session.get(SettlementOrderAdjustment, adjustment_id)
    if row is None:
        raise StoreMonthError(404, ERR_NOT_FOUND, "没有这条调整")
    reason = payload.reason.strip()
    if not reason:
        raise StoreMonthError(422, ERR_VALIDATION, "撤销要写原因")
    if row.status == "revoked":
        if row.revoked_by == actor and (row.revoke_reason or "") == reason:
            session.rollback()
            return AdjustmentResult(
                adjustment=_adjustment_row(row, None),
                store_item_version=_store_item_version(session, row.line_key),
                recalc_status="replayed",
                replayed=True,
            )
        raise StoreMonthError(409, ERR_ALREADY_REVOKED, "这条调整已撤销")
    _lock_month(session, row.store_id, row.bill_month)
    session.refresh(row, with_for_update=True)
    if row.version != payload.expected_version:
        raise StoreMonthError(409, ERR_STALE_VERSION, "数据已被他人修改，请刷新")
    row.status = "revoked"
    row.review_status = "revoked"
    row.revoked_by = actor
    row.revoked_at = _now()
    row.revoke_reason = reason
    row.version += 1
    row.updated_at = _now()
    session.flush()
    status = _commit_with_recalc(session, row.store_id, row.bill_month)
    return AdjustmentResult(
        adjustment=_adjustment_row(row, None),
        store_item_version=_store_item_version(session, row.line_key),
        recalc_status=status,
    )
