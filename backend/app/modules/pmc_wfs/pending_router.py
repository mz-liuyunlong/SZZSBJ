"""待创建货件。所有入口检查页面权限，预览也接受原创建权。
多票需同时具备创建和批量权限。重试、回查、补取、下载和打印独立授权。

C2a：列表（``/rows``、``/options``）。C2b：确认创建后直接发 Walmart（Rocky 2026-12-08：
按权限，不再逐张批准），是否真的调 Walmart 由服务器变量 ``WFS_CREATION_MODE`` 决定（默认 off）。
"""

from datetime import date
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.config import get_settings
from app.core.permissions import has_permission, require_capability, require_permission
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_wfs.board import BoardRowList, CreationRows, RowQuery
from app.modules.pmc_wfs.creation_schemas import (
    AllocationCommand,
    AllocationPreview,
    CreationCommand,
    CreationDefaultsRead,
    OperationList,
    OperationRead,
    RecoverAction,
)
from app.modules.pmc_wfs.creation_service import CreationService
from app.modules.pmc_wfs.creation_task import get_creation_dispatcher, task_not_ready
from app.modules.pmc_wfs.gateway import DisabledGateway, get_creation_gateway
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

router = APIRouter(prefix="/api/pmc/wfs/pending-packing", tags=["PMC WFS Pending Creation"])
DB = Annotated[Session, Depends(get_db_session)]
Accounts = Annotated[frozenset[str], Depends(require_source_account_scope)]
Read = Annotated[Principal, Depends(require_permission(VIEW_PERMISSION))]
ACTION = "action:pmc:wfs-pending-packing:"
Create = Annotated[Principal, Depends(require_capability(VIEW_PERMISSION, CREATE_PERMISSION))]
Preview = Annotated[
    Principal, Depends(require_capability(VIEW_PERMISSION, ACTION + "preview", CREATE_PERMISSION))
]


def creation_gateway(
    session: DB,
    accounts: Accounts,
    gateway: Annotated[Any, Depends(get_creation_gateway)],
):
    """The switch alone is not enough (#413 终审 P1-2): while the task-center task cannot carry
    the work for any account in scope, the page shows creation as off, with the reason."""
    if not gateway.enabled:
        return gateway
    reasons = [task_not_ready(session, account) for account in sorted(accounts)]
    if reasons and all(reasons):
        return DisabledGateway(f"{reasons[0]}，请联系管理员", code="WFS_CREATION_TASK_NOT_READY")
    return gateway


Gateway = Annotated[Any, Depends(creation_gateway)]
ERRORS = {code: {"model": ErrorEnvelope} for code in (401, 403, 404, 409, 422, 500, 503)}
PDF_HEADERS = {
    "Content-Disposition": 'attachment; filename="wfs-label.pdf"',
    "Cache-Control": "no-store",
}


def pending_from() -> date:
    """打包完成早于这天的历史单不列入待创建（``WFS_PENDING_FROM``，Rocky 2026-12-08）。"""
    return get_settings().wfs_pending_from


def reader(session: DB, accounts: Accounts, actor: Read) -> PendingReader:
    return PendingReader(session, accounts, store_scope(session, actor), pending_from())


Reader = Annotated[PendingReader, Depends(reader)]


def creation_service(
    base: Reader,
    gateway: Gateway,
    dispatcher: Annotated[Any, Depends(get_creation_dispatcher)],
) -> CreationService:
    return CreationService(base, gateway, dispatcher)


Creation = Annotated[CreationService, Depends(creation_service)]


def _response(request: Request, data, actor: Principal, gateway):
    return success_response(
        request,
        data=data,
        meta={
            "source": "new_system_postgresql",
            "source_tables": SOURCE_TABLES,
            "creation_enabled": bool(gateway.enabled),
            "creation_reason": None if gateway.enabled else gateway.reason,
            "creation_mode": getattr(gateway, "mode", "off"),
            "can_create": has_permission(actor, CREATE_PERMISSION),
            "can_view_store_settings": has_permission(actor, STORE_SETTINGS_VIEW),
            "pending_from": pending_from().isoformat(),
        },
    )


# ----- C2a：列表 -----------------------------------------------------------------------


@router.get("/rows", response_model=SuccessEnvelope[BoardRowList, dict], responses=ERRORS)
def list_rows(
    request: Request,
    query: Annotated[RowQuery, Query()],
    svc: Reader,
    viewer: Read,
    gateway: Gateway,
):
    """一行 = 一个打包单 × 一个货件；待创建的打包单在前，按打包完成 / 确认时间倒序。"""
    return _response(request, CreationRows(svc).list(query), viewer, gateway)


@router.get("/options", response_model=SuccessEnvelope[PendingOptions, dict], responses=ERRORS)
def options(request: Request, svc: Reader, viewer: Read, gateway: Gateway):
    return _response(request, svc.options(), viewer, gateway)


# ----- C2b：建货件 -----------------------------------------------------------------------


@router.get(
    "/creation-defaults",
    response_model=SuccessEnvelope[CreationDefaultsRead, dict],
    responses=ERRORS,
)
def creation_defaults(
    request: Request,
    svc: Creation,
    viewer: Preview,
    gateway: Gateway,
    source_account_ref: Annotated[str, Query(min_length=1, max_length=128)],
    store_id: Annotated[str | None, Query(max_length=64)] = None,
):
    """创建弹窗自动带出的默认值（WFS 店铺设置：本店铺 → 全部店铺通用 → 系统默认）。"""
    return _response(request, svc.defaults(source_account_ref, store_id), viewer, gateway)


@router.post(
    "/allocation-preview",
    response_model=SuccessEnvelope[AllocationPreview, dict],
    responses=ERRORS,
)
def allocation_preview(
    request: Request, body: AllocationCommand, svc: Creation, actor: Preview, gateway: Gateway
):
    """按箱数分票预览；确认时用返回的 ``preview_hash``，期间箱子有变就拒绝。"""
    return _response(request, svc.preview(body), actor, gateway)


@router.post(
    "/creation-operations",
    response_model=SuccessEnvelope[OperationRead, dict],
    responses=ERRORS,
)
def confirm(
    request: Request, body: CreationCommand, svc: Creation, actor: Create, gateway: Gateway
):
    """「确认创建」：占箱、记操作，然后立即在任务中心建一次运行发 Walmart。"""
    if body.shipment_count > 1 and not has_permission(actor, ACTION + "batch"):
        raise ApiError(code="FORBIDDEN", status_code=403)
    return _response(request, svc.confirm(body, actor.user_id), actor, gateway)


@router.get(
    "/creation-operations",
    response_model=SuccessEnvelope[OperationList, dict],
    responses=ERRORS,
)
def operations(
    request: Request,
    svc: Creation,
    viewer: Read,
    gateway: Gateway,
    order_id: UUID,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """一个打包单的创建记录（含被它的箱子用到的其他操作）。"""
    return _response(request, svc.list(order_id, page, page_size), viewer, gateway)


@router.get(
    "/creation-operations/{ident}",
    response_model=SuccessEnvelope[OperationRead, dict],
    responses=ERRORS,
)
def operation(request: Request, ident: UUID, svc: Creation, viewer: Read, gateway: Gateway):
    return _response(request, svc.read(ident), viewer, gateway)


@router.post(
    "/creation-operations/{ident}/actions",
    response_model=SuccessEnvelope[OperationRead, dict],
    responses=ERRORS,
)
def recover(
    request: Request,
    ident: UUID,
    body: RecoverAction,
    svc: Creation,
    actor: Read,
    gateway: Gateway,
):
    """retry = 重新提交失败的票（先按同一单号回查）；reconcile = 立即回查；labels = 补取箱唛。"""
    if not has_permission(actor, ACTION + body.action):
        raise ApiError(code="FORBIDDEN", status_code=403)
    return _response(request, svc.recover(ident, actor.user_id, body.action), actor, gateway)


@router.get(
    "/creation-operations/{ident}/labels/{shipment_id}",
    responses=ERRORS,
    response_class=Response,
)
def label(
    ident: UUID,
    shipment_id: str,
    svc: Creation,
    viewer: Annotated[Principal, Depends(require_capability(VIEW_PERMISSION, ACTION + "download"))],
):
    """下载箱唛 PDF（不记打印次数）。"""
    return Response(
        content=svc.label(ident, shipment_id),
        media_type="application/octet-stream",
        headers=PDF_HEADERS,
    )


@router.post(
    "/creation-operations/{ident}/labels/{shipment_id}/print",
    responses=ERRORS,
    response_class=Response,
)
def print_label(
    ident: UUID,
    shipment_id: str,
    svc: Creation,
    viewer: Annotated[Principal, Depends(require_capability(VIEW_PERMISSION, ACTION + "print"))],
):
    """「打印箱唛」：返回 PDF，并给这个货件记一次打印（已打印 x 次）。"""
    return Response(
        content=svc.label(ident, shipment_id, viewer.user_id),
        media_type="application/octet-stream",
        headers=PDF_HEADERS,
    )
