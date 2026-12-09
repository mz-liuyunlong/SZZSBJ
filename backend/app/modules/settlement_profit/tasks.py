"""结算利润 V3：订单审核重算的投递与 Celery 任务（§8.1 触发；#377 终审改为按范围 + 队列）。

- 同步路径（评审 P1-1）：处理器在写库的同一事务里把真的变了的期写进队列
  （enqueue_changed_keys / enqueue_changed_bill_periods，不提交），和数据一起提交——要么都成，
  要么都不成（下次同步还会判出变化）；执行层只在提交后踢任务。
- 投递 = 写进重算队列 settlement_recalc_queue（去重），再踢一下任务；任务把队列扫空为止，
  同一期同一时刻只有一个在算。
- 恢复路径（#377 终审 P1-01）：任务扫完队列里仍有可取的行（到上限、或算的时候又进来）就再踢自己
  一次；踢任务失败只是少一次触发，队列行已提交，Beat 每 10 分钟的 sweep
  （settlement_profit.order_review_recalc_sweep）有可取的行才扫，最迟 10 分钟内补上。
- 重算修复 P0：一个任务只算 1 期；扫描前拿全局锁（同一时刻只有一个在算），暂停时不领取；
  算完先放锁再续跑（countdown 2 秒）。只有续跑和恢复两种触发拿锁最多等 30 秒，其余触发拿不到
  锁立即退出；拿不到锁且还有可取的行，30 秒后再试一次（再试仍拿不到就交给 sweep）。
- 同步路径不允许投空范围：空 = 不投递，绝不退回全部店铺。全量重算只能由页面 / 接口
  POST /api/finance/order-review/recalc 显式发起（同步执行，不经这里）。没有外部调用。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.settlement_profit.models import RECALC_CONTROL_KEY, OpsSettlementRecalcControl
from app.modules.settlement_profit.order_review.calc import (
    OrderReviewCalculator,
    periods_for_recalc,
)
from app.modules.settlement_profit.order_review.recalc_lock import drain_lock
from app.modules.settlement_profit.order_review.recalc_queue import (
    MAX_ITEMS_PER_DRAIN,
    DrainResult,
    drain,
    enqueue,
    has_pending,
    heartbeat,
)
from app.modules.settlement_profit.order_review.recalc_scope import AffectedKeys, affected_periods

log = logging.getLogger(__name__)

TASK_NAME = "settlement_profit.order_review_recalc"
SWEEP_TASK_NAME = "settlement_profit.order_review_recalc_sweep"
SOURCE_REF = "primary"
CONTINUE_COUNTDOWN = 2  # 秒：续跑前先放锁，给上一任务收尾留一点时间
CONTINUE_REASON = "drain_continue"
RESUME_REASON = "resume"
RETRY_REASON = "drain_retry"
RETRY_COUNTDOWN = 30  # 秒：锁被占（多半是页面手动重算，一期算完就放）时隔多久再试一次
# 只有「上一任务刚放锁的续跑」和「刚恢复」值得原地等锁（最多 30 秒）；同步后的触发等拿不到锁
# 就立即退出，不占 worker 槽轮询（评审 P3-2）
WAIT_LOCK_REASONS = frozenset({CONTINUE_REASON, RESUME_REASON})


def kick_order_review_recalc(*, reason: str = "", countdown: int | None = None) -> bool:
    """踢一下扫队列的任务；投递失败只记日志（队列行已提交，Beat 的 sweep 最迟 10 分钟内扫到）。"""
    from app.celery_app import INTEGRATION_QUEUE

    options: dict[str, object] = {}
    if countdown:
        options["countdown"] = countdown
    try:
        order_review_recalc_task.apply_async(
            kwargs={"reason": reason},
            queue=INTEGRATION_QUEUE,
            routing_key=INTEGRATION_QUEUE,
            **options,
        )
    except Exception:
        log.warning("order review recalc dispatch failed (%s)", reason or "-")
        return False
    return True


def enqueue_affected(
    session: Session, pairs: Iterable[tuple[str, str]], *, reason: str
) -> tuple[int, bool]:
    """把受影响的 (店铺, 账期) 写进队列并提交，再踢任务；返回 (期数, 是否踢成功)。

    没有期就什么都不做，返回 (0, True)。踢失败时队列行已提交，由 sweep 补上；调用方据此记事件。
    """
    count = enqueue(session, source_account_ref=SOURCE_REF, pairs=pairs, reason=reason)
    if count == 0:
        return 0, True
    session.commit()
    return count, kick_order_review_recalc(reason=reason)


def enqueue_changed_keys(
    session: Session, *, source_account_ref: str, keys: AffectedKeys, reason: str
) -> int:
    """发货单 / 明细 / 出库单 / 成本计价流水同步：在写库的同一事务里，把变了的行换算成的期写进
    队列，不提交（评审 P1-1）。返回期数；没有键返回 0、不碰数据库。出错往外抛，让调用方整页 /
    整批回滚，下次同步会再判出这些变化。"""
    if not keys.mskus and not keys.orders:
        return 0
    pairs = affected_periods(session, source_account_ref=source_account_ref, keys=keys)
    return enqueue(session, source_account_ref=SOURCE_REF, pairs=pairs, reason=reason)


def enqueue_changed_bill_periods(
    session: Session, *, store_id: str, period_keys: Iterable[str], reason: str
) -> int:
    """沃尔玛账单同步：在这家店的保存点里（和明细同一事务）把明细真的变了、且在重算范围内
    （有明细、2026-10-01 起）的期写进队列，不提交（评审 P1-1）。返回期数。"""
    wanted = {key for key in period_keys if key}
    if not wanted:
        return 0
    pairs = [
        pair
        for pair in periods_for_recalc(session, source_account_ref=SOURCE_REF, store_ids=[store_id])
        if pair[1] in wanted
    ]
    return enqueue(session, source_account_ref=SOURCE_REF, pairs=pairs, reason=reason)


def dispatch_order_review_recalc(
    store_ids: Iterable[str] = (),
    *,
    reason: str = "",
    periods: Iterable[tuple[str, str]] | None = None,
) -> bool:
    """账单同步后：只重算这些店铺有明细的期。空店铺清单直接返回 False，不投递（不再表示全部店）。

    给了 periods（账单同步判出明细真的变了的 (店铺, 期)）就只重算其中的期（重算修复 P0-01）；
    periods 为空直接返回 False、不碰数据库。不给 periods 保持原样（整店，给页面 / 人工用）。
    """
    stores = sorted({store for store in store_ids if store})
    if not stores:
        log.warning("order review recalc skipped: empty store scope (%s)", reason or "-")
        return False
    wanted = None if periods is None else {pair for pair in periods if pair[0] in stores}
    if wanted is not None and not wanted:
        log.info("order review recalc skipped: no changed periods (%s)", reason or "-")
        return False
    try:
        with get_session_factory()() as session:
            pairs = periods_for_recalc(session, source_account_ref=SOURCE_REF, store_ids=stores)
            if wanted is not None:
                pairs = [pair for pair in pairs if pair in wanted]
            count, _kicked = enqueue_affected(session, pairs, reason=reason)
            return count > 0
    except Exception:
        log.warning("order review recalc enqueue failed (%s)", reason or "-")
        return False


def recalc_paused(session: Session) -> bool:
    """自动重算是否暂停（迁移 0115 种子 paused = true）；没有控制行按未暂停处理。"""
    paused = session.scalar(
        select(OpsSettlementRecalcControl.paused).where(
            OpsSettlementRecalcControl.control_key == RECALC_CONTROL_KEY
        )
    )
    return bool(paused)


def drain_queue(
    session: Session,
    *,
    reason: str,
    max_items: int = MAX_ITEMS_PER_DRAIN,
    wait_lock: bool = False,
) -> DrainResult:
    """暂停就不领取；拿全局锁后算（默认 1 期）；放锁后还有可取的行就续跑一次。"""
    if recalc_paused(session):
        session.rollback()
        log.info("order review recalc paused; nothing claimed (%s)", reason or "-")
        return DrainResult()
    session.rollback()
    with drain_lock(session, wait=wait_lock) as locked:
        if not locked:
            log.info("order review recalc already running elsewhere (%s)", reason or "-")
            # 评审 P3-1：还有可取的行就 30 秒后再试一次，不干等 10 分钟的 sweep；再试本身拿不到锁
            # 就不再踢（锁被长期占用时不一直踢自己），交给 sweep
            if reason != RETRY_REASON and has_pending(session, source_account_ref=SOURCE_REF):
                session.rollback()
                kick_order_review_recalc(reason=RETRY_REASON, countdown=RETRY_COUNTDOWN)
            return DrainResult()
        calculator = OrderReviewCalculator(session, source_account_ref=SOURCE_REF)
        result = drain(
            session,
            source_account_ref=SOURCE_REF,
            recalc=calculator.recalc_period,
            max_items=max_items,
            beat=lambda claim: heartbeat(session, claim),
            use_fingerprint=True,
            pause_guard=True,
        )
    if has_pending(session, source_account_ref=SOURCE_REF):
        session.rollback()
        kick_order_review_recalc(reason=CONTINUE_REASON, countdown=CONTINUE_COUNTDOWN)
    log.info(
        "order review recalc (%s): calculated=%s requeued=%s failed=%s lost=%s",
        reason or "-",
        result.calculated,
        result.requeued,
        result.failed,
        result.lost,
    )
    return result


@celery_app.task(name=TASK_NAME, ignore_result=True)  # type: ignore[misc]
def order_review_recalc_task(reason: str = "", store_ids: list[str] | None = None) -> None:
    """扫空重算队列。store_ids 只为兼容升级前已在消息队列里的旧消息：有店铺就先入队，空的忽略。"""
    with get_session_factory()() as session:
        stores = sorted({store for store in store_ids or [] if store})
        if stores:
            pairs = periods_for_recalc(session, source_account_ref=SOURCE_REF, store_ids=stores)
            enqueue(session, source_account_ref=SOURCE_REF, pairs=pairs, reason=reason)
            session.commit()
        drain_queue(session, reason=reason, wait_lock=reason in WAIT_LOCK_REASONS)


@celery_app.task(name=SWEEP_TASK_NAME, ignore_result=True)  # type: ignore[misc]
def order_review_recalc_sweep() -> None:
    """Beat 每 10 分钟：队列里有可取的行才扫（投递失败的兜底）；空队列只花一条 SELECT。"""
    with get_session_factory()() as session:
        if recalc_paused(session) or not has_pending(session, source_account_ref=SOURCE_REF):
            return
        session.rollback()
        drain_queue(session, reason="sweep")
