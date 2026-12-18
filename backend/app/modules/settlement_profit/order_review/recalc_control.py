"""订单审核自动重算的暂停 / 恢复和操作记录（重算修复 P0-08，迁移 0115）。

- 状态存 ops_settlement_recalc_control 单行，服务重启不变；暂停时同步照常入队，任务和 sweep
  不领取（tasks.recalc_paused）；页面手动重算不受暂停限制（刘云龙 2026-12-08 定）。
- 每个暂停 / 恢复请求（带 Idempotency-Key）和每次页面手动重算写 ops_settlement_recalc_control_log，
  只增不改：谁、什么时候、为什么、状态变没变 / 算了几期。
- 请求幂等（评审 P1-3）：先锁开关行，再按 Idempotency-Key 查记录。同一个编号已处理过 → 原样返回
  当前状态、不改状态、不踢任务（迟到的旧「恢复」重试不会把已重新暂停的开关又打开）；同一个编号
  换了动作或原因 → 409。编号有部分唯一索引兜底。
- 暂停和任务领取互斥（评审 P2-4）：这里 FOR UPDATE 锁开关行，队列领取时 FOR SHARE 锁同一行再判断，
  暂停一提交，之后的领取一定看得到。
- 恢复后提交，再踢一次扫描任务，按 requested_at 顺序逐期接续；踢失败由 Beat sweep 补上。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import (
    RECALC_CONTROL_KEY,
    OpsSettlementRecalcControl,
    OpsSettlementRecalcControlLog,
    SettlementRecalcQueue,
)
from app.modules.settlement_profit.order_review.schemas import RecalcControlRead

SOURCE_REF = "primary"


def _now() -> datetime:
    return datetime.now(UTC)


def _row(session: Session, *, lock: bool = False) -> OpsSettlementRecalcControl:
    statement = select(OpsSettlementRecalcControl).where(
        OpsSettlementRecalcControl.control_key == RECALC_CONTROL_KEY
    )
    if lock:
        statement = statement.with_for_update()
    row = session.scalars(statement).one_or_none()
    if row is None:
        # 迁移 0115 已种好这一行；万一被删，按「未暂停」补一行，不让页面报错
        row = OpsSettlementRecalcControl(control_key=RECALC_CONTROL_KEY, paused=False)
        session.add(row)
        session.flush()
    return row


def control_status(session: Session) -> RecalcControlRead:
    """当前状态 + 队列统计（任务中心展示用同一份）。"""
    row = _row(session)
    queue = SettlementRecalcQueue
    counts = dict(
        session.execute(
            select(queue.status, func.count())
            .where(queue.source_account_ref == SOURCE_REF)
            .group_by(queue.status)
        ).all()
    )
    oldest = session.scalar(
        select(func.min(queue.requested_at)).where(
            queue.source_account_ref == SOURCE_REF, queue.status.in_(("queued", "running"))
        )
    )
    return RecalcControlRead(
        paused=row.paused,
        paused_by=row.paused_by,
        paused_at=row.paused_at,
        reason=row.reason,
        queued=int(counts.get("queued", 0)),
        running=int(counts.get("running", 0)),
        failed=int(counts.get("failed", 0)),
        oldest_requested_at=oldest,
    )


class RecalcControlConflict(Exception):  # noqa: N818 - 业务信号：请求编号被另一种请求用过
    """同一个 Idempotency-Key 已用于另一种动作或另一个原因。"""


def set_paused(
    session: Session,
    *,
    action: Literal["pause", "resume"],
    actor: str,
    reason: str | None,
    request_id: str | None,
    idempotency_key: str,
) -> tuple[RecalcControlRead, bool]:
    """暂停 / 恢复并提交，返回 (当前状态, 是否回放)。

    同一个 idempotency_key 已处理过：动作和原因一样就回放（不改状态、不写记录、不踢任务），
    不一样抛 RecalcControlConflict。新请求不管状态变没变都记一笔（details.changed），编号就此占用；
    状态从暂停变成恢复才踢一次扫描任务。
    """
    row = _row(session, lock=True)
    note = (reason or "").strip()[:500] or None
    log = OpsSettlementRecalcControlLog
    done = session.scalars(select(log).where(log.idempotency_key == idempotency_key)).one_or_none()
    if done is not None:
        session.rollback()
        if done.action != action or done.reason != note:
            raise RecalcControlConflict
        return control_status(session), True
    want = action == "pause"
    changed = row.paused != want
    at = _now()
    if changed:
        row.paused = want
        row.paused_by = actor
        row.paused_at = at
        row.reason = note
        row.updated_at = at
    session.add(
        log(
            action=action,
            actor_id=actor,
            reason=note,
            request_id=request_id,
            idempotency_key=idempotency_key,
            details={"changed": changed},
            occurred_at=at,
        )
    )
    session.commit()
    if changed and not want:
        from app.modules.settlement_profit.tasks import RESUME_REASON, kick_order_review_recalc

        kick_order_review_recalc(reason=RESUME_REASON)
    return control_status(session), False


def is_paused(session: Session) -> bool:
    """只读当前是否暂停（不锁）；没有开关行按未暂停。任务扫描（tasks.recalc_paused）也用这一个
    （PR-B §13 合并）。"""
    paused = session.scalar(
        select(OpsSettlementRecalcControl.paused).where(
            OpsSettlementRecalcControl.control_key == RECALC_CONTROL_KEY
        )
    )
    return bool(paused)


def paused_for_claim(session: Session) -> bool:
    """队列领取前在领取事务里 FOR SHARE 锁开关行再判断（评审 P2-4）：和 set_paused 的 FOR UPDATE
    互斥，暂停提交后的领取一定看到暂停；没有开关行按未暂停。"""
    paused = session.scalar(
        select(OpsSettlementRecalcControl.paused)
        .where(OpsSettlementRecalcControl.control_key == RECALC_CONTROL_KEY)
        .with_for_update(read=True)
    )
    return bool(paused)


def log_manual_recalc(
    session: Session,
    *,
    actor: str,
    request_id: str | None,
    details: dict[str, Any],
    idempotency_key: str | None = None,
) -> None:
    """页面手动重算记一笔（暂停期间谁算了哪些期查得到，审核 P3-2）。不提交，由调用方提交。

    idempotency_key：结算利润（店铺 × 月）的手动重算用它做幂等（#442 终审 P2-04，唯一索引）；
    订单审核不传，照旧。"""
    session.add(
        OpsSettlementRecalcControlLog(
            action="manual_recalc",
            actor_id=actor,
            request_id=request_id,
            idempotency_key=idempotency_key,
            details=details,
            occurred_at=_now(),
        )
    )
