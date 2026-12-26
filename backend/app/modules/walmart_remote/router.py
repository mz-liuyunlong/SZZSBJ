"""Store-scoped task API; never exposes Walmart credentials or raw payloads."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.celery_app import INTEGRATION_QUEUE
from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import PREVIEW_PRINCIPAL_ID, Principal
from app.core.permissions import require_any_permission
from app.db.session import get_db_session
from app.integrations.walmart.planner import STORE_ROUTES
from app.integrations.walmart.remote_dispatch import (
    ALLOWED_KEYS,
    STORES,
    DispatchRejected,
)
from app.integrations.walmart.remote_pipeline import approved_stores, authorize_reads, require_v3
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.walmart_remote.models import WalmartRemoteJob
from app.modules.walmart_remote.store_mapping import remote_store_code_for, remote_store_mapping
from app.modules.walmart_remote.tasks import dispatch_remote_job, recover_remote_job
from app.modules.walmart_scf.store_scope import verify_http_store, verify_store_grant

router = APIRouter(prefix="/api/integrations/walmart-remote", tags=["Walmart Remote"])
db = Annotated[Session, Depends(get_db_session)]
scope = Annotated[frozenset[str], Depends(require_source_account_scope)]
REMOTE_PAGE = "page:data-center:walmart-remote:view"
reader = Annotated[Principal, Depends(require_any_permission(REMOTE_PAGE))]
creator = Annotated[
    Principal, Depends(require_any_permission("action:data-center:walmart-remote:create"))
]
recoverer = Annotated[
    Principal, Depends(require_any_permission("action:data-center:walmart-remote:recover"))
]


class CreateJob(BaseModel):
    source_account_ref: str = Field(min_length=1, max_length=128)
    store_id: str = Field(min_length=1, max_length=128)
    request_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    operations: list[str] = Field(min_length=1, max_length=4)


class JobView(BaseModel):
    id: UUID
    source_account_ref: str
    store_id: str
    store_code: str
    operations: list[str]
    status: str
    run_id: str | None
    files_verified: int | None
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


def job_view(item: WalmartRemoteJob) -> JobView:
    return JobView.model_validate({name: getattr(item, name) for name in JobView.model_fields})


class StoreChoice(BaseModel):
    source_account_ref: str
    store_id: str
    store_code: str
    display_name: str
    route_ready: bool
    recovery_ready: bool = False


@router.get("/stores", response_model=SuccessEnvelope[list[StoreChoice], None])
def list_remote_stores(
    request: Request,
    session: db,
    principal: reader,
    account_scope: scope,
) -> SuccessEnvelope[list[StoreChoice], None]:
    """Return persisted, scoped store identities; never guess Walmart store IDs."""
    try:
        mapping = remote_store_mapping()
    except ApiError:
        mapping = {}
    try:
        require_v3()
        approved = approved_stores()
    except DispatchRejected:
        approved = frozenset()
    rows = session.scalars(
        select(LingxingStoreDimension).where(
            LingxingStoreDimension.platform_code == "walmart",
            LingxingStoreDimension.is_sync.is_(True),
            LingxingStoreDimension.source_account_ref.in_(account_scope),
        )
    ).all()
    choices: list[StoreChoice] = []
    for item in rows:
        code = mapping.get(item.store_id)
        if code not in STORES or code not in STORE_ROUTES:
            continue
        if not (item.store_name or "").startswith(code + "-"):
            continue
        try:
            verify_store_grant(principal=principal, session=session, store_id=item.store_id)
        except ApiError:
            continue
        ready = os.getenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED") == "1" and code in approved
        if ready:
            try:
                authorize_reads(code, ALLOWED_KEYS)
            except DispatchRejected:
                ready = False
        choices.append(
            StoreChoice(
                source_account_ref=item.source_account_ref,
                store_id=item.store_id,
                store_code=code,
                display_name=item.store_name or code,
                route_ready=ready,
                recovery_ready=code in approved
                and os.getenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED") == "1"
                and os.getenv("SZZSBJ_WALMART_REMOTE_RECOVERY_ENABLED") == "1",
            )
        )
    choices.sort(key=lambda item: item.store_code)
    return success_response(request, data=choices)


@router.post(
    "/jobs",
    dependencies=[Depends(require_any_permission(REMOTE_PAGE))],
    response_model=SuccessEnvelope[JobView, None],
    responses={
        403: {"model": ErrorEnvelope},
        409: {"model": ErrorEnvelope},
        503: {"model": ErrorEnvelope},
    },
)
def create_job(
    payload: CreateJob,
    request: Request,
    session: db,
    principal: creator,
    account_scope: scope,
) -> SuccessEnvelope[JobView, None]:
    if os.getenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED") != "1":
        raise ApiError(code="REMOTE_COLLECTION_DISABLED", status_code=503)
    try:
        require_v3()
    except DispatchRejected as error:
        raise ApiError(code=str(error), status_code=503) from None
    store = remote_store_code_for(payload.store_id)
    verify_http_store(
        principal=principal,
        session=session,
        source_account_ref=payload.source_account_ref,
        store_id=payload.store_id,
        verified_source_account_scope=account_scope,
        store_code=store,
    )
    if store not in approved_stores():
        raise ApiError(code="REMOTE_STORE_DISABLED", status_code=503)
    if len(set(payload.operations)) != len(payload.operations):
        raise ApiError(code="REMOTE_OPERATION_INVALID", status_code=422)
    if not set(payload.operations) <= ALLOWED_KEYS:
        raise ApiError(code="REMOTE_OPERATION_INVALID", status_code=422)
    if "inbound_shipment_items" in payload.operations and (
        "inbound_shipments" not in payload.operations
        or payload.operations.index("inbound_shipments")
        > payload.operations.index("inbound_shipment_items")
    ):
        raise ApiError(code="REMOTE_SHIPMENT_DEPENDENCY_INVALID", status_code=422)
    current = session.scalar(
        select(WalmartRemoteJob).where(
            WalmartRemoteJob.source_account_ref == payload.source_account_ref,
            WalmartRemoteJob.store_id == payload.store_id,
            WalmartRemoteJob.request_key == payload.request_key,
        )
    )
    if current is not None:
        if current.operations != payload.operations:
            raise ApiError(code="REMOTE_JOB_CONFLICT", status_code=409)
        return success_response(request, data=job_view(current))
    try:
        authorize_reads(store, payload.operations)
    except DispatchRejected as error:
        raise ApiError(code=str(error), status_code=503) from None
    job = WalmartRemoteJob(
        id=uuid4(),
        source_account_ref=payload.source_account_ref,
        store_id=payload.store_id,
        store_code=store,
        request_key=payload.request_key,
        operations=payload.operations,
        requested_by=principal.user_id,
        status="queued",
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    try:
        dispatch_remote_job(job.id)
    except Exception:
        # Reconcile manually; do not auto-dispatch a duplicate job.
        raise ApiError(code="REMOTE_DISPATCH_UNAVAILABLE", status_code=503) from None
    return success_response(request, data=job_view(job))


@router.get("/jobs", response_model=SuccessEnvelope[list[JobView], None])
def list_jobs(
    request: Request,
    session: db,
    principal: reader,
    account_scope: scope,
    limit: int = 50,
    offset: int = 0,
) -> SuccessEnvelope[list[JobView], None]:
    """Read persisted task history within exact source-account and store grants."""
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise ApiError(code="REMOTE_PAGE_INVALID", status_code=422)
    if principal.user_id == PREVIEW_PRINCIPAL_ID:
        raise ApiError(code="REMOTE_SCOPE_DENIED", status_code=403)
    try:
        user_id = int(principal.user_id)
    except (TypeError, ValueError):
        raise ApiError(code="REMOTE_SCOPE_DENIED", status_code=403) from None
    store_scope = RbacRepository(session).resolve_user_data_scope(
        user_id=user_id, scope_type="store"
    )
    if not store_scope or not account_scope:
        return success_response(request, data=[])
    query = select(WalmartRemoteJob).where(WalmartRemoteJob.source_account_ref.in_(account_scope))
    if "*" not in store_scope:
        query = query.where(WalmartRemoteJob.store_id.in_(store_scope))
    rows = session.scalars(
        query.order_by(WalmartRemoteJob.created_at.desc()).offset(offset).limit(limit)
    ).all()
    return success_response(request, data=[job_view(item) for item in rows])


@router.get(
    "/jobs/{job_id}",
    response_model=SuccessEnvelope[JobView, None],
    responses={403: {"model": ErrorEnvelope}, 404: {"model": ErrorEnvelope}},
)
def get_job(
    job_id: UUID,
    request: Request,
    session: db,
    principal: reader,
    account_scope: scope,
) -> SuccessEnvelope[JobView, None]:
    item = session.get(WalmartRemoteJob, job_id)
    if item is None:
        raise ApiError(code="REMOTE_JOB_NOT_FOUND", status_code=404)
    store = remote_store_code_for(item.store_id)
    verify_http_store(
        principal=principal,
        session=session,
        source_account_ref=item.source_account_ref,
        store_id=item.store_id,
        verified_source_account_scope=account_scope,
        store_code=store,
    )
    return success_response(request, data=job_view(item))


@router.post(
    "/jobs/{job_id}/recover",
    dependencies=[Depends(require_any_permission(REMOTE_PAGE))],
    response_model=SuccessEnvelope[JobView, None],
    responses={403: {"model": ErrorEnvelope}, 409: {"model": ErrorEnvelope}},
)
def request_remote_recovery(
    job_id: UUID,
    request: Request,
    session: db,
    principal: recoverer,
    account_scope: scope,
) -> SuccessEnvelope[JobView, None]:
    """Verify the original archive or resume its last trusted V3 page."""
    if (
        os.getenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED") != "1"
        or os.getenv("SZZSBJ_WALMART_REMOTE_RECOVERY_ENABLED") != "1"
    ):
        raise ApiError(code="REMOTE_COLLECTION_DISABLED", status_code=503)
    item = session.get(WalmartRemoteJob, job_id)
    if item is None:
        raise ApiError(code="REMOTE_JOB_NOT_FOUND", status_code=404)
    code = remote_store_code_for(item.store_id)
    verify_http_store(
        principal=principal,
        session=session,
        source_account_ref=item.source_account_ref,
        store_id=item.store_id,
        verified_source_account_scope=account_scope,
        store_code=code,
    )
    if item.status != "needs_review" or not item.run_id:
        raise ApiError(code="REMOTE_RECOVERY_NOT_ALLOWED", status_code=409)
    try:
        require_v3()
    except DispatchRejected as error:
        raise ApiError(code=str(error), status_code=503) from None
    if item.store_code != code or code not in approved_stores():
        raise ApiError(code="REMOTE_STORE_DISABLED", status_code=503)
    try:
        recover_remote_job.apply_async(
            args=(str(item.id),),
            queue=INTEGRATION_QUEUE,
            routing_key=INTEGRATION_QUEUE,
        )
    except Exception:
        raise ApiError(code="REMOTE_RECOVERY_DISPATCH_UNAVAILABLE", status_code=503) from None
    return success_response(request, data=job_view(item))
