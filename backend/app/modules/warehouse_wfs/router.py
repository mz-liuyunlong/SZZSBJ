from dataclasses import asdict
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.config import get_settings
from app.core.permissions import require_permission, require_super_admin
from app.db.session import get_db_session
from app.modules.approvals.service import ApprovalService
from app.modules.iam.global_access import require_global_access
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.warehouse_wfs.automation_service import preview_persisted_wfs_detection
from app.modules.warehouse_wfs.evidence_router import router as evidence_router
from app.modules.warehouse_wfs.schemas import (
    WfsFeeAlertListData,
    WfsFeeAlertMeta,
    WfsFeeAlertQuery,
    WfsFeeArchiveRequestWrite,
    WfsFeeArchiveReviewWrite,
    WfsFeeCaseFollowWrite,
    WfsFeeCaseListData,
    WfsFeeCaseMeta,
    WfsFeeCaseQuery,
    WfsFeeCaseRead,
    WfsFeeCaseWrite,
    WfsFeeDetectionPreviewRead,
    WfsFeeDetectionPreviewWrite,
    WfsFeeLegacyCompareResult,
    WfsFeeLegacySyncResult,
    WfsFeeRecoveredWrite,
)
from app.modules.warehouse_wfs.service import WfsFeeAlertService

router = APIRouter(tags=["WFS-FEE-CASE"])
db_session = Annotated[Session, Depends(get_db_session)]
source_scope = Annotated[frozenset[str], Depends(require_source_account_scope)]
read_principal = Annotated[
    Principal,
    Depends(require_permission("page:warehouse:wfs-fee-alert:view")),
]
follow_principal = Annotated[
    Principal,
    Depends(require_permission("action:warehouse:wfs-fee-alert:follow")),
]
archive_request_principal = Annotated[
    Principal,
    Depends(require_permission("action:warehouse:wfs-fee-alert:archive-request")),
]
review_principal = Annotated[
    Principal,
    Depends(require_permission("action:warehouse:wfs-fee-alert:archive-review")),
]
recover_principal = Annotated[
    Principal,
    Depends(require_permission("action:warehouse:wfs-fee-alert:mark-recovered")),
]
sync_principal = Annotated[
    Principal,
    Depends(require_super_admin),
]
ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}


@router.get(
    "/api/warehouse/wfs-fee-cases",
    response_model=SuccessEnvelope[WfsFeeCaseListData, WfsFeeCaseMeta],
    responses=ERRORS,
)
def list_wfs_fee_cases(
    request: Request,
    query: Annotated[WfsFeeCaseQuery, Query()],
    session: db_session,
    _: read_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[WfsFeeCaseListData, WfsFeeCaseMeta]:
    data, total = WfsFeeAlertService(session).list_cases(query, account_refs)
    return success_response(
        request,
        data=data,
        meta=WfsFeeCaseMeta(page=query.page, page_size=query.page_size, total=total),
    )


@router.get(
    "/api/warehouse/wfs-fee-alerts",
    response_model=SuccessEnvelope[WfsFeeAlertListData, WfsFeeAlertMeta],
    responses=ERRORS,
)
def list_wfs_fee_alerts(
    request: Request,
    query: Annotated[WfsFeeAlertQuery, Query()],
    session: db_session,
    _: read_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[WfsFeeAlertListData, WfsFeeAlertMeta]:
    data, total = WfsFeeAlertService(session).list_alerts(query, account_refs)
    return success_response(
        request,
        data=data,
        meta=WfsFeeAlertMeta(page=query.page, page_size=query.page_size, total=total),
    )


@router.post(
    "/api/warehouse/wfs-fee-alerts/detection-preview",
    response_model=SuccessEnvelope[WfsFeeDetectionPreviewRead, None],
    responses=ERRORS,
)
def preview_wfs_fee_detection(
    request: Request,
    payload: WfsFeeDetectionPreviewWrite,
    session: db_session,
    _: sync_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[WfsFeeDetectionPreviewRead, None]:
    """Preview persisted evidence only; never calls providers or writes cases."""

    try:
        preview = preview_persisted_wfs_detection(
            session,
            settings=get_settings(),
            source_account_refs=account_refs,
            start_date=payload.start_date,
            end_date=payload.end_date,
            store_id=payload.store_id,
        )
    except ValueError:
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=422) from None
    return success_response(
        request,
        data=WfsFeeDetectionPreviewRead(**asdict(preview)),
        meta=None,
    )


@router.post(
    "/api/warehouse/wfs-fee-cases/sync-legacy-preview",
    response_model=SuccessEnvelope[WfsFeeLegacySyncResult, None],
    responses=ERRORS,
)
def preview_sync_legacy_wfs_fee_cases(
    request: Request,
    session: db_session,
    _: Annotated[
        Principal,
        Depends(
            require_global_access(
                "page:warehouse:wfs-fee-alert:view",
                action="action:warehouse:wfs-fee-alert:legacy-preview",
            )
        ),
    ],
) -> SuccessEnvelope[WfsFeeLegacySyncResult, None]:
    result = WfsFeeAlertService(session).sync_legacy_cases(execute=False)
    return success_response(request, data=result, meta=None)


@router.post(
    "/api/warehouse/wfs-fee-cases/sync-legacy-execute",
    response_model=SuccessEnvelope[WfsFeeLegacySyncResult, None],
    responses=ERRORS,
)
def execute_sync_legacy_wfs_fee_cases(
    request: Request,
    session: db_session,
    _: Annotated[
        Principal,
        Depends(
            require_global_access(
                "page:warehouse:wfs-fee-alert:view",
                action="action:warehouse:wfs-fee-alert:legacy-execute",
            )
        ),
    ],
) -> SuccessEnvelope[WfsFeeLegacySyncResult, None]:
    result = WfsFeeAlertService(session).sync_legacy_cases(execute=True)
    return success_response(request, data=result, meta=None)


@router.get(
    "/api/warehouse/wfs-fee-cases/legacy-compare",
    response_model=SuccessEnvelope[WfsFeeLegacyCompareResult, None],
    responses=ERRORS,
)
def compare_legacy_wfs_fee_cases(
    request: Request,
    session: db_session,
    _: sync_principal,
) -> SuccessEnvelope[WfsFeeLegacyCompareResult, None]:
    result = WfsFeeAlertService(session).compare_legacy_cases()
    return success_response(request, data=result, meta=None)


@router.get(
    "/api/warehouse/wfs-fee-cases/{case_id}",
    response_model=SuccessEnvelope[WfsFeeCaseRead, None],
    responses=ERRORS,
)
def get_wfs_fee_case(
    request: Request,
    case_id: UUID,
    session: db_session,
    _: read_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[WfsFeeCaseRead, None]:
    data = WfsFeeAlertService(session).get_case(case_id, account_refs)
    return success_response(request, data=data, meta=None)


@router.put(
    "/api/warehouse/wfs-fee-alerts/{case_id}/case",
    response_model=SuccessEnvelope[dict[str, bool], None],
    responses=ERRORS,
)
def update_wfs_case_compat(
    request: Request,
    case_id: UUID,
    payload: WfsFeeCaseWrite,
    session: db_session,
    principal: follow_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[dict[str, bool], None]:
    WfsFeeAlertService(session).update_case(case_id, payload, account_refs, principal.user_id)
    return success_response(request, data={"updated": True}, meta=None)


@router.post(
    "/api/warehouse/wfs-fee-cases/{case_id}/follow",
    response_model=SuccessEnvelope[dict[str, bool], None],
    responses=ERRORS,
)
def save_wfs_fee_case_follow(
    request: Request,
    case_id: UUID,
    payload: WfsFeeCaseFollowWrite,
    session: db_session,
    principal: follow_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[dict[str, bool], None]:
    WfsFeeAlertService(session).save_follow(case_id, payload, account_refs, principal.user_id)
    return success_response(request, data={"updated": True}, meta=None)


@router.post(
    "/api/warehouse/wfs-fee-cases/{case_id}/archive-request",
    response_model=SuccessEnvelope[dict[str, bool], None],
    responses=ERRORS,
)
def request_wfs_fee_case_archive(
    request: Request,
    case_id: UUID,
    payload: WfsFeeArchiveRequestWrite,
    session: db_session,
    principal: archive_request_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[dict[str, bool], None]:
    ApprovalService(session).submit_wfs(
        case_id,
        reason_type=payload.archive_reason_type,
        reason=payload.archive_reason,
        evidence=payload.archive_evidence,
        account_refs=account_refs,
        actor=principal.user_id,
    )
    return success_response(request, data={"updated": True}, meta=None)


@router.post(
    "/api/warehouse/wfs-fee-cases/{case_id}/archive-review",
    response_model=SuccessEnvelope[dict[str, bool], None],
    responses=ERRORS,
)
def review_wfs_fee_case_archive(
    request: Request,
    case_id: UUID,
    payload: WfsFeeArchiveReviewWrite,
    session: db_session,
    principal: review_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[dict[str, bool], None]:
    raise ApiError(
        code=ErrorCode.INVALID_REQUEST, status_code=409
    )  # Use versioned /api/approvals/{id}/decision
    return success_response(request, data={"updated": True}, meta=None)


@router.post(
    "/api/warehouse/wfs-fee-cases/{case_id}/mark-recovered",
    response_model=SuccessEnvelope[dict[str, bool], None],
    responses=ERRORS,
)
def mark_wfs_fee_case_recovered(
    request: Request,
    case_id: UUID,
    payload: WfsFeeRecoveredWrite,
    session: db_session,
    principal: recover_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[dict[str, bool], None]:
    WfsFeeAlertService(session).mark_recovered(case_id, payload, account_refs, principal.user_id)
    return success_response(request, data={"updated": True}, meta=None)


router.include_router(evidence_router)
