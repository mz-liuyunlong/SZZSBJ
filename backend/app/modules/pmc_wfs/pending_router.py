"""待创建货件。所有入口检查页面权限，预览也接受原创建权。
多票需同时具备创建和批量权限。重试、回查、补取、下载和打印独立授权。

确认创建按角色动作和数据范围授权，由任务中心通过公共网关 V3 执行。
"""

from datetime import date
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal
from app.core.config import get_settings
from app.core.permissions import has_permission, require_capability, require_permission
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_wfs import shipping_addresses as addresses
from app.modules.pmc_wfs.board import BoardRowList, CreationRows, RowQuery
from app.modules.pmc_wfs.creation_schemas import (
    AllocationCommand,
    AllocationPreview,
    CreationCommand,
    CreationDefaultsRead,
    LabelBatch,
    OperationList,
    OperationRead,
    RecoverAction,
)
from app.modules.pmc_wfs.creation_service import CreationService
from app.modules.pmc_wfs.creation_task import get_creation_dispatcher
from app.modules.pmc_wfs.gateway import get_creation_gateway
from app.modules.pmc_wfs.inbound_preview import PreviewCommand, PreviewResult, estimate
from app.modules.pmc_wfs.pending import PendingOptions, PendingReader
from app.modules.pmc_wfs.shipment_cancel import CancelCommand, CancelResult, request_cancel
from app.modules.pmc_wfs.shipment_status import StatusResult, refresh_ticket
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


Gateway = Annotated[Any, Depends(get_creation_gateway)]
ERRORS = {code: {"model": ErrorEnvelope} for code in (401, 403, 404, 409, 422, 500, 502, 503)}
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
    viewer: Read,
    gateway: Gateway,
    dispatcher: Annotated[Any, Depends(get_creation_dispatcher)],
) -> CreationService:
    service = CreationService(base, gateway, dispatcher)
    service.can_retry = has_permission(viewer, ACTION + "retry")
    return service


Creation = Annotated[CreationService, Depends(creation_service)]


def capabilities(service, actor, snapshot):
    result = {}
    for action in ("create", "reconcile", "labels"):
        code = None
        if not has_permission(actor, ACTION + action):
            code = "FORBIDDEN"
        elif not (snapshot.get("order") or {}).get("store_id"):
            code = "WFS_STORE_NOT_MAPPED"
        else:
            try:
                if action == "create":
                    service.gateway.validate(snapshot)
                    service.task_check(service.s, snapshot["source_account_ref"])
                else:
                    service.gateway.check(snapshot, action)
                    if action == "labels" and snapshot.get("execution_version", 3) != 3:
                        code = "WFS_REVIEW_REQUIRED"
            except ApiError as error:
                code = error.code
        result[action] = {"enabled": code is None, "reason_code": code}
    return result


def _response(request: Request, data, actor: Principal, gateway, caps=None):
    return success_response(
        request,
        data=data,
        meta={
            **({"capabilities": caps} if caps is not None else {}),
            "source": "new_system_postgresql",
            "source_tables": SOURCE_TABLES,
            "creation_enabled": bool(gateway.enabled),
            "creation_reason": None if gateway.enabled else gateway.reason,
            # Legacy response only. The client uses per-action capabilities.
            "creation_mode": "batch" if gateway.enabled else "off",
            "can_create": has_permission(actor, CREATE_PERMISSION),
            "can_view_store_settings": has_permission(actor, STORE_SETTINGS_VIEW),
            "pending_from": pending_from().isoformat(),
        },
    )


# ----- C2a：列表 -----------------------------------------------------------------------


@router.get(
    "/shipping-addresses", response_model=SuccessEnvelope[addresses.Results, dict], responses=ERRORS
)
def shipping_addresses(
    request: Request,
    svc: Reader,
    viewer: Preview,
    gateway: Gateway,
    source_account_ref: Annotated[str, Query(min_length=1, max_length=128)],
    store_id: Annotated[str, Query(min_length=1, max_length=64)],
    keyword: Annotated[str, Query(max_length=200)] = "",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
):
    """查询本店发货地址与实际历史覆盖。"""
    return _response(
        request,
        addresses.candidates(svc, source_account_ref, store_id, keyword, page, page_size),
        viewer,
        gateway,
    )


@router.post(
    "/shipping-addresses",
    response_model=SuccessEnvelope[addresses.Candidate, dict],
    responses=ERRORS,
)
def add_shipping_address(
    request: Request, body: addresses.NewAddress, svc: Reader, actor: Create, gateway: Gateway
):
    """仅在本系统新增并选用本店地址。"""
    return _response(
        request, addresses.add(svc, body, actor.user_id, get_request_id(request)), actor, gateway
    )


@router.get("/rows", response_model=SuccessEnvelope[BoardRowList, dict], responses=ERRORS)
def list_rows(
    request: Request,
    query: Annotated[RowQuery, Query()],
    svc: Reader,
    viewer: Read,
    gateway: Gateway,
):
    """一行 = 一个打包单 × 一个货件；待创建的打包单在前，按打包完成 / 确认时间倒序。"""
    from app.modules.pmc_wfs.board_router import VIEW

    rows = CreationRows(svc).list(query, can_track=has_permission(viewer, VIEW))
    return _response(request, rows, viewer, gateway)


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
    data = svc.defaults(source_account_ref, store_id)
    return _response(
        request,
        data,
        viewer,
        gateway,
        capabilities(
            svc, viewer, {"source_account_ref": source_account_ref, "order": {"store_id": store_id}}
        ),
    )


@router.post(
    "/inbound-preview",
    response_model=SuccessEnvelope[PreviewResult, dict],
    responses={**ERRORS, 429: {"model": ErrorEnvelope}, 502: {"model": ErrorEnvelope}},
)
def inbound_preview(request: Request, body: PreviewCommand, svc: Creation, actor: Preview):
    """按计划票预览普通货件和 ITS，不创建、不占箱。"""
    return success_response(
        request,
        data=estimate(svc, body, actor.user_id),
        meta={"source": "walmart_inbound_preview", "estimated": True},
    )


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
    op = svc.operation(ident)
    snapshot = {"execution_version": None, **op.snapshot}
    return _response(request, svc.read(ident), viewer, gateway, capabilities(svc, viewer, snapshot))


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
    """retry = 仅重试已证实未发的票；reconcile = 立即回查；labels = 补取箱唛。"""
    if not has_permission(actor, ACTION + body.action):
        raise ApiError(code="FORBIDDEN", status_code=403)
    return _response(request, svc.recover(ident, actor.user_id, body.action), actor, gateway)


@router.post("/label-batch", responses=ERRORS, response_class=Response)
def label_batch(body: LabelBatch, svc: Creation, viewer: Read):
    """合并已存箱唛；按动作授权，打印成功逐货件记次。"""
    if not has_permission(viewer, ACTION + body.action):
        raise ApiError(code="FORBIDDEN", status_code=403)
    return Response(
        content=svc.batch_labels(body.items, viewer.user_id if body.action == "print" else None),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": 'attachment; filename="wfs-labels.pdf"',
            "Cache-Control": "no-store",
        },
    )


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


@router.post(
    "/creation-operations/{ident}/tickets/{ticket_id}/refresh",
    response_model=SuccessEnvelope[StatusResult, dict],
    responses=ERRORS,
)
def refresh_status(request: Request, ident: UUID, ticket_id: UUID, svc: Creation, actor: Read):
    if not has_permission(actor, ACTION + "reconcile"):
        raise ApiError(code="FORBIDDEN", status_code=403)
    result = refresh_ticket(svc.s, svc.gateway, svc.operation(ident), ticket_id, actor.user_id)
    svc.s.commit()
    return success_response(request, data=result, meta={})


@router.post(
    "/creation-operations/{ident}/tickets/{ticket_id}/cancel",
    response_model=SuccessEnvelope[CancelResult, dict],
    responses=ERRORS,
)
def cancel_order(
    request: Request,
    ident: UUID,
    ticket_id: UUID,
    body: CancelCommand,
    svc: Creation,
    actor: Annotated[Principal, Depends(require_capability(VIEW_PERMISSION, ACTION + "cancel"))],
):
    return success_response(
        request, data=request_cancel(svc, ident, ticket_id, body, actor.user_id), meta={}
    )
