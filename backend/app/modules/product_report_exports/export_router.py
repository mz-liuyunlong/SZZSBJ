"""Shared download endpoints: authenticated page/action/field/account checks and audit."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal, require_principal
from app.db.session import get_db_session
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.new_products.read_source import (
    get_new_product_read_session,
    require_new_product_scope,
)
from app.modules.woocommerce_products.permissions import WooScope, resolve_woo_scope

from .export_core import (
    DISPLAY_TZ,
    LIMITS,
    audit_fingerprint,
    authorize,
    fail,
    make_csv,
    public_catalog,
    selected_fields,
)
from .export_service import ExportPayload, clearance_rows, new_product_rows, validated

router = APIRouter(prefix="/api/report-exports", tags=["Product Report Exports"])
DB = Annotated[Session, Depends(get_db_session)]
Source = Annotated[Session, Depends(get_new_product_read_session)]
NPAccounts = Annotated[frozenset[str], Depends(require_new_product_scope)]
ClearanceAccounts = Annotated[frozenset[str], Depends(require_source_account_scope)]
Auth = Annotated[Principal, Depends(require_principal)]
Report = Literal[
    "performance", "tracking", "sku-progress", "clearance-analysis", "clearance-management"
]


@router.get("/{report}/columns", response_model=SuccessEnvelope[dict, None])
def columns(report: Report, request: Request, principal: Auth):
    return success_response(request, data=public_catalog(principal, report))


def audit(db, request, actor, report, data):
    RbacRepository(db).append_audit_event(
        actor_user_id=actor,
        event_type="report_export",
        target_type="report",
        target_key=report,
        before=None,
        after=data,
        request_id=get_request_id(request),
        request_ip=request.client.host if request.client else None,
        user_agent=request.headers.get("User-Agent"),
    )
    db.commit()


def download(report, request, payload, db, principal, accounts, fetch):
    actor = authorize(principal, report)
    evidence = {
        "scope_accounts": sorted(accounts),
        "filter_sha256": audit_fingerprint(payload.filters),
        "columns": payload.columns,
    }
    try:
        fields = selected_fields(principal, report, payload.columns)
        query = validated(report, payload.filters)
        result = []
        for row in fetch(query, {f.key for f in fields}):
            result.append(row)
            if len(result) > LIMITS[report]:
                fail("REPORT_EXPORT_LIMIT", "超过导出行数上限，请缩小范围")
        content = make_csv(result, fields)
        if len(content) > 30 * 1024 * 1024:
            fail("REPORT_EXPORT_LIMIT", "导出文件超过30MB，请缩小范围")
        filename = f"{report}-{datetime.now(DISPLAY_TZ).strftime('%Y%m%d-%H%M%S')}.csv"
        audit(
            db,
            request,
            actor,
            report,
            {
                **evidence,
                "status": "success",
                "rows": len(result),
                "file": filename,
                "bytes": len(content),
            },
        )
    except Exception as exc:
        db.rollback()
        # Audit errors must not yield a successful download without the audit record.
        audit(
            db,
            request,
            actor,
            report,
            {
                **evidence,
                "status": "failed",
                "error": exc.code if isinstance(exc, ApiError) else type(exc).__name__,
            },
        )
        raise
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/new-products/{report}", response_class=Response)
def new_products(
    report: Literal["performance", "tracking", "sku-progress"],
    request: Request,
    payload: ExportPayload,
    db: DB,
    source: Source,
    principal: Auth,
    accounts: NPAccounts,
    woo_scope: Annotated[WooScope, Depends(resolve_woo_scope)],
):
    return download(
        report,
        request,
        payload,
        db,
        principal,
        accounts,
        lambda query, selected: new_product_rows(
            report, db, source, accounts, query, selected, woo_store_ids=woo_scope.stores
        ),
    )


@router.post("/clearance/{report}", response_class=Response)
def clearance(
    report: Literal["clearance-analysis", "clearance-management"],
    request: Request,
    payload: ExportPayload,
    db: DB,
    principal: Auth,
    accounts: ClearanceAccounts,
):
    return download(
        report,
        request,
        payload,
        db,
        principal,
        accounts,
        lambda query, selected: clearance_rows(report, db, accounts, principal, query, selected),
    )
