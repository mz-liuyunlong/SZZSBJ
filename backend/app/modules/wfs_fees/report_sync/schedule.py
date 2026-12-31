"""把排期（planner.plan）落成任务行：读已有任务 → 算今天该新排的 → 插 queued 行（幂等）。

``preview`` 只算不写，给页面「立即拉取」的确认框用（WF-2）。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from app.modules.wfs_fees.report_sync import receipt
from app.modules.wfs_fees.report_sync.planner import (
    SELLER_NOT_ENROLLED,
    SETTLEMENT_LOOKBACK_DAYS,
    STORAGE,
    ExistingJob,
    PlannedJob,
    plan,
    submission_ready_at,
)
from app.modules.wfs_fees.report_sync.storage_periods import states
from app.modules.wfs_fees.service import SOURCE_REF

SHANGHAI: Final = ZoneInfo("Asia/Shanghai")
LOOKBACK: Final = timedelta(days=60)
ACTOR: Final = "walmart-wfs-report-sync"


def _existing(session: Session, now: datetime, stores: list[str]) -> list[ExistingJob]:
    rows = session.scalars(
        select(WalmartWfsReportJob).where(
            WalmartWfsReportJob.source_account_ref == SOURCE_REF,
            WalmartWfsReportJob.store_id.in_(stores),
            or_(
                WalmartWfsReportJob.created_at >= now - LOOKBACK,
                (WalmartWfsReportJob.error_code == SELLER_NOT_ENROLLED)
                & (WalmartWfsReportJob.finished_at >= now - LOOKBACK),
                WalmartWfsReportJob.status.in_(("queued", "submitted")),
            ),
        )
    ).all()
    return [
        ExistingJob(
            job.store_id,
            job.report_type,
            job.period_start,
            job.period_end,
            job.status,
            job.created_at.astimezone(SHANGHAI).date(),
            job.error_code,
            job.finished_at,
            receipt.verified_pending(session, job, now),
        )
        for job in rows
    ]


def preview(
    session: Session,
    now: datetime,
    store_codes: Mapping[str, str],
    *,
    review_accelerator_enabled: bool = False,
    settlement_lookback_days: int = SETTLEMENT_LOOKBACK_DAYS,
) -> list[PlannedJob]:
    """现在排一次会新排哪些（只算不写；页面「立即拉取」确认框用，WF-2）。"""
    stores = sorted(store_codes)
    if not stores:
        return []
    la_today = now.astimezone(ZoneInfo("America/Los_Angeles")).date()
    storage = states(session, stores, la_today, la_today - timedelta(days=SETTLEMENT_LOOKBACK_DAYS))
    return plan(
        now.astimezone(SHANGHAI).date(),
        stores,
        _existing(session, now, stores),
        now=now,
        storage_windows=[
            PlannedJob(store, STORAGE, a, b)
            for (store, a, b), state in sorted(storage.items())
            if state == "missing"
        ],
        review_accelerator_enabled=review_accelerator_enabled,
        settlement_lookback_days=settlement_lookback_days,
    )


def schedule(
    session: Session,
    now: datetime,
    store_codes: Mapping[str, str],
    *,
    review_accelerator_enabled: bool = False,
    settlement_lookback_days: int = SETTLEMENT_LOOKBACK_DAYS,
    origin: str = "schedule",
    requested_by: str = ACTOR,
) -> list[PlannedJob]:
    """store_codes：店铺编号 → 沃尔玛店铺代码。调用方提交事务。"""
    planned = preview(
        session,
        now,
        store_codes,
        review_accelerator_enabled=review_accelerator_enabled,
        settlement_lookback_days=settlement_lookback_days,
    )
    for item in planned:
        session.add(
            WalmartWfsReportJob(
                source_account_ref=SOURCE_REF,
                store_id=item.store_id,
                store_code=store_codes[item.store_id],
                report_type=item.report_type,
                period_start=item.period_start,
                period_end=item.period_end,
                origin=origin,
                requested_by=requested_by,
                status="queued",
                next_action_at=submission_ready_at(item.report_type, item.period_end, now),
                created_at=now,
                updated_at=now,
            )
        )
    session.flush()
    return planned
