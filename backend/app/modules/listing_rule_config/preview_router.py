"""Explicitly gated read-only Listing evidence preview."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.config import AppEnvironment, get_settings
from app.core.permissions import require_any_permission, require_permission
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.listing_rule_config.calculation_cycle import resolve_listing_cycle
from app.modules.listing_rule_config.models import (
    ListingEvaluationRun,
    ListingEvaluationSnapshot,
    ListingGradeFollowUpTask,
)
from app.modules.listing_rule_config.preview import (
    ListingEvaluationPreview,
    ListingEvaluationPreviewService,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/listings", tags=["Listing Evaluation Preview"])
DB = Annotated[Session, Depends(get_db_session)]
scope = Annotated[frozenset[str], Depends(require_source_account_scope)]
view = Depends(require_permission("page:products:listing-management:view"))
follow_up_writer = Annotated[
    Principal, Depends(require_permission("action:products:listing-management:manage-followups"))
]


@router.get(
    "/evaluation-preview",
    response_model=SuccessEnvelope[ListingEvaluationPreview, dict[str, str]],
    responses={
        403: {"model": ErrorEnvelope},
        404: {"model": ErrorEnvelope},
        503: {"model": ErrorEnvelope},
    },
    dependencies=[view],
)
def get_evaluation_preview(
    request: Request,
    session: DB,
    account_refs: scope,
    listing_id: UUID,
    cutoff_la: Annotated[date | None, Query()] = None,
):
    """Never run against a production DB without a separately enabled flag."""
    if not get_settings().listing_evaluation_preview_enabled:
        raise ApiError(
            code="LISTING_EVALUATION_PREVIEW_DISABLED",
            status_code=503,
            message="真实数据试算尚未授权启用",
        )
    latest = resolve_listing_cycle(session, now=datetime.now(UTC), manual=True).cutoff_date_la
    cutoff = cutoff_la or latest
    if cutoff > latest or cutoff < latest - timedelta(days=45):
        raise ApiError(
            code="LISTING_EVALUATION_CUTOFF_OUT_OF_RANGE",
            status_code=422,
            message="仅允许查询最近45天以内的已结束LA业务日期",
        )
    data = ListingEvaluationPreviewService(session).evaluate_calendar(
        listing_id=listing_id, account_refs=account_refs, cutoff=cutoff
    )
    return success_response(request, data=data, meta={"source": "read_only_diagnostic"})


class ListingEvaluationBatchRequest(BaseModel):
    """Bound the diagnostic batch to avoid accidental production-size fan-out."""

    listing_ids: list[UUID] = Field(min_length=1, max_length=50)
    cutoff_la: date | None = None
    explain_current: bool = False


class ListingEvaluationBatchData(BaseModel):
    items: list[ListingEvaluationPreview]
    total: int
    failures: dict[UUID, str] = Field(default_factory=dict)


@router.post(
    "/evaluation-preview/batch",
    response_model=SuccessEnvelope[ListingEvaluationBatchData, dict[str, str]],
    responses={
        403: {"model": ErrorEnvelope},
        404: {"model": ErrorEnvelope},
        503: {"model": ErrorEnvelope},
    },
    dependencies=[view],
)
def get_evaluation_preview_batch(
    request: Request,
    payload: ListingEvaluationBatchRequest,
    session: DB,
    account_refs: scope,
):
    """Current explanations are normal scoped reads; explicit trial stays gated."""
    if not payload.explain_current and not get_settings().listing_evaluation_preview_enabled:
        raise ApiError(
            code="LISTING_EVALUATION_PREVIEW_DISABLED",
            status_code=503,
            message="真实数据试算尚未授权启用",
        )
    latest = resolve_listing_cycle(session, now=datetime.now(UTC), manual=True).cutoff_date_la
    cutoff = payload.cutoff_la or latest
    if cutoff > latest or cutoff < latest - timedelta(days=45):
        raise ApiError(
            code="LISTING_EVALUATION_CUTOFF_OUT_OF_RANGE",
            status_code=422,
            message="仅允许查询最近45天以内的已结束LA业务日期",
        )
    if len(set(payload.listing_ids)) != len(payload.listing_ids):
        raise ApiError(
            code="LISTING_EVALUATION_DUPLICATE_IDS",
            status_code=422,
            message="批量试算不能包含重复Listing",
        )
    evaluator = ListingEvaluationPreviewService(session)
    if payload.explain_current:
        if cutoff != latest:
            raise ApiError(
                code="LISTING_EVALUATION_CUTOFF_OUT_OF_RANGE",
                status_code=422,
                message="当前判定说明只支持最新已结束业务日",
            )
        items: list[ListingEvaluationPreview] = []
        failures: dict[UUID, str] = {}
        for listing_id in payload.listing_ids:
            try:
                with session.begin_nested():
                    item = evaluator.explain(
                        listing_id=listing_id, account_refs=account_refs, cutoff=cutoff
                    )
                items.append(item)
            except ApiError as exc:
                failures[listing_id] = exc.code
            except Exception as exc:
                logger.warning("Listing explanation failed: %s", type(exc).__name__)
                failures[listing_id] = "LISTING_DIAGNOSTIC_READ_FAILED"
        return success_response(
            request,
            data=ListingEvaluationBatchData(items=items, total=len(items), failures=failures),
            meta={"source": "read_only_current_explanation"},
        )
    items = [
        evaluator.evaluate_calendar(listing_id=listing_id, account_refs=account_refs, cutoff=cutoff)
        for listing_id in payload.listing_ids
    ]
    return success_response(
        request,
        data=ListingEvaluationBatchData(items=items, total=len(items)),
        meta={"source": "read_only_diagnostic"},
    )


class ListingEvaluationRunItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    schedule_date_cn: date
    cutoff_date_la: date
    status: str
    rule_version: int
    total_listings: int
    processed_listings: int
    grade_candidate_count: int
    lifecycle_candidate_count: int
    blocked_count: int
    attempt_count: int
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None


class ListingEvaluationRunList(BaseModel):
    items: list[ListingEvaluationRunItem]
    total: int


class ListingFollowUpItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    snapshot_id: UUID
    listing_id: UUID
    store_id: str
    item_id: str
    msku: str | None
    grade: str
    cutoff_date_la: date
    due_date_cn: date
    owner_ref: str | None
    status: str
    resolved_at: datetime | None
    resolution_note: str | None


class ListingFollowUpList(BaseModel):
    items: list[ListingFollowUpItem]
    total: int


@router.get(
    "/evaluation-runs",
    response_model=SuccessEnvelope[ListingEvaluationRunList, dict[str, str]],
    dependencies=[view],
)
def list_evaluation_runs(
    request: Request,
    session: DB,
    account_refs: scope,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    scoped = exists(
        select(ListingEvaluationSnapshot.id).where(
            ListingEvaluationSnapshot.run_id == ListingEvaluationRun.id,
            ListingEvaluationSnapshot.source_account_ref.in_(account_refs),
        )
    )
    rows = list(
        session.scalars(
            select(ListingEvaluationRun)
            .where(scoped)
            .order_by(ListingEvaluationRun.schedule_date_cn.desc())
            .limit(limit)
        ).all()
    )
    count = (
        session.scalar(select(func.count()).select_from(ListingEvaluationRun).where(scoped)) or 0
    )
    return success_response(
        request,
        data=ListingEvaluationRunList(
            items=[ListingEvaluationRunItem.model_validate(row) for row in rows],
            total=count,
        ),
        meta={"source": "read_only_diagnostic"},
    )


@router.get(
    "/evaluation-followups",
    response_model=SuccessEnvelope[ListingFollowUpList, dict[str, str]],
    dependencies=[view],
)
def list_evaluation_followups(
    request: Request,
    session: DB,
    account_refs: scope,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    rows = list(
        session.scalars(
            select(ListingGradeFollowUpTask)
            .where(ListingGradeFollowUpTask.source_account_ref.in_(account_refs))
            .order_by(
                ListingGradeFollowUpTask.due_date_cn.asc(),
                ListingGradeFollowUpTask.created_at.desc(),
            )
            .limit(limit)
        ).all()
    )
    count = (
        session.scalar(
            select(func.count())
            .select_from(ListingGradeFollowUpTask)
            .where(ListingGradeFollowUpTask.source_account_ref.in_(account_refs))
        )
        or 0
    )
    return success_response(
        request,
        data=ListingFollowUpList(
            items=[ListingFollowUpItem.model_validate(row) for row in rows],
            total=count,
        ),
        meta={"source": "published_grade_followups"},
    )


class ListingFollowUpUpdateRequest(BaseModel):
    status: Literal["in_progress", "completed", "canceled"]
    resolution_note: str | None = Field(default=None, max_length=1000)


@router.patch(
    "/evaluation-followups/{task_id}",
    dependencies=[Depends(require_any_permission("page:products:listing-management:view"))],
    response_model=SuccessEnvelope[ListingFollowUpItem, dict[str, str]],
    responses={403: {"model": ErrorEnvelope}, 404: {"model": ErrorEnvelope}},
)
def update_evaluation_followup(
    request: Request,
    task_id: UUID,
    payload: ListingFollowUpUpdateRequest,
    session: DB,
    account_refs: scope,
    principal: follow_up_writer,
):
    """Update a scoped C/D task with an auditable completion note."""
    task = session.scalar(
        select(ListingGradeFollowUpTask).where(
            ListingGradeFollowUpTask.id == task_id,
            ListingGradeFollowUpTask.source_account_ref.in_(account_refs),
        )
    )
    if task is None:
        raise ApiError(code="LISTING_FOLLOWUP_NOT_FOUND", status_code=404)
    note = (payload.resolution_note or "").strip()
    if payload.status == "completed" and len(note) < 3:
        raise ApiError(
            code="LISTING_FOLLOWUP_RESOLUTION_NOTE_REQUIRED",
            status_code=422,
            message="完成C/D检查前必须填写处理说明",
        )
    task.status = payload.status
    task.resolution_note = note or None
    task.resolved_at = datetime.now(UTC) if payload.status in {"completed", "canceled"} else None
    task.resolved_by = principal.user_id if task.resolved_at is not None else None
    task.updated_at = datetime.now(UTC)
    session.commit()
    session.refresh(task)
    return success_response(
        request,
        data=ListingFollowUpItem.model_validate(task),
        meta={"source": "published_grade_followups"},
    )


class ListingEvaluationPreviewRead(BaseModel):
    """V3 candidate and blockers, never the authoritative published grade."""

    listing_id: UUID
    rule_version: int
    cutoff_la: date
    scheduled_at: datetime
    current_stage: str | None
    current_grade: str | None
    candidate_stage: str | None
    candidate_grade: str | None
    grade_on_stage: str | None
    proposed_stage: str | None
    proposed_grade: str | None
    grade_action: Literal["publish", "clear", "keep", "workflow_pending"]
    stage_reason: str
    grade_reason: str
    weighted_daily_qty: Decimal | None
    short_valid: int
    medium_valid: int
    short_profit: Decimal | None
    medium_profit: Decimal | None
    weighted_margin: Decimal | None
    startup_valid_days: int | None
    repair_valid_days: int | None
    consecutive_low_stock_days: int
    inferred_stock_days: int
    workflow_event: str | None
    workflow_stage: str | None
    workflow_action: str
    workflow_reason: str | None
    blockers: list[str]
    publication_allowed: Literal[False] = False


@router.get(
    "/evaluation-candidate-preview",
    response_model=SuccessEnvelope[ListingEvaluationPreviewRead, dict[str, str]],
    responses={
        403: {"model": ErrorEnvelope},
        404: {"model": ErrorEnvelope},
        503: {"model": ErrorEnvelope},
    },
    dependencies=[view],
)
def get_evaluation_candidate_preview(
    request: Request, session: DB, account_refs: scope, listing_id: UUID
):
    """Local-only, permission-scoped read. Pin the same cycle as task center."""
    from app.modules.listing_rule_config.calculation_cycle import resolve_listing_cycle
    from app.modules.listing_rule_config.evaluation_cycle import inspect_listing

    settings = get_settings()
    if settings.app_env != AppEnvironment.LOCAL or not settings.listing_evaluation_preview_enabled:
        raise ApiError(
            code="LISTING_V3_PREVIEW_DISABLED", status_code=503, message="V3本地只读试算尚未启用"
        )
    try:
        cycle = resolve_listing_cycle(session, now=datetime.now(UTC), manual=True)
    except RuntimeError as exc:
        raise ApiError(
            code="LISTING_V3_CYCLE_UNAVAILABLE", status_code=503, message="当前规则计算周期尚未就绪"
        ) from exc
    data = ListingEvaluationPreviewRead.model_validate(
        inspect_listing(session, listing_id=listing_id, account_refs=account_refs, cycle=cycle)
    )
    return success_response(request, data=data, meta={"source": "v3_local_read_only_diagnostic"})
