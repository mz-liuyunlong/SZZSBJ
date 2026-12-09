"""订单审核重算的全局互斥（重算修复 P0-05，PRP §3）：同一时刻只有一个在算。

- 自动扫描（队列任务、sweep）：专用连接上的会话级咨询锁 pg_try_advisory_lock。业务 session 每次
  commit 可能换连接，锁必须挂在一条只用来持锁的连接上；finally 里解锁，解锁失败就 invalidate
  让底层连接真正断开（PostgreSQL 随之释放锁），绝不带锁回连接池（审核 P2-3）。
- 页面手动重算：pg_try_advisory_xact_lock，同一个键（和会话级锁互斥），挂在请求事务上，
  提交 / 回滚即释放（§6-3）。
不是 PostgreSQL（单元测试的 SQLite / 假 session）一律视为拿到锁。
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

LOCK_NAME = "settlement_recalc_drain"
WAIT_STEP = timedelta(seconds=1)
WAIT_LIMIT = timedelta(seconds=30)


def lock_key() -> int:
    digest = hashlib.sha256(LOCK_NAME.encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _is_postgresql(session: Session) -> bool:
    bind = session.get_bind()
    return bind.dialect.name == "postgresql"


@contextmanager
def drain_lock(
    session: Session,
    *,
    wait: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[bool]:
    """拿全局锁；拿不到 yield False（调用方直接退出）。wait=True（续跑任务）每秒再试，最多 30 秒，
    免得上一任务收尾稍晚就拿不到锁、只能等 10 分钟 sweep（审核第一轮四）。"""
    if not _is_postgresql(session):
        yield True
        return
    connection = session.get_bind().connect().execution_options(isolation_level="AUTOCOMMIT")
    acquired = False
    try:
        tries = int(WAIT_LIMIT / WAIT_STEP) if wait else 0
        for attempt in range(tries + 1):
            acquired = bool(
                connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key()})
            )
            if acquired or attempt == tries:
                break
            sleep(WAIT_STEP.total_seconds())
        yield acquired
    finally:
        if acquired:
            try:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key()})
            except Exception:
                log.warning("order review recalc unlock failed; dropping the lock connection")
                connection.invalidate()
        connection.close()


def try_xact_lock(session: Session) -> bool:
    """页面手动重算：在当前事务上拿同一把锁，事务结束自动释放。"""
    if not _is_postgresql(session):
        return True
    return bool(session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_key()}))


def wait_xact_lock(
    session: Session,
    *,
    seconds: float = 10.0,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """录成本 / 批量录入 / 撤销后的重算（评审 P1-2）：在当前事务上拿同一把锁，拿不到每 0.5 秒
    再试，最多等 seconds 秒；事务结束自动释放。返回是否拿到。"""
    step = 0.5
    for attempt in range(int(seconds / step) + 1):
        if try_xact_lock(session):
            return True
        if attempt * step < seconds:
            sleep(step)
    return False
