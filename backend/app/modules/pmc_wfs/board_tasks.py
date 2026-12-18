"""WFS 货件看板的重算任务（PRP PR-4 §2.1）。

不在同步事务里算：Celery Beat 每 5 分钟跑一次 ``pmc_wfs.shipment_board_tick``，满足下面任一条才算：
1. 还没有当前发布，且来源至少成功同步过一次；
2. 来源（领星货件 / 发货单 / 成本计价流水，以后加沃尔玛、众壹）最近一次成功同步晚于当前发布；
3. 「今天」变了（北京日期），且今天已经有过一次领星货件同步成功，或北京时间已过中午
   （兜底：同步没开时分段也要按新的一天算）。
同一时间只算一份：PostgreSQL advisory lock，拿不到就跳过——下一次 tick 再看条件，所以连续多次同步
成功只会多算一轮（合并）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.integration_sync.models import IntegrationSyncRun
from app.modules.pmc_wfs.board_builder import (
    BEIJING,
    BoardBuilder,
    current_publication,
    latest_source_change,
    today_beijing,
)
from app.modules.pmc_wfs.board_sources import SOURCES, BoardSources

logger = logging.getLogger("szzsbj.pmc_wfs.board")
LOCK_KEY: Final = 8_202_612_180_004  # pmc_wfs 货件看板重算（固定常量，与其他 advisory lock 不冲突）
NOON: Final = 12


def needs_build(session: Session, now: datetime, sources: BoardSources = SOURCES) -> str | None:
    """要算就返回原因，不用算返回 None。"""
    changed = latest_source_change(session, sources)
    current = current_publication(session)
    if current is None:
        return "first_publication" if changed is not None else None
    if changed is not None and changed > current.built_at:
        return "source_changed"
    today = today_beijing(now)
    if current.as_of_date < today:
        synced_today = session.scalar(
            select(func.max(IntegrationSyncRun.finished_at)).where(
                IntegrationSyncRun.interface_key == "wfsShipmentList",
                IntegrationSyncRun.status == "succeeded",
            )
        )
        if synced_today is not None and synced_today.astimezone(BEIJING).date() == today:
            return "new_day_after_sync"
        if now.astimezone(BEIJING).hour >= NOON:
            return "new_day_fallback"
    return None


def run_tick(session: Session, now: datetime | None = None, sources: BoardSources = SOURCES) -> str:
    when = now or datetime.now(UTC)
    # 锁放在单独的连接上：构建过程会多次提交，会话的连接可能换，锁不能跟着会话走
    with session.get_bind().connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}):
            lock.rollback()
            return "busy"
        lock.commit()
        try:
            reason = needs_build(session, when, sources)
            if reason is None:
                session.rollback()
                return "up_to_date"
            result = BoardBuilder(session, sources=sources, clock=lambda: when).build()
            logger.info(
                "wfs_board_published reason=%s publication=%s shipments=%s",
                reason,
                result.publication_id,
                result.shipments,
            )
            return reason
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
            lock.commit()


@celery_app.task(name="pmc_wfs.shipment_board_tick")
def shipment_board_tick() -> str:
    with get_session_factory()() as session:
        try:
            return run_tick(session)
        except Exception:  # noqa: BLE001 —— 失败已记在发布表，tick 下次照常
            logger.exception("wfs_board_tick_failed")
            return "failed"
