"""Warehouse WFS evidence inspection; deliberately admin-only and read-only."""
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.api import ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_super_admin
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.warehouse_wfs.evidence_schemas import (
    EvidenceMeta,
    EvidencePage,
    EvidenceQuery,
    FeeEvidenceData,
    FeeEvidenceQuery,
    FeeSnapshotsData,
    RawEvidenceData,
    RawEvidenceDetail,
    RawTransactionData,
)
from app.modules.warehouse_wfs.evidence_service import WfsEvidenceService

router = APIRouter()
admin = Annotated[Principal, Depends(require_super_admin)]
scope = Annotated[frozenset[str], Depends(require_source_account_scope)]
db = Annotated[Session, Depends(get_db_session)]
ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}


@router.get(
    "/api/warehouse/wfs-fee-evidence/orders",
    operation_id="listWfsFeeEvidenceOrders",
    response_model=SuccessEnvelope[FeeEvidenceData, EvidenceMeta],
    responses=ERRORS,
)
def list_orders(request: Request, query: Annotated[FeeEvidenceQuery, Query()],
                session: db, _: admin, account_refs: scope
                ) -> SuccessEnvelope[FeeEvidenceData, EvidenceMeta]:
    data, meta = WfsEvidenceService(session).fees(query, account_refs)
    return success_response(request, data=data, meta=meta)


@router.get(
    "/api/warehouse/wfs-fee-evidence/orders/{fact_id}/snapshots",
    operation_id="listWfsFeeEvidenceSnapshots",
    response_model=SuccessEnvelope[FeeSnapshotsData, EvidenceMeta],
    responses=ERRORS,
)
def list_snapshots(request: Request, fact_id: UUID, query: Annotated[EvidencePage, Query()],
                   session: db, _: admin, account_refs: scope
                   ) -> SuccessEnvelope[FeeSnapshotsData, EvidenceMeta]:
    data, meta = WfsEvidenceService(session).snapshots(fact_id, query, account_refs)
    return success_response(request, data=data, meta=meta)


@router.get(
    "/api/warehouse/wfs-fee-evidence/raw-pages",
    operation_id="listWfsFeeEvidenceRawPages",
    response_model=SuccessEnvelope[RawEvidenceData, EvidenceMeta],
    responses=ERRORS,
)
def list_raw_pages(request: Request, query: Annotated[EvidenceQuery, Query()],
                   session: db, _: admin, account_refs: scope
                   ) -> SuccessEnvelope[RawEvidenceData, EvidenceMeta]:
    data, meta = WfsEvidenceService(session).raw_pages(query, account_refs)
    return success_response(request, data=data, meta=meta)


@router.get(
    "/api/warehouse/wfs-fee-evidence/raw-pages/{ref_id}",
    operation_id="getWfsFeeEvidenceRawPage",
    response_model=SuccessEnvelope[RawEvidenceDetail, None],
    responses=ERRORS,
)
def get_raw_page(request: Request, ref_id: UUID, session: db, _: admin,
                 account_refs: scope) -> SuccessEnvelope[RawEvidenceDetail, None]:
    return success_response(
        request, data=WfsEvidenceService(session).raw_detail(ref_id, account_refs)
    )


@router.get(
    "/api/warehouse/wfs-fee-evidence/raw-transactions",
    operation_id="listWfsFeeEvidenceRawTransactions",
    response_model=SuccessEnvelope[RawTransactionData, EvidenceMeta],
    responses=ERRORS,
)
def list_raw_transactions(request: Request, query: Annotated[EvidenceQuery, Query()],
                          session: db, _: admin, account_refs: scope
                          ) -> SuccessEnvelope[RawTransactionData, EvidenceMeta]:
    data, meta = WfsEvidenceService(session).raw_transactions(query, account_refs)
    return success_response(request, data=data, meta=meta)
