"""结算利润（店铺 × 月）重算队列 settlement_store_month_recalc_queue（迁移 0121）。

照订单审核队列（order_review/recalc_queue.py）的做法：
- enqueue：按 (店铺, 账单月) upsert；已在队列里只 generation + 1、requested_count + 1，不新增行；
  done / failed 回到 queued；running 保持 running
  （算完收尾时发现 generation 变了会回到 queued 再算）。
  not_before = 现在 + 2 分钟（短时合并：十家店连着重算，「全店」行只领一次）。
- 「全店」行：店铺填 '*'，层一算完放一行给层二（公司级费用、纯利，SP-3）。
- claim_next：FOR UPDATE SKIP LOCKED 取一行置 running、写新 claim_token；暂停时不领。
- finish：核对 claim_token（对不上 = 已被重取，什么都不改），
  比 generation 决定 queued / done / failed。
自动消费（Celery 任务）由导师加订单审核钩子时一起接（导师回复 39）；SP-1 只用于入队和测试。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import STORE_MONTH_ALL_STORES, StoreMonthRecalcQueue
from app.modules.settlement_profit.store_month.recalc_control import paused_for_claim

RUNNING_LEASE = timedelta(minutes=10)
DEBOUNCE = timedelta(minutes=2)


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Claim:
    queue_id: UUID
    store_id: str
    bill_month: date
    generation: int
    token: UUID


def _claimable(at: datetime) -> Any:
    queue = StoreMonthRecalcQueue
    return or_(
        (queue.status == "queued") & or_(queue.not_before.is_(None), queue.not_before <= at),
        (queue.status == "running")
        & or_(queue.heartbeat_at.is_(None), queue.heartbeat_at < at - RUNNING_LEASE),
    )


def enqueue(
    session: Session,
    *,
    pairs: Iterable[tuple[str, date]],
    reason: str,
    now: datetime | None = None,
    due_now: bool = False,
) -> int:
    """放进队列；返回涉及的 (店铺, 月) 数。不提交。"""
    unique = sorted(
        {(store, month) for store, month in pairs if store and month and month.day == 1}
    )
    if not unique:
        return 0
    at: Any = now if now is not None else func.clock_timestamp()
    queue = StoreMonthRecalcQueue
    statement = pg_insert(queue).values(
        [
            {
                "id": uuid4(),
                "store_id": store,
                "bill_month": month,
                "status": "queued",
                "generation": 1,
                "requested_count": 1,
                "reason": reason[:128] or None,
                "requested_at": at,
                "not_before": at if due_now else at + DEBOUNCE,
                "updated_at": at,
            }
            for store, month in unique
        ]
    )
    excluded = statement.excluded
    session.execute(
        statement.on_conflict_do_update(
            index_elements=["store_id", "bill_month"],
            set_={
                "generation": queue.generation + 1,
                "requested_count": queue.requested_count + 1,
                "requested_at": excluded.requested_at,
                "reason": excluded.reason,
                "updated_at": excluded.updated_at,
                "not_before": case(
                    (queue.status == "queued", func.least(queue.not_before, excluded.not_before)),
                    else_=excluded.not_before,
                ),
                "status": case((queue.status == "running", queue.status), else_="queued"),
            },
        )
    )
    return len(unique)


def enqueue_all_stores(
    session: Session, *, bill_month: date, reason: str, now: datetime | None = None
) -> int:
    """层一算完放一行「全店」行（店铺 '*'），同一账单月去重、短时合并。"""
    return enqueue(session, pairs=[(STORE_MONTH_ALL_STORES, bill_month)], reason=reason, now=now)


def claim_next(
    session: Session, *, now: datetime | None = None, pause_guard: bool = True
) -> Claim | None:
    """取一行置 running 并提交；没有可取的 / 暂停了返回 None。"""
    at = now or utc_now()
    queue = StoreMonthRecalcQueue
    if pause_guard and paused_for_claim(session):
        session.rollback()
        return None
    row = session.scalars(
        select(queue)
        .where(_claimable(at))
        .order_by(queue.requested_at, queue.store_id, queue.bill_month)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).one_or_none()
    if row is None:
        session.rollback()
        return None
    token = uuid4()
    row.status = "running"
    row.claimed_generation = row.generation
    row.claim_token = token
    row.started_at = at
    row.heartbeat_at = at
    row.updated_at = at
    claim = Claim(row.id, row.store_id, row.bill_month, row.generation, token)
    session.commit()
    return claim


def finish(
    session: Session,
    claim: Claim,
    *,
    error: str | None = None,
    outcome: str | None = None,
    now: datetime | None = None,
) -> str:
    """收尾（和计算结果同一事务），返回 requeued / done / failed / lost。lost 时整体回滚。"""
    at = now or utc_now()
    queue = StoreMonthRecalcQueue
    row = session.scalars(
        select(queue)
        .where(queue.id == claim.queue_id, queue.claim_token == claim.token)
        .with_for_update()
    ).one_or_none()
    if row is None:
        session.rollback()
        return "lost"
    requeue = row.generation != claim.generation
    row.last_error = error
    row.status = "queued" if requeue else ("failed" if error else "done")
    row.last_outcome = "failed" if error else (outcome or "calculated")[:16]
    row.finished_at = at
    row.updated_at = at
    session.commit()
    return "requeued" if requeue else row.status
