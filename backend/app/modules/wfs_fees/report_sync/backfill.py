"""Explicit Task Center scopes. Preview and execution use the same decisions."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, StringConstraints
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.modules.data_pages.store_names import store_names
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.schemas import Reason, StrictSchema
from app.modules.integration_sync.walmart_wfs_fee_catalog import WALMART_WFS_FEE_SYNC_SPEC
from app.modules.wfs_fees.report_models import ACTIVE_STATUSES, WalmartWfsReportJob
from app.modules.wfs_fees.report_sync import storage_periods, store_route
from app.modules.wfs_fees.report_sync.planner import DONE_OK, NEEDS_PERSON, submission_ready_at
from app.modules.wfs_fees.service import SOURCE_REF

StoreId = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
Report = Literal["SETTLEMENT", "WFS_STORAGE_FEE"]
LA = ZoneInfo("America/Los_Angeles")


class Settlement(StrictSchema):
    start: date
    end: date


class StoragePeriod(Settlement):
    store_id: StoreId


class StorageOption(StoragePeriod):
    state: storage_periods.State


class Selection(StrictSchema):
    store_ids: Annotated[list[StoreId], Field(min_length=1, max_length=100)]
    settlement: Settlement | None = None
    storage_periods: list[StoragePeriod] = Field(default_factory=list, max_length=200)


class Target(StrictSchema):
    store_id: StoreId
    store_code: str
    report_type: Report
    start: date
    end: date


class Submit(Selection):
    idempotency_key: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None
    reason: Reason
    confirmed: Annotated[list[Target], Field(min_length=1, max_length=200)]


class PreviewRow(Target):
    action: Literal["check_provider", "resume", "imported", "empty", "conflict", "review"]


class Options(StrictSchema):
    store_names: dict[str, str] = Field(default_factory=dict)
    storage_periods: list[StorageOption] = Field(default_factory=list)
    stores: dict[str, str]
    diagnostic: str | None
    schedule_cron: str | None


def display_options(
    session: Session, config: IntegrationSyncConfig, actor: str, now: datetime
) -> Options:
    result = options(session, config, actor)
    if not result.stores:
        return result
    result.store_names = store_names(session, result.stores, source_account_ref=SOURCE_REF)
    states = storage_periods.states(session, list(result.stores), now.astimezone(LA).date())
    result.storage_periods = [
        StorageOption(store_id=store, start=a, end=b, state=state)
        for (store, a, b), state in sorted(states.items(), reverse=True)
    ]
    return result


def ranges(selection: Selection, now: datetime) -> list[tuple[Report, date, date]]:
    today = now.astimezone(LA).date()
    result: list[tuple[Report, date, date]] = []
    if settlement := selection.settlement:
        if not 0 <= (settlement.end - settlement.start).days < 45 or settlement.end >= today:
            raise ApiError(code="WFS_REPORT_INVALID_SETTLEMENT_RANGE", status_code=422)
        result.append(("SETTLEMENT", settlement.start, settlement.end))
    if any(p.end >= today or p.start > p.end for p in selection.storage_periods):
        raise ApiError(code="WFS_REPORT_INVALID_STORAGE_PERIOD", status_code=422)
    if (not result and not selection.storage_periods) or len(set(selection.store_ids)) != len(
        selection.store_ids
    ):
        raise ApiError(code="WFS_REPORT_SELECTION_REQUIRED", status_code=422)
    return result


def checked_config(
    session: Session, config_id: UUID, refs: frozenset[str]
) -> IntegrationSyncConfig:
    config = session.scalar(
        select(IntegrationSyncConfig)
        .where(
            IntegrationSyncConfig.id == config_id,
            IntegrationSyncConfig.source_account_ref.in_(refs),
        )
        .execution_options(populate_existing=True)
    )
    interface = (
        session.get(IntegrationInterface, config.interface_id, populate_existing=True)
        if config
        else None
    )
    if (
        not config
        or not interface
        or (interface.provider, interface.interface_key, interface.handler_key)
        != (
            "walmart",
            WALMART_WFS_FEE_SYNC_SPEC.interface_key,
            WALMART_WFS_FEE_SYNC_SPEC.handler_key,
        )
    ):
        raise ApiError(code="NOT_FOUND", status_code=404)
    if not config.is_enabled or not interface.outbound_enabled:
        raise ApiError(code="SYNC_INTERFACE_DISABLED", status_code=409)
    return config


def store_grants(session: Session, actor: str, source: str, permission: str) -> set[str]:
    repo = RbacRepository(session)
    uid = int(actor) if actor.isascii() and actor.isdigit() else None
    user = repo.get_user(uid) if uid is not None else None
    if uid is None or not user or not user["is_active"]:
        return set()
    if user["is_super_admin"]:
        return {"*"}
    if permission not in repo.permissions_for_roles(repo.user_role_keys(uid)):
        return set()
    sources = repo.resolve_user_data_scope(user_id=uid, scope_type="source_account")
    if not {source, "*"}.intersection(sources):
        return set()
    return repo.resolve_user_data_scope(user_id=uid, scope_type="finance_store")


def actor_stores(
    session: Session, actor: str, source: str, stores: dict[str, str]
) -> dict[str, str]:
    grants = store_grants(session, actor, source, "action:data-center:task-center:execute")
    return {k: v for k, v in stores.items() if "*" in grants or k in grants}


def options(session: Session, config: IntegrationSyncConfig, actor: str) -> Options:
    grants = store_grants(
        session, actor, config.source_account_ref, "action:data-center:task-center:execute"
    )
    stores, diagnostic = store_route.runnable_stores()
    allowed = {key: code for key, code in stores.items() if key in grants or "*" in grants}
    if not grants:
        diagnostic = "DATA_SCOPE_DENIED"
    elif stores and not allowed:
        diagnostic = "WFS_REPORT_GRANTED_STORES_NOT_READY"
    return Options(
        stores=allowed,
        diagnostic=diagnostic or (None if allowed else "DATA_SCOPE_DENIED"),
        schedule_cron=config.schedule_cron if config.schedule_enabled else None,
    )


def targets(selection: Selection, available: Options, now: datetime) -> list[Target]:
    if available.diagnostic:
        raise ApiError(
            code=available.diagnostic,
            status_code=403 if available.diagnostic == "DATA_SCOPE_DENIED" else 409,
        )
    if not set(selection.store_ids).issubset(available.stores):
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    windows = ranges(selection, now)
    available_periods = {(p.store_id, p.start, p.end) for p in available.storage_periods}
    requested = {(p.store_id, p.start, p.end) for p in selection.storage_periods}
    if any(store not in selection.store_ids for store, _, _ in requested):
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    if len(requested) != len(selection.storage_periods) or not requested <= available_periods:
        raise ApiError(code="WFS_REPORT_INVALID_STORAGE_PERIOD", status_code=422)
    if len(requested) + len(windows) * len(selection.store_ids) > 200:
        raise ApiError(code="WFS_REPORT_SELECTION_REQUIRED", status_code=422)
    return [
        Target(
            store_id=store,
            store_code=available.stores[store],
            report_type=kind,
            start=start,
            end=end,
        )
        for store in sorted(selection.store_ids)
        for kind, start, end in windows
        + [("WFS_STORAGE_FEE", a, b) for sid, a, b in sorted(requested) if sid == store]
    ]


def decide(session: Session, target: Target) -> tuple[PreviewRow, WalmartWfsReportJob | None]:
    jobs = WalmartWfsReportJob
    history = session.scalars(
        select(jobs)
        .where(
            jobs.source_account_ref == SOURCE_REF,
            jobs.store_id == target.store_id,
            jobs.report_type == target.report_type,
            or_(
                jobs.status.in_(ACTIVE_STATUSES),
                (jobs.period_start == target.start) & (jobs.period_end == target.end),
            ),
        )
        .order_by(jobs.created_at.desc(), jobs.id)
    ).all()
    action = "check_provider"
    match = None
    for job in history:
        exact = job.period_start == target.start and job.period_end == target.end
        if job.store_code != target.store_code:
            action, match = "review", job
            break
        if exact and job.status in DONE_OK:
            action, match = job.status, job
            break
        if exact and (
            job.status == "pii_blocked"
            or job.error_code in NEEDS_PERSON
            or job.error_code == "WFS_REPORT_LIST_INCOMPLETE"
        ):
            action, match = "review", job
            break
        if job.status in ACTIVE_STATUSES:
            if target.report_type == "WFS_STORAGE_FEE" and (
                job.period_end < target.start or job.period_start > target.end
            ):
                continue
            action, match = ("resume" if exact else "conflict"), job
    return PreviewRow(**target.model_dump(), action=action), match


def snapshot(session: Session, run: IntegrationSyncRun) -> list[Target]:
    items = IntegrationSyncRepository(session).list_work_items_for_run(run.id)
    if not items or len(items) != run.work_items_total:
        raise ApiError(code="WFS_REPORT_SELECTION_REQUIRED", status_code=409)
    targets = []
    for item in items:
        params = dict(item.request_safe_params)
        params.pop("auto_follow_up", None)
        targets.append(Target.model_validate(params))
    return targets


def authorize_targets(
    session: Session, run: IntegrationSyncRun, selected: list[Target], stores: dict[str, str]
) -> None:
    allowed = actor_stores(session, run.requested_by or "", run.source_account_ref, stores)
    if any(allowed.get(t.store_id) != t.store_code for t in selected):
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)


def full_pull_allowed(session: Session, actor: str, source: str) -> bool:
    # A full manual tick may claim jobs for any configured store.
    return all(
        "*" in store_grants(session, actor, source, key)
        for key in (
            "page:finance:wfs-fees:view",
            "action:finance:wfs-fees:sync",
            "field:finance:wfs-fees:amount",
        )
    )


def scoped_step_block(session: Session, job: WalmartWfsReportJob) -> str | None:
    if job.last_run_id is None:
        if job.origin == "manual" and not full_pull_allowed(
            session, job.requested_by or "", job.source_account_ref
        ):
            return "DATA_SCOPE_DENIED"
        return None
    run = session.get(IntegrationSyncRun, job.last_run_id)
    if run is None or run.config_id is None:
        return "DATA_SCOPE_DENIED"
    try:
        checked_config(session, run.config_id, frozenset({run.source_account_ref}))
    except ApiError as error:
        return str(error.code)
    allowed = actor_stores(
        session, run.requested_by or "", run.source_account_ref, store_route.eligible_stores()
    )
    return None if allowed.get(job.store_id) == job.store_code else "DATA_SCOPE_DENIED"


def lock_planning(session: Session, interface_id: UUID) -> None:
    # All configurations for this report family share the same report history.
    session.execute(
        select(IntegrationInterface.id)
        .where(IntegrationInterface.id == interface_id)
        .with_for_update()
    ).one()


def require_missing_storage(session: Session, selected: list[Target], now: datetime) -> None:
    keys = {(t.store_id, t.start, t.end) for t in selected if t.report_type == "WFS_STORAGE_FEE"}
    if not keys:
        return
    states = storage_periods.states(
        session, sorted({k[0] for k in keys}), now.astimezone(LA).date()
    )
    if any(states.get(key) != "missing" for key in keys):
        raise ApiError(code="WFS_REPORT_PREVIEW_CHANGED", status_code=409)


def prepare_jobs(
    session: Session, run: IntegrationSyncRun, selected: list[Target], now: datetime
) -> tuple[list[UUID], int]:
    require_missing_storage(session, selected, now)
    ids: list[UUID] = []
    created = 0
    for target in selected:
        row, job = decide(session, target)
        if row.action in ("conflict", "review"):
            raise ApiError(code="WFS_REPORT_RANGE_BLOCKED", status_code=409)
        if row.action == "check_provider":
            job = WalmartWfsReportJob(
                source_account_ref=SOURCE_REF,
                store_id=target.store_id,
                store_code=target.store_code,
                report_type=target.report_type,
                period_start=target.start,
                period_end=target.end,
                origin="manual",
                requested_by=run.requested_by,
                status="queued",
                next_action_at=submission_ready_at(target.report_type, target.end, now),
                created_at=now,
                updated_at=now,
            )
            created += 1
            session.add(job)
        if job is not None:
            if row.action not in DONE_OK:
                job.last_run_id = run.id
            session.flush()
            ids.append(job.id)
    return ids, created
