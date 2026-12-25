"""WFS 费用明细页面的「立即拉取」和「拉取记录」（WF-2，2026-12-13）。

Rocky 定：一键全拉——不选店、不选期；确认框写店数和报表类型；当天拉过的跳过。

- 「立即拉取」= 在任务中心「沃尔玛 WFS 费用报表自动拉取」那条上建一次手动运行，交现有队列
  （同回款对账页面的「手动同步」）。手动运行不等 01:00，按排期规则补排今天该有的任务行
  （同店同类同范围今天排过就跳过），再投到点的步骤。页面本身不调沃尔玛、不碰线路。
- 拉不了直接拒（409）：任务中心这条没打开 ``WFS_REPORT_TASK_DISABLED``；
  没有能跑的店（按线路、授权与店铺映射筛选）``WFS_REPORT_NO_STORES``；
  无待补报表且无在途任务时返回 WFS_REPORT_NOTHING_TO_PULL。
  已有一次在排队或运行时返回原状态（started = false）。
  建运行前锁住任务中心这条配置再查一次，两人同时点也只建一次（审核 P3-3）。
- ``skipped_today`` = 今天已排过的任务行（确认框写「今天已排过」，审核 P3-1）。
- 终审 P1（导师回复 40）：一次手动运行只排期 + 投一步，后面的查状态、下载、导入靠任务中心定时。
  所以「没有新排的、但能跑的店还有未完成任务（queued / submitted）」时照样建一次手动运行，
  用来推进已有任务（当天不重复建报表不变）；只有「没有新排的、也没有未完成的」才回
  ``WFS_REPORT_NOTHING_TO_PULL``。``schedule_enabled`` 告诉页面定时开没开：没开时点一次只推进一步，
  要隔几分钟再点。不在手动运行里自己再排后续运行，免得和定时抢。
- 提示：线路未就绪的店（任务行带未就绪标记）、近 7 天失败的任务数、最近一次运行。
  只给店铺代码、类型、状态、错误码和条数，不给金额。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
)
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.wfs_fees.report_models import ACTIVE_STATUSES, WalmartWfsReportJob
from app.modules.wfs_fees.report_sync import store_route, switches
from app.modules.wfs_fees.report_sync.schedule import SHANGHAI, preview
from app.modules.wfs_fees.report_sync.steps import not_ready_since
from app.modules.wfs_fees.schemas import (
    WfsReportJobListData,
    WfsReportJobRead,
    WfsReportNotReadyStore,
    WfsReportSyncRun,
    WfsReportSyncStatus,
    WfsReportTypeCount,
)
from app.modules.wfs_fees.service import SOURCE_REF, WfsFeeError

ERR_TASK_DISABLED: Final = "WFS_REPORT_TASK_DISABLED"
ERR_NO_STORES: Final = "WFS_REPORT_NO_STORES"
ERR_NOTHING: Final = "WFS_REPORT_NOTHING_TO_PULL"
ERR_DISPATCH: Final = "WFS_REPORT_DISPATCH_UNAVAILABLE"
RUN_ACTIVE: Final = ("queued", "running")
FAILED_WINDOW: Final = timedelta(days=7)
MAX_PAGE_SIZE: Final = 100
REASON: Final = "财务页面立即拉取 WFS 费用报表"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _runs() -> Any:
    return select(IntegrationSyncRun).where(
        IntegrationSyncRun.provider == WALMART_WFS_FEE_PROVIDER,
        IntegrationSyncRun.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key,
    )


def _enabled_config(session: Session) -> IntegrationSyncConfig | None:
    return session.scalars(
        select(IntegrationSyncConfig)
        .join(IntegrationInterface, IntegrationInterface.id == IntegrationSyncConfig.interface_id)
        .where(
            IntegrationInterface.provider == WALMART_WFS_FEE_PROVIDER,
            IntegrationInterface.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key,
            IntegrationInterface.outbound_enabled.is_(True),
            IntegrationSyncConfig.is_enabled.is_(True),
        )
        .order_by(IntegrationSyncConfig.created_at)
        .limit(1)
    ).first()


def _counts(types: list[str]) -> list[WfsReportTypeCount]:
    return [WfsReportTypeCount(report_type=k, count=v) for k, v in sorted(Counter(types).items())]


def sync_status(
    session: Session,
    *,
    allowed_ids: list[str] | None = None,
    now: datetime | None = None,
    stores: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
) -> WfsReportSyncStatus:
    """stores：店铺编号 → 店铺代码；不给就按生产规则算能跑的店。"""
    now = now or _utc_now()
    stores = dict(store_route.eligible_stores(env) if stores is None else stores)
    if allowed_ids is not None:
        stores = {k: v for k, v in stores.items() if k in allowed_ids}
    store_ids = sorted(stores)
    planned = preview(
        session,
        now,
        stores,
        review_accelerator_enabled=switches.review_accelerator_enabled(env),
        settlement_lookback_days=switches.settlement_lookback_days(env),
    )
    today = now.astimezone(SHANGHAI).date()
    day_start = datetime(today.year, today.month, today.day, tzinfo=SHANGHAI)
    jobs = WalmartWfsReportJob
    today_types = (
        session.scalars(
            select(jobs.report_type).where(
                jobs.source_account_ref == SOURCE_REF,
                jobs.store_id.in_(store_ids),
                jobs.created_at >= day_start,
            )
        ).all()
        if store_ids
        else []
    )
    scope = jobs.store_id.in_(allowed_ids) if allowed_ids is not None else True
    active = session.scalars(
        select(jobs).where(
            scope, jobs.source_account_ref == SOURCE_REF, jobs.status.in_(ACTIVE_STATUSES)
        )
    ).all()
    unfinished = sum(1 for job in active if job.store_id in stores)
    not_ready: dict[str, WfsReportNotReadyStore] = {}
    for job in active:
        since = not_ready_since(job)
        if since is not None:
            seen = not_ready.get(job.store_code)
            if seen is None or since < seen.since:
                not_ready[job.store_code] = WfsReportNotReadyStore(
                    store_code=job.store_code,
                    error_code=job.error_code or "WFS_REPORT_ROUTE_NOT_READY",
                    since=since,
                )
    failed_7d = session.scalar(
        select(func.count())
        .select_from(jobs)
        .where(
            jobs.source_account_ref == SOURCE_REF,
            scope,
            jobs.status.in_(("failed", "pii_blocked")),
            jobs.error_code.is_distinct_from("WFS_REPORT_CANCELLED_BY_USER"),
            jobs.updated_at >= now - FAILED_WINDOW,
        )
    )
    last = (
        None
        if allowed_ids is not None
        else session.scalars(_runs().order_by(IntegrationSyncRun.queued_at.desc()).limit(1)).first()
    )
    running = (
        bool(unfinished)
        if allowed_ids is not None
        else (
            session.scalars(
                _runs().where(IntegrationSyncRun.status.in_(RUN_ACTIVE)).limit(1)
            ).first()
            is not None
        )
    )
    config = _enabled_config(session)
    return WfsReportSyncStatus(
        enabled=config is not None,
        schedule_enabled=bool(config is not None and config.schedule_enabled),
        unfinished=unfinished,
        stores=sorted(stores.values()),
        planned=_counts([p.report_type for p in planned]),
        skipped_today=_counts(list(today_types)),
        running=running,
        last_run=(
            WfsReportSyncRun(
                run_id=last.id,
                status=last.status,
                trigger_type=last.trigger_type,
                queued_at=last.queued_at,
                finished_at=last.finished_at,
                error_code=last.error_code,
                error_message=(last.error_message or "")[:500] or None,
            )
            if last is not None
            else None
        ),
        active_jobs=len(active),
        failed_7d=int(failed_7d or 0),
        not_ready=sorted(not_ready.values(), key=lambda item: item.store_code),
    )


def start_pull(
    session: Session,
    *,
    actor: str,
    request_id: str,
    now: datetime | None = None,
    stores: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    dispatch: Callable[[Any], None] | None = None,
) -> WfsReportSyncStatus:
    """页面「立即拉取」：一键全拉（能跑的店 × 今天该有的报表），当天拉过的跳过。"""
    from app.modules.integration_sync.schemas import TriggerRequest
    from app.modules.integration_sync.service import IntegrationSyncService
    from app.modules.integration_sync.tasks import TaskDispatchError, dispatch_sync_run

    now = now or _utc_now()
    stores = dict(store_route.eligible_stores(env) if stores is None else stores)
    status = sync_status(session, now=now, stores=stores, env=env)
    config = _enabled_config(session)
    if config is None:
        raise WfsFeeError(ERR_TASK_DISABLED, "任务中心「沃尔玛 WFS 费用报表自动拉取」还没打开", 409)
    if not stores:
        raise WfsFeeError(ERR_NO_STORES, "没有可运行店铺，请检查财务线路、网关授权和店铺映射", 409)
    if status.running:
        return status
    if not status.planned and not status.unfinished:
        raise WfsFeeError(
            ERR_NOTHING,
            "现在没有要新拉的报表（结算报表今天已排过；仓储费没有待补的结算账期），"
            "也没有未完成的任务",
            409,
        )
    # 两人同时点：锁住这条配置再查一次有没有在排队 / 在跑的（锁到建运行提交为止）
    session.execute(
        select(IntegrationSyncConfig.id)
        .where(IntegrationSyncConfig.id == config.id)
        .with_for_update()
    ).first()
    if session.scalars(_runs().where(IntegrationSyncRun.status.in_(RUN_ACTIVE)).limit(1)).first():
        session.rollback()
        return sync_status(session, now=now, stores=stores, env=env)
    created = IntegrationSyncService(session).create_manual_run(
        config.id,
        TriggerRequest(reason=REASON),
        actor_ref=actor,
        request_id=request_id,
        account_refs=frozenset({config.source_account_ref}),
    )
    try:
        (dispatch or dispatch_sync_run)(created.run_id)
    except TaskDispatchError as exc:
        raise WfsFeeError(ERR_DISPATCH, "任务队列暂时不可用，稍后再试", 503) from exc
    result = sync_status(session, now=now, stores=stores, env=env)
    result.started = True
    return result


def list_jobs(
    session: Session,
    *,
    allowed_ids: list[str] | None = None,
    store_codes: list[str] | None = None,
    report_types: list[str] | None = None,
    statuses: list[str] | None = None,
    page: int = 1,
    page_size: int = 50,
) -> WfsReportJobListData:
    """拉取记录：一店一类一段日期一行，新的在前。"""
    page = max(1, page)
    page_size = max(1, min(MAX_PAGE_SIZE, page_size))
    jobs = WalmartWfsReportJob
    query = select(jobs).where(jobs.source_account_ref == SOURCE_REF)
    if allowed_ids is not None:
        from app.core.api import ApiError

        query = query.where(jobs.store_id.in_(allowed_ids))
        if store_codes:
            codes = store_route.eligible_stores()
            if set(store_codes) - {v for k, v in codes.items() if k in allowed_ids}:
                raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    if store_codes:
        query = query.where(jobs.store_code.in_(store_codes))
    if report_types:
        query = query.where(jobs.report_type.in_(report_types))
    if statuses:
        query = query.where(jobs.status.in_(statuses))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(jobs.created_at.desc(), jobs.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    names = _user_names(session, {row.requested_by for row in rows if row.origin == "manual"})
    return WfsReportJobListData(
        items=[_job(row, names) for row in rows], total=int(total), page=page, page_size=page_size
    )


def _user_names(session: Session, ids: set[str]) -> dict[str, str]:
    """发起人显示名（用户表的显示名 / 用户名，审核 P3-2）；不是用户编号的不查，页面显示「手动」。"""
    numbers = sorted({int(i) for i in ids if i.isascii() and i.isdecimal() and len(i) <= 18})
    if not numbers:
        return {}
    rows = session.execute(
        text(
            "SELECT id::text AS id, coalesce(nullif(trim(display_name), ''), username) AS name"
            " FROM app_users WHERE id = ANY(:ids)"
        ),
        {"ids": numbers},
    ).all()
    return {str(row.id): str(row.name) for row in rows if row.name}


def _job(job: WalmartWfsReportJob, names: dict[str, str] | None = None) -> WfsReportJobRead:
    texts = [
        str(entry.get("text"))[:200]
        for entry in job.warnings or []
        if isinstance(entry, dict) and entry.get("text")
    ]
    return WfsReportJobRead(
        id=job.id,
        store_code=job.store_code,
        report_type=job.report_type,
        period_start=job.period_start,
        period_end=job.period_end,
        origin=job.origin,
        requested_by=job.requested_by,
        requested_by_name=(names or {}).get(job.requested_by),
        status=job.status,
        walmart_status=job.walmart_status,
        error_code=job.error_code,
        warnings=texts[:10],
        file_count=len(job.file_ids or []),
        created_at=job.created_at,
        updated_at=job.updated_at,
        finished_at=job.finished_at,
    )
