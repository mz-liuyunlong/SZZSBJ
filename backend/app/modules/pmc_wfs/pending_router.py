"""待创建货件接口（第一期 C2a：只读列表）。查看要「待创建货件」页面权限。

确认创建 / 回查 / 箱唛（写 Walmart）在 C2b 加到同一个前缀下。
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.api import ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.config import get_settings
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_wfs.board import BoardRowList, CreationRows, RowQuery
from app.modules.pmc_wfs.pending import PendingOptions, PendingReader
from app.modules.pmc_wfs.store_defaults_router import VIEW_PERMISSION as STORE_SETTINGS_VIEW
from app.modules.pmc_wfs.store_defaults_router import store_scope

VIEW_PERMISSION = "page:pmc:wfs-pending-packing:view"
CREATE_PERMISSION = "action:pmc:wfs-pending-packing:create"
SOURCE_TABLES = [
    "ops_domestic_packing_orders",
    "ops_domestic_packing_box_sets",
    "ops_domestic_packing_box_lines",
    "ops_wfs_box_holds",
    "ops_wfs_creation_operations",
    "ops_wfs_creation_tickets",
]
# 第一期 C2a 只有列表；「确认创建」在 C2b 上线，那之前按钮置灰并写明原因。
CREATION_NOT_READY = "建 WFS 货件的功能还没开放（下一步上线），现在只能查看待创建的打包单"

router = APIRouter(prefix="/api/pmc/wfs/pending-packing", tags=["PMC WFS Pending Creation"])
DB = Annotated[Session, Depends(get_db_session)]
Accounts = Annotated[frozenset[str], Depends(require_source_account_scope)]
Read = Annotated[Principal, Depends(require_permission(VIEW_PERMISSION))]
ERRORS = {code: {"model": ErrorEnvelope} for code in (401, 403, 404, 409, 422, 500)}


def pending_from() -> date:
    """打包完成早于这天的历史单不列入待创建（``WFS_PENDING_FROM``，Rocky 2026-12-08）。"""
    return get_settings().wfs_pending_from


def reader(session: DB, accounts: Accounts, actor: Read) -> PendingReader:
    return PendingReader(session, accounts, store_scope(session, actor), pending_from())


Reader = Annotated[PendingReader, Depends(reader)]


def _response(request: Request, data, actor: Principal):
    return success_response(
        request,
        data=data,
        meta={
            "source": "new_system_postgresql",
            "source_tables": SOURCE_TABLES,
            "creation_enabled": False,
            "creation_reason": CREATION_NOT_READY,
            "can_create": has_permission(actor, CREATE_PERMISSION),
            "can_view_store_settings": has_permission(actor, STORE_SETTINGS_VIEW),
            "pending_from": pending_from().isoformat(),
        },
    )


@router.get("/rows", response_model=SuccessEnvelope[BoardRowList, dict], responses=ERRORS)
def list_rows(request: Request, query: Annotated[RowQuery, Query()], svc: Reader, viewer: Read):
    """一行 = 一个打包单 × 一个货件；待创建的打包单在前，按打包完成 / 确认时间倒序。"""
    return _response(request, CreationRows(svc).list(query), viewer)


@router.get("/options", response_model=SuccessEnvelope[PendingOptions, dict], responses=ERRORS)
def options(request: Request, svc: Reader, viewer: Read):
    return _response(request, svc.options(), viewer)
