"""WFS 店铺设置接口：查看要「WFS 店铺设置」页面权限，保存另要「维护 WFS 店铺设置」。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_wfs.store_defaults import (
    StoreDefaultsList,
    StoreDefaultsRow,
    StoreDefaultsService,
    StoreDefaultsUpdate,
)

VIEW_PERMISSION = "page:pmc:wfs-store-settings:view"
MANAGE_PERMISSION = "action:pmc:wfs-store-settings:manage"
SOURCE_TABLES = [
    "ref_wfs_store_creation_defaults",
    "evt_wfs_settings_changes",
    "dim_lingxing_stores",
]

router = APIRouter(prefix="/api/pmc/wfs/store-settings", tags=["PMC WFS Store Settings"])
DB = Annotated[Session, Depends(get_db_session)]
Accounts = Annotated[frozenset[str], Depends(require_source_account_scope)]
Read = Annotated[Principal, Depends(require_permission(VIEW_PERMISSION))]
Manage = Annotated[Principal, Depends(require_permission(MANAGE_PERMISSION))]
ERRORS = {code: {"model": ErrorEnvelope} for code in (401, 403, 409, 422, 500)}


def store_scope(session: Session, actor: Principal) -> frozenset[str] | None:
    """店铺数据范围：None = 不限；空集合 = 一家都不能看（拒绝）。"""
    if "*" in actor.permissions:
        return None
    try:
        uid = int(actor.user_id)
    except ValueError:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403) from None
    values = RbacRepository(session).resolve_user_data_scope(user_id=uid, scope_type="store")
    stores = None if "*" in values else frozenset(values)
    if stores == frozenset():
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    return stores


def service(session: DB, accounts: Accounts, actor: Read) -> StoreDefaultsService:
    return StoreDefaultsService(session, accounts, store_scope(session, actor))


Service = Annotated[StoreDefaultsService, Depends(service)]


def _response(request: Request, data):
    return success_response(
        request, data=data, meta={"source": "new_system_postgresql", "source_tables": SOURCE_TABLES}
    )


@router.get("", response_model=SuccessEnvelope[StoreDefaultsList, dict], responses=ERRORS)
def list_store_settings(request: Request, svc: Service, viewer: Read):
    return _response(request, svc.list(can_manage=has_permission(viewer, MANAGE_PERMISSION)))


@router.put("/{store_id}", response_model=SuccessEnvelope[StoreDefaultsRow, dict], responses=ERRORS)
def save_store_settings(
    request: Request, store_id: str, body: StoreDefaultsUpdate, svc: Service, actor: Manage
):
    """保存一家店（或「全部店铺通用」，store_id = *）的默认值；建货件弹窗里改的只用那一次。"""
    return _response(request, svc.update(store_id, body, actor.user_id))
