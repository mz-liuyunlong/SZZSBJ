"""订单审核重算队列（settlement_recalc_queue，迁移 0105）。

投递去重、同一期串行、算的时候进来的新数据不漏：

- enqueue：按 (账号, 店铺, 账期) upsert；已在队列里只 generation + 1、requested_count + 1、
  更新 requested_at 和 reason，不新增行；done / failed 的行回到 queued；running 的行保持 running。
- drain：一行一行取（FOR UPDATE SKIP LOCKED），置 running、写新的 claim_token、记下 generation，
  提交后再算；算完先按 claim_token 认领权：对不上（租约过期已被别的 worker 重取）就什么都不改，
  记 recalc_claim_lost；对得上再比 generation：变了回到 queued 再算，没变置 done；出错置 failed
  （下次投递会回到 queued）。running 超过租约（worker 中途退出）视为可重取。
  期本身的串行仍靠 recalc_period 里的期账单行锁。
- has_pending：有 queued 或租约过期的 running 行。任务扫完仍有（到上限 / 算的时候进来的）
  就再踢一次；Beat 每 10 分钟的 sweep 也用它判断，投递（踢任务）失败最迟 10 分钟内被扫到。

重算修复 P0（迁移 0115）：
- 短时合并：入队把 not_before 设为 2 分钟后（已在排队的不推迟更早的），到点才领；
- 一个任务只算 1 期（MAX_ITEMS_PER_DRAIN = 1），算完就提交、结束，剩下的靠续跑 / sweep；
- 租约按心跳：领取时写 heartbeat_at，计算中按耗时（30 秒一次）用独立连接续心跳，
  heartbeat_at 超过 10 分钟没更新才可重取；续不上（token 已换）抛 LeaseLost，本期回滚；
- 收尾和计算结果同一事务：先 FOR UPDATE 核对 claim_token，对不上整体回滚，旧 worker 晚到的
  结果不落库（行为变更：以前是先提交结果、再核对 token）；
- 记 last_outcome（calculated / skipped_closed / no_period / failed）；
- 暂停（评审 P2-4）：任务的领取（pause_guard=True）在领取事务里 FOR SHARE 锁开关行再判断，和
  暂停的 FOR UPDATE 互斥；拿锁前那次检查只是省事，真正的判断在这里。已领走、正在算的那一期
  算完为止，不中途打断。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import SettlementRecalcQueue
from app.modules.settlement_profit.order_review.recalc_control import paused_for_claim

log = logging.getLogger(__name__)

RUNNING_LEASE = timedelta(minutes=10)
DEBOUNCE = timedelta(minutes=2)
MAX_ITEMS_PER_DRAIN = 1


class LeaseLost(RuntimeError):  # noqa: N818 - 业务信号：这一期已被别的 worker 重取
    """续心跳时发现 claim_token 已换：本期计算作废、回滚。"""


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Claim:
    queue_id: object
    store_id: str
    period_key: str
    generation: int
    token: UUID
    fingerprint: str | None = None  # 上次算成功时的输入摘要（重算修复 P0-03）


@dataclass(slots=True)
class DrainResult:
    calculated: int = 0
    requeued: int = 0
    failed: int = 0
    lost: int = 0
    hit_limit: bool = False


def _claimable(at: datetime) -> object:
    queue = SettlementRecalcQueue
    alive = func.coalesce(queue.heartbeat_at, queue.started_at)
    return or_(
        (queue.status == "queued") & (or_(queue.not_before.is_(None), queue.not_before <= at)),
        (queue.status == "running") & (alive < at - RUNNING_LEASE),
    )


def has_pending(session: Session, *, source_account_ref: str, now: datetime | None = None) -> bool:
    """队列里还有可取的行（到点的 queued，或租约过期的 running）；一条 SELECT。"""
    at = now or utc_now()
    queue = SettlementRecalcQueue
    found = session.scalar(
        select(func.count())
        .select_from(queue)
        .where(queue.source_account_ref == source_account_ref, _claimable(at))
    )
    return bool(found)


def enqueue(
    session: Session,
    *,
    source_account_ref: str,
    pairs: Iterable[tuple[str, str]],
    reason: str,
    now: datetime | None = None,
    due_now: bool = False,
) -> int:
    """把 (店铺, 账期) 放进队列；返回涉及的期数。不提交，由调用方提交。

    due_now：不等 2 分钟合并、马上可领（录成本拿不到锁转排队时用，评审 P1-2）。
    没传 now 时排队时间取数据库时钟（PR-B §13）：和订单行 created_at 同一个时钟，「重算中」/
    录过成本未重算的比较才可靠。用 clock_timestamp()（执行这一句的时刻）而不是 now()（事务开始
    时刻）：同一事务里先算出订单行、再入队时，排队时间也一定晚于订单行的计算时间。"""
    unique = sorted({(store, period) for store, period in pairs if store and period})
    if not unique:
        return 0
    at: Any = now if now is not None else func.clock_timestamp()
    queue = SettlementRecalcQueue
    statement = pg_insert(queue).values(
        [
            {
                "source_account_ref": source_account_ref,
                "store_id": store,
                "period_key": period,
                "status": "queued",
                "generation": 1,
                "requested_count": 1,
                "reason": reason[:128] or None,
                "requested_at": at,
                "not_before": at if due_now else at + DEBOUNCE,
                "updated_at": at,
            }
            for store, period in unique
        ]
    )
    excluded = statement.excluded
    session.execute(
        statement.on_conflict_do_update(
            index_elements=["source_account_ref", "store_id", "period_key"],
            set_={
                "generation": queue.generation + 1,
                "requested_count": queue.requested_count + 1,
                "requested_at": excluded.requested_at,
                "reason": excluded.reason,
                "updated_at": excluded.updated_at,
                # 已在排队的不推迟更早的到点时间；其余（done / failed / running）按这次重新计时
                "not_before": case(
                    (queue.status == "queued", func.least(queue.not_before, excluded.not_before)),
                    else_=excluded.not_before,
                ),
                "status": case((queue.status == "running", queue.status), else_="queued"),
            },
        )
    )
    return len(unique)


def claim_next(
    session: Session,
    *,
    source_account_ref: str,
    now: datetime | None = None,
    pause_guard: bool = False,
) -> Claim | None:
    """取一行置 running 并提交；没有可取的返回 None。pause_guard：暂停了也返回 None。"""
    at = now or utc_now()
    queue = SettlementRecalcQueue
    if pause_guard and paused_for_claim(session):
        session.rollback()
        return None
    row = session.scalars(
        select(queue)
        .where(queue.source_account_ref == source_account_ref, _claimable(at))
        .order_by(queue.requested_at, queue.store_id, queue.period_key)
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
    claim = Claim(
        row.id, row.store_id, row.period_key, row.generation, token, row.last_input_fingerprint
    )
    session.commit()
    return claim


def heartbeat(session: Session, claim: Claim, *, now: datetime | None = None) -> bool:
    """用独立连接续心跳并立即提交（不碰业务事务里还没提交的计算结果）；token 已换返回 False。"""
    at = now or utc_now()
    queue = SettlementRecalcQueue
    with session.get_bind().connect() as connection:
        result = connection.execute(
            update(queue)
            .where(queue.id == claim.queue_id, queue.claim_token == claim.token)
            .values(heartbeat_at=at)
        )
        connection.commit()
    return result.rowcount == 1


def finish(
    session: Session,
    claim: Claim,
    *,
    error: str | None = None,
    skipped: bool = False,
    outcome: str | None = None,
    fingerprint: str | None = None,
    now: datetime | None = None,
) -> str:
    """算完收尾，返回 requeued / done / failed / lost。

    和本期计算结果在同一事务（重算修复 P0-06）：先锁行、按 claim_token 认领权：行已被别的
    worker 重取（token 换了）或行没了 → lost，整个事务回滚（本期计算结果不落库），不改任何字段。
    认领权还在：
    - 算成功：清掉 last_error，期间又被投递过（generation 变了）回到 queued，否则 done；
    - 出错：记 last_error，回到 queued（被再投递过）或 failed；
    - skipped（没真算：已结账跳过、没有这一期）：last_error 原样保留。以前算失败过
      （last_error 有值）就仍是 failed，不能因为跳过就当成算完；没失败过的才 done。
    """
    at = now or utc_now()
    queue = SettlementRecalcQueue
    row = session.scalars(
        select(queue)
        .where(queue.id == claim.queue_id, queue.claim_token == claim.token)
        .with_for_update()
    ).one_or_none()
    if row is None:
        session.rollback()
        log.warning("recalc_claim_lost (%s)", claim.period_key)
        return "lost"
    requeue = row.generation != claim.generation
    if error is not None:
        row.last_error = error
    elif not skipped:
        row.last_error = None
    if requeue:
        row.status = "queued"
    elif error is not None or (skipped and row.last_error is not None):
        row.status = "failed"
    else:
        row.status = "done"
    row.last_outcome = "failed" if error is not None else (outcome or "calculated")[:16]
    if error is None and fingerprint:
        row.last_input_fingerprint = fingerprint
    row.finished_at = at
    row.updated_at = at
    session.commit()
    return "requeued" if requeue else row.status


def resolve_failed(
    session: Session,
    *,
    source_account_ref: str,
    store_id: str,
    period_key: str,
    now: datetime | None = None,
) -> int:
    """页面手动重算这一期**真的算成功**后：队列里这一期的 failed 行标成 done（已补算）。不提交。

    只在 recalc_period 返回 calculated 时调用；已结账跳过、没有这一期都不算成功，不能调用——
    failed 和 last_error 要原样留着（已结账的期要补算，走解锁 → 重算 → 再结账）。
    queued 的行不动（sweep 会照常再算一次，结果一样）；running 的行归正在算的 worker。
    不这么做的话，failed 的行永远不会自己变，迁移 0105 的回滚保护会一直挡着。
    """
    at = now or utc_now()
    queue = SettlementRecalcQueue
    rows = session.scalars(
        select(queue).where(
            queue.source_account_ref == source_account_ref,
            queue.store_id == store_id,
            queue.period_key == period_key,
            queue.status == "failed",
        )
    ).all()
    for row in rows:
        row.status = "done"
        row.last_error = None
        row.finished_at = at
        row.updated_at = at
    return len(rows)


class _Pacer:
    """按耗时续心跳：距上次超过 HEARTBEAT_EVERY 才真正续一次（每组订单都调用，只取一次时钟）。"""

    def __init__(self, beat: Callable[[], bool], clock: Callable[[], float]) -> None:
        self.beat = beat
        self.clock = clock
        self.last = clock()

    def __call__(self) -> None:
        now = self.clock()
        if now - self.last < HEARTBEAT_EVERY.total_seconds():
            return
        self.last = now
        if not self.beat():
            raise LeaseLost("recalc lease lost")


HEARTBEAT_EVERY = timedelta(seconds=30)


def drain(
    session: Session,
    *,
    source_account_ref: str,
    recalc: Callable[..., object],
    max_items: int = MAX_ITEMS_PER_DRAIN,
    beat: Callable[[Claim], bool] | None = None,
    clock: Callable[[], float] | None = None,
    use_fingerprint: bool = False,
    pause_guard: bool = False,
) -> DrainResult:
    """取到上限（默认 1 期）或队列空；recalc(store_id, period_key[, heartbeat=]) 由调用方给，
    算完不提交——结果和收尾由 finish 在同一事务里提交（重算修复 P0-06）。

    给了 beat（续心跳，返回 False = token 已换）就把按耗时节流的 heartbeat 传给 recalc；
    use_fingerprint：把上次的输入摘要传给 recalc（skip_if_fingerprint），输入没变就返回 unchanged、
    不算不写；算成功把新摘要记回队列行（重算修复 P0-03）。
    recalc 返回的结果带 status 且不是 calculated / unchanged（已结账跳过、没有这一期）→ 按 skipped
    收尾。pause_guard：每次领取前在领取事务里再判断暂停（任务路径传 True）。
    """
    import time

    tick = clock or time.monotonic
    result = DrainResult()
    for _ in range(max_items):
        claim = claim_next(session, source_account_ref=source_account_ref, pause_guard=pause_guard)
        if claim is None:
            break
        error: str | None = None
        skipped = False
        outcome_name = "calculated"
        fingerprint: str | None = None
        try:
            options: dict[str, object] = {}
            if beat is not None:
                options["heartbeat"] = _Pacer(lambda claim=claim: beat(claim), tick)
            if use_fingerprint:
                options["skip_if_fingerprint"] = claim.fingerprint
            outcome_of_calc = recalc(claim.store_id, claim.period_key, **options)
            outcome_name = str(getattr(outcome_of_calc, "status", "calculated"))
            fingerprint = getattr(outcome_of_calc, "fingerprint", None)
            skipped = outcome_name not in ("calculated", "unchanged")
            session.flush()
        except Exception as exc:
            session.rollback()
            error = type(exc).__name__[:64]
            result.failed += 1
            log.exception("order review recalc failed for one period (%s)", claim.period_key)
        outcome = finish(
            session,
            claim,
            error=error,
            skipped=skipped,
            outcome=outcome_name,
            fingerprint=fingerprint,
        )
        if outcome == "lost":
            result.lost += 1
        elif error is None:
            result.calculated += 1
            if outcome == "requeued":
                result.requeued += 1
        elif outcome == "requeued":
            result.requeued += 1
    else:
        result.hit_limit = True
    return result
