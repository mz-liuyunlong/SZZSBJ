"""订单审核自动重算的暂停 / 恢复和操作记录（重算修复 P0-08，迁移 0115）。

- 状态存 ops_settlement_recalc_control 单行，服务重启不变；暂停时同步照常入队，任务和 sweep
  不领取（tasks.recalc_paused）；页面手动重算不受暂停限制（刘云龙 2026-12-08 定）。
- 每次暂停 / 恢复（状态真的变了才记）和每次页面手动重算写 ops_settlement_recalc_control_log，
  只增不改：谁、什么时候、为什么、算了几期。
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


def set_paused(
    session: Session,
    *,
    action: Literal["pause", "resume"],
    actor: str,
    reason: str | None,
    request_id: str | None,
) -> RecalcControlRead:
    """暂停 / 恢复并提交；状态没变（重复点）不写日志、不再踢任务。恢复成功后踢一次扫描任务。"""
    row = _row(session, lock=True)
    want = action == "pause"
    changed = row.paused != want
    if changed:
        at = _now()
        row.paused = want
        row.paused_by = actor
        row.paused_at = at
        row.reason = (reason or "").strip()[:500] or None
        row.updated_at = at
        session.add(
            OpsSettlementRecalcControlLog(
                action=action,
                actor_id=actor,
                reason=row.reason,
                request_id=request_id,
                occurred_at=at,
            )
        )
    session.commit()
    if changed and not want:
        from app.modules.settlement_profit.tasks import RESUME_REASON, kick_order_review_recalc

        kick_order_review_recalc(reason=RESUME_REASON)
    return control_status(session)


def log_manual_recalc(
    session: Session, *, actor: str, request_id: str | None, details: dict[str, Any]
) -> None:
    """页面手动重算记一笔（暂停期间谁算了哪些期查得到，审核 P3-2）。不提交，由调用方提交。"""
    session.add(
        OpsSettlementRecalcControlLog(
            action="manual_recalc",
            actor_id=actor,
            request_id=request_id,
            details=details,
            occurred_at=_now(),
        )
    )
