"""Standard authenticated API for the local-only warehouse storage-fee preview."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from app.core.api import ApiError, ErrorCode, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.config import AppEnvironment, get_settings
from app.core.permissions import require_super_admin
from app.modules.warehouse_storage_fee.preview import read_snapshot

router = APIRouter(
    prefix="/api/warehouse/walmart-storage-fee", tags=["Walmart Storage Fee Preview"]
)


@router.get("/snapshot", operation_id="getLocalWalmartStorageFeeSnapshot")
def snapshot(
    request: Request,
    response: Response,
    _: Annotated[Principal, Depends(require_super_admin)],
) -> SuccessEnvelope[dict[str, Any], None]:
    # This temporary read model is intentionally not an approved production data source.
    # Never enable it in production/staging, or for a non-admin or preview token.
    if get_settings().app_env not in {AppEnvironment.LOCAL, AppEnvironment.DEV}:
        raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
    if request.client is None or request.client.host not in {
        "127.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
    }:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    try:
        data = read_snapshot()
    except FileNotFoundError as exc:
        raise ApiError(code="WALMART_STORAGE_PREVIEW_NOT_IMPORTED", status_code=404) from exc
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ApiError(code="WALMART_STORAGE_PREVIEW_INVALID", status_code=503) from exc
    response.headers["Cache-Control"] = "no-store"
    return success_response(request, data=data)
