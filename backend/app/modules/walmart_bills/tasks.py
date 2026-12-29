"""沃尔玛对账报表打款额：Celery 任务（默认不排期；SZZSBJ_WALMART_RECON_PAYOUT_ENABLED=1 才跑）。

页面「拉沃尔玛打款额」和 Beat 都只投递这个任务；凭据、token 不进 Celery。
"""

from __future__ import annotations

import logging
import os

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.walmart_bills.recon_payout_sync import (
    enabled,
    production_call,
    production_store_codes,
    sync_recon_payouts,
)

log = logging.getLogger(__name__)

TASK_NAME = "walmart_bills.recon_payout_sync"


class ReconPayoutDispatchError(RuntimeError):
    pass


def dispatch_recon_payout_sync() -> None:
    """页面按钮投递；任务本身再检查开关。"""
    from app.celery_app import INTEGRATION_QUEUE

    try:
        recon_payout_sync_task.apply_async(queue=INTEGRATION_QUEUE, routing_key=INTEGRATION_QUEUE)
    except Exception:
        raise ReconPayoutDispatchError("task dispatch is unavailable") from None


@celery_app.task(name=TASK_NAME, ignore_result=True)  # type: ignore[misc]
def recon_payout_sync_task() -> None:
    if not enabled():
        log.info("walmart recon payout sync disabled")
        return
    with get_session_factory()() as session:
        # 每期单独提交（sync_recon_payouts 内部），不跨店长事务
        result = sync_recon_payouts(
            session, call=production_call(), store_codes=production_store_codes()
        )
    log.info(
        "walmart recon payout sync: written=%s failed_stores=%s store_errors=%s reset=%s "
        "failed_periods=%s",
        result.written,
        ",".join(result.failed) or "-",
        # 店级错误码（稳定码，不含凭据）：2026-11-27 首跑 9 店全失败却只看到店铺代码，补上
        ";".join(f"{s.store_code}:{s.error}" for s in result.stores if s.error) or "-",
        ";".join(f"{code}:{day.isoformat()}" for code, day in result.reset) or "-",
        ";".join(
            f"{s.store_code}:{day.isoformat()}:{err}"
            for s in result.stores
            for day, err in s.failed_periods
        )
        or "-",
    )

    if os.getenv("APP_ENV") == "production":
        archive_originals_task.delay()
    # 部分失败也要保留独立的原件归档调度，再向任务中心报告回款同步失败。
    if result.failed or any(store.failed_periods for store in result.stores):
        raise RuntimeError("WALMART_RECON_INCOMPLETE")


@celery_app.task(name="walmart_bills.archive_originals", ignore_result=True)
def archive_originals_task() -> None:
    if os.getenv("APP_ENV") == "production" and enabled():
        from app.modules.walmart_bills.official_files import auto_archive

        auto_archive()
