"""Read-only Walmart pages. Resolve account and store boundaries before any remote call."""

import csv
import os
import zipfile
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select

from app.core.api import ApiError, ErrorCode, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_permission, require_super_admin
from app.db.session import get_session_factory
from app.integrations.walmart.gateway import (
    Actor,
    GatewayError,
    public_execution_mode,
    reviewed_store_id_map,
)
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.walmart_scf.persistence import build_production_gateway
from app.modules.walmart_scf.store_scope import DbSession, SourceScope, verify_http_store
from app.modules.warehouse_storage_fee.reports import ReportReader
from app.modules.warehouse_storage_fee.storage import read_storage

router = APIRouter(prefix="/api/walmart-views", tags=["Walmart reports"])
ProductUser = Annotated[
    Principal, Depends(require_permission("page:products:walmart-products:view"))
]
FeeUser = Annotated[Principal, Depends(require_super_admin)]
Result = SuccessEnvelope[dict[str, Any], None]


def _stores(
    session: DbSession, scope: SourceScope, principal: Principal, selected: str | None
) -> list[str]:
    mapping = reviewed_store_id_map()
    if not mapping:
        raise ApiError(code="WALMART_SHARED_GATEWAY_REQUIRED", status_code=503)
    result = []
    for store_id, code in mapping.items():
        if selected is not None and selected != code:
            continue
        accounts = session.scalars(
            select(LingxingStoreDimension.source_account_ref).where(
                LingxingStoreDimension.store_id == store_id,
                LingxingStoreDimension.platform_code == "walmart",
                LingxingStoreDimension.is_sync.is_(True),
                LingxingStoreDimension.source_account_ref.in_(scope),
            )
        ).all()
        if len(accounts) != 1:
            continue
        try:
            verify_http_store(
                session=session,
                principal=principal,
                store_id=store_id,
                source_account_ref=accounts[0],
                store_code=code,
                verified_source_account_scope=scope,
            )
        except ApiError as exc:
            if exc.status_code != 403:
                raise
            continue
        result.append(code)
    if not result:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    return sorted(result)


def _load(
    request: Request,
    response: Response,
    session: DbSession,
    scope: SourceScope,
    principal: Principal,
    store: str | None,
    kind: str,
    skus: list[str] | None = None,
) -> Result:
    response.headers["Cache-Control"] = "no-store"
    try:
        stores = _stores(session, scope, principal, store)
        if store is None:
            return success_response(request, data={"stores": stores})
        if store not in stores:
            raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
        if kind in {"fees", "specifications"}:
            store_id = next(key for key, value in reviewed_store_id_map().items() if value == store)
            data = read_storage(
                session, scope, store_id, store, specs_only=kind == "specifications"
            )
            return success_response(request, data=data)
        if public_execution_mode(os.environ) == "legacy":
            raise ApiError(code="WALMART_SHARED_GATEWAY_REQUIRED", status_code=503)
        actor = Actor.from_principal(principal, store_codes={store})
        reader = ReportReader(build_production_gateway(get_session_factory()), actor, store)
        if kind == "quality" and skus:
            data = reader.quality(skus)
        elif kind == "promotions":
            data = reader.promotions()
        else:
            data = reader.products()
    except GatewayError as exc:
        if exc.code in {"WALMART_STORE_NOT_AUTHORIZED", "WALMART_PERMISSION_DENIED"}:
            raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403) from None
        raise ApiError(code="WALMART_GATEWAY_READ_FAILED", status_code=502) from None
    except (KeyError, TypeError, ValueError, zipfile.BadZipFile, csv.Error):
        raise ApiError(code="WALMART_REPORT_UNAVAILABLE", status_code=502) from None
    return success_response(request, data=data)


@router.get("/products", operation_id="getWalmartGatewayProducts")
def products(
    request: Request,
    response: Response,
    session: DbSession,
    scope: SourceScope,
    principal: ProductUser,
    store: str | None = None,
    kind: Literal["items", "promotions"] = "items",
) -> Result:
    return _load(request, response, session, scope, principal, store, kind)


@router.get("/storage-fees", operation_id="getWalmartGatewayStorageFees")
def fees(
    request: Request,
    response: Response,
    session: DbSession,
    scope: SourceScope,
    principal: FeeUser,
    store: str | None = None,
) -> Result:
    return _load(request, response, session, scope, principal, store, "fees")


@router.post("/products/quality", operation_id="readWalmartProductQuality")
def quality(
    request: Request,
    response: Response,
    session: DbSession,
    scope: SourceScope,
    principal: ProductUser,
    store: str,
    skus: list[str],
) -> Result:
    if not 1 <= len(skus) <= 50 or any(not s.strip() or "," in s or len(s) > 256 for s in skus):
        raise ApiError(code="WALMART_INVALID_SKUS", status_code=422)
    return _load(request, response, session, scope, principal, store, "quality", skus)


@router.get("/products/specifications", operation_id="readWalmartProductSpecifications")
def specifications(
    request: Request,
    response: Response,
    session: DbSession,
    scope: SourceScope,
    principal: ProductUser,
    store: str,
) -> Result:
    return _load(request, response, session, scope, principal, store, "specifications")
