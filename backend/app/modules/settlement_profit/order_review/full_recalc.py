"""PR-B 上线后的首轮全量重算（PRP §6-2）：先补齐复审指纹，再把全部期入队。

1. backfill_review_hash：订单审核行 review_hash 为空的，按当前版本订单行（规则升级前算的值）
   补齐；已有的不动（幂等）。必须在首轮全量重算之前跑：这样规则升级那一轮只改原因 / 成本来源
   结构的已审行不标「审核后数据有变」，采购价 / 头程真变了的照标（§10-1）。
2. enqueue_all_periods：periods_for_recalc 范围内（有明细、2026-10-01 起）全部期入队，由自动
   重算逐期算；暂停期间只入队不算。
3. commit_blockers：真写前的强制检查（刘云龙终审）——自动重算必须已暂停、没有租约内还在算的期；
   不满足脚本拒绝真写，不靠人记步骤。漏跑第 1 步时重算本身也会拿重算前的订单行现算基准
   （calc.stored_review_hash），已审行成本变了照样标「审核后数据有变」。

都不提交，由调用方（scripts/enqueue_order_review_full_recalc.py）决定提交还是回滚。
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import (
    SettlementOrderLine,
    SettlementOrderReview,
    SettlementRecalcQueue,
)
from app.modules.settlement_profit.order_review.calc import periods_for_recalc, stored_review_hash
from app.modules.settlement_profit.order_review.recalc_control import is_paused
from app.modules.settlement_profit.order_review.recalc_queue import RUNNING_LEASE, enqueue

FULL_RECALC_REASON = "pr-b-full-recalc"
BATCH = 1000


def backfill_review_hash(session: Session, *, source_account_ref: str) -> int:
    """补齐为空的 review_hash，返回补齐行数。按 id 分批读，每批 flush 一次。"""
    review = SettlementOrderReview
    line = SettlementOrderLine
    filled = 0
    after = None
    while True:
        statement = (
            select(review, line)
            .join(
                line,
                (line.store_id == review.store_id)
                & (line.period_key == review.period_key)
                & (line.line_key == review.line_key)
                & line.is_current.is_(True)
                & (line.source_account_ref == source_account_ref),
            )
            .where(review.row_kind == "order", review.review_hash.is_(None))
            .order_by(review.id)
            .limit(BATCH)
        )
        if after is not None:
            statement = statement.where(review.id > after)
        rows = session.execute(statement).all()
        if not rows:
            return filled
        for row, current in rows:
            row.review_hash = stored_review_hash(current)
            filled += 1
        after = rows[-1][0].id
        session.flush()


def enqueue_all_periods(session: Session, *, source_account_ref: str) -> int:
    """全部期入队（不等 2 分钟合并），返回期数。"""
    pairs = periods_for_recalc(session, source_account_ref=source_account_ref)
    return enqueue(
        session,
        source_account_ref=source_account_ref,
        pairs=pairs,
        reason=FULL_RECALC_REASON,
        due_now=True,
    )


def commit_blockers(session: Session) -> list[str]:
    """真写前必须为空：自动重算没暂停、或还有租约内在算的期（心跳 / 开始时间在租约内），
    旧规则和新规则可能同时算同一批期。"""
    blockers: list[str] = []
    if not is_paused(session):
        blockers.append("RECALC_NOT_PAUSED")
    queue = SettlementRecalcQueue
    alive = func.coalesce(queue.heartbeat_at, queue.started_at)
    running = session.scalar(
        select(func.count())
        .select_from(queue)
        .where(queue.status == "running", alive >= func.now() - RUNNING_LEASE)
    )
    if running:
        blockers.append(f"RECALC_RUNNING={running}")
    return blockers
