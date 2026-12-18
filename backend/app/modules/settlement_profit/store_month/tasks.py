"""结算利润（店铺 × 月）队列的 Celery 定时任务（SP-3a，导师回复 57 第 7 条）。

每 5 分钟跑一轮 drain_once：先领到期的店铺行跑层一，再领到期的「全店」行跑层二（每月一次）。
暂停开关 store_month_recalc 打开时什么都不领。没有外部调用。
同一时刻多个 worker 跑：领行是 FOR UPDATE SKIP LOCKED，层一 / 层二各自拿 advisory lock，不会重复算。
"""

from __future__ import annotations

import logging

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.settlement_profit.store_month.recalc_queue import drain_once

log = logging.getLogger(__name__)

TASK_NAME = "settlement_profit.store_month_recalc_tick"
TICK_SECONDS = 300.0


@celery_app.task(name=TASK_NAME)
def store_month_recalc_tick() -> dict[str, int]:
    result = drain_once(get_session_factory())
    summary = {
        "store_months": result.store_months,
        "company_months": result.company_months,
        "busy": result.busy,
        "failed": result.failed,
        "lost": result.lost,
    }
    if any(summary.values()):
        log.info("store month recalc tick: %s", summary)
    return summary
