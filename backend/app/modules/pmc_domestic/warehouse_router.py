"""Warehouse endpoints stay thin; each write has an independent action permission."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.api import ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_any_permission, require_permission
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_domestic.packing_fee import (
    CUSTOM_PERMISSION,
    MANAGE_PERMISSION,
    PackingMaterialService,
    PackingPrices,
)
from app.modules.pmc_domestic.packing_fee_review import (
    EDIT_PERMISSION,
    REVIEW_PERMISSION,
    VIEW_PERMISSION,
    PackingFeeReviewService,
)
from app.modules.pmc_domestic.packing_print import record_prints
from app.modules.pmc_domestic.packing_reminders import unpriced_materials
from app.modules.pmc_domestic.warehouse_overpack import current_board_publication
from app.modules.pmc_domestic.warehouse_schemas import (
    BoxesCommand,
    CustomsCommand,
    DoneCommand,
    FeeApproveCommand,
    FeeApproveRead,
    FeeEditCommand,
    FeeEvents,
    FeeList,
    FeeQuery,
    FeeRowRead,
    LaborRateCreate,
    MaterialActiveUpdate,
    MaterialCreate,
    MaterialCustomCreate,
    MaterialCustomRead,
    MaterialPriceCreate,
    MaterialsRead,
    NoteCommand,
    PrintLogCreate,
    PrintLogRead,
    ReboxCommand,
    SupplementalInboundCommand,
    SupplementalSyncCommand,
    UnpackedDispositionCommand,
    UnpricedMaterials,
    WarehouseEvents,
    WarehouseFilter,
    WarehouseList,
    WarehouseOptions,
    WarehouseOrderRead,
    WarehouseQuery,
    WarehouseSummary,
)
from app.modules.pmc_domestic.warehouse_service import WarehouseService

router = APIRouter(prefix="/api/pmc/domestic/packing-warehouse", tags=["PMC Packing Warehouse"])
DB = Annotated[Session, Depends(get_db_session)]
Scope = Annotated[frozenset[str], Depends(require_source_account_scope)]
Read = Annotated[Principal, Depends(require_permission("page:pmc:domestic-warehouse-board:view"))]
Boxes = Annotated[
    Principal,
    Depends(require_permission("action:pmc:domestic-warehouse-board:packing-boxes-save")),
]
Done = Annotated[
    Principal,
    Depends(require_permission("action:pmc:domestic-warehouse-board:packing-done")),
]
Customs = Annotated[
    Principal,
    Depends(require_permission("action:pmc:domestic-warehouse-board:packing-customs")),
]
Notes = Annotated[
    Principal,
    Depends(require_permission("action:pmc:domestic-warehouse-board:packing-note")),
]
# 耗材清单 writes. require_any_permission checks this key itself: the request policy maps
# every /api/pmc/domestic path without its own rule to the page view permission.
Materials = Annotated[Principal, Depends(require_any_permission(MANAGE_PERMISSION))]
# Rocky 2026-11-05: 新权限都按角色授权，可以给多个角色；代码不自动授予。
CustomMaterial = Annotated[Principal, Depends(require_any_permission(CUSTOM_PERMISSION))]
FeeView = Annotated[Principal, Depends(require_any_permission(VIEW_PERMISSION))]
FeeEdit = Annotated[Principal, Depends(require_any_permission(EDIT_PERMISSION))]
FeeReview = Annotated[Principal, Depends(require_any_permission(REVIEW_PERMISSION))]
ERRORS = {code: {"model": ErrorEnvelope} for code in (401, 403, 404, 409, 422, 500)}
META = {
    "source": "new_system_postgresql",
    "arrival_date_rule": "inbound_date",
    "shipment_status": "not_connected",
}


@router.get("/orders", response_model=SuccessEnvelope[WarehouseList, dict], responses=ERRORS)
def orders(
    request: Request,
    q: Annotated[WarehouseQuery, Query()],
    session: DB,
    _: Read,
    accounts: Scope,
):
    return success_response(request, data=WarehouseService(session).list(q, accounts), meta=META)


@router.get(
    "/orders/summary",
    response_model=SuccessEnvelope[WarehouseSummary, dict],
    responses=ERRORS,
)
def summary(
    request: Request,
    q: Annotated[WarehouseFilter, Query()],
    session: DB,
    _: Read,
    accounts: Scope,
):
    return success_response(request, data=WarehouseService(session).summary(q, accounts), meta=META)


@router.get(
    "/filter-options",
    response_model=SuccessEnvelope[WarehouseOptions, dict],
    responses=ERRORS,
)
def options(request: Request, session: DB, _: Read, accounts: Scope):
    return success_response(request, data=WarehouseService(session).options(accounts), meta=META)


@router.get(
    "/orders/{ident}",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def detail(request: Request, ident: UUID, session: DB, _: Read, accounts: Scope):
    return success_response(
        request, data=WarehouseService(session).detail(ident, accounts), meta=META
    )


@router.get(
    "/orders/{ident}/product-label.pdf",
    response_class=Response,
    responses={**ERRORS, 200: {"content": {"application/pdf": {}}}},
)
def product_label(ident: UUID, session: DB, _: Read, accounts: Scope):
    """产品标签 50×30mm 单页 PDF（只读）。

    打开次数由前端随后调 /print-logs kind=product_label 记。
    """
    pdf, name = WarehouseService(session).product_label(ident, accounts)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{name}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/orders/{ident}/events",
    response_model=SuccessEnvelope[WarehouseEvents, dict],
    responses=ERRORS,
)
def events(
    request: Request,
    ident: UUID,
    session: DB,
    _: Read,
    accounts: Scope,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return success_response(
        request,
        data=WarehouseService(session).events(ident, accounts, page, page_size),
        meta=META,
    )


@router.post(
    "/orders/{ident}/boxes",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def boxes(
    request: Request,
    ident: UUID,
    body: BoxesCommand,
    session: DB,
    actor: Boxes,
    accounts: Scope,
):
    return success_response(
        request,
        data=WarehouseService(session).command(ident, "boxes", body, actor.user_id, accounts),
        meta=META,
    )


@router.post(
    "/orders/{ident}/done",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def done(
    request: Request,
    ident: UUID,
    body: DoneCommand,
    session: DB,
    actor: Done,
    accounts: Scope,
):
    return success_response(
        request,
        data=WarehouseService(session).command(ident, "done", body, actor.user_id, accounts),
        meta=META,
    )


@router.post(
    "/orders/{ident}/customs",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def customs(
    request: Request,
    ident: UUID,
    body: CustomsCommand,
    session: DB,
    actor: Customs,
    accounts: Scope,
):
    return success_response(
        request,
        data=WarehouseService(session).command(ident, "customs", body, actor.user_id, accounts),
        meta=META,
    )


@router.post(
    "/orders/{ident}/notes",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def notes(
    request: Request,
    ident: UUID,
    body: NoteCommand,
    session: DB,
    actor: Notes,
    accounts: Scope,
):
    return success_response(
        request,
        data=WarehouseService(session).command(ident, "note", body, actor.user_id, accounts),
        meta=META,
    )


@router.post(
    "/orders/{ident}/unpacked",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def unpacked(
    request: Request,
    ident: UUID,
    body: UnpackedDispositionCommand,
    session: DB,
    accounts: Scope,
    actor: Annotated[
        Principal,
        Depends(require_permission("action:pmc:domestic-warehouse-board:packing-unpacked-dispose")),
    ],
):
    return success_response(
        request,
        data=WarehouseService(session).command(ident, "unpacked", body, actor.user_id, accounts),
        meta=META,
    )


@router.post(
    "/orders/{ident}/rebox",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def rebox(
    request: Request,
    ident: UUID,
    body: ReboxCommand,
    session: DB,
    accounts: Scope,
    actor: Annotated[
        Principal, Depends(require_permission("action:pmc:domestic-warehouse-board:packing-rebox"))
    ],
):
    return success_response(
        request,
        data=WarehouseService(session).command(ident, "rebox", body, actor.user_id, accounts),
        meta=META,
    )


def warehouse_publication_provider(session: DB):
    """Name the current governed publication in this process database."""

    def provide(account, warehouse_id, sku, inbound_sn):
        return current_board_publication(session, account, warehouse_id, sku, inbound_sn)

    return provide


@router.post(
    "/orders/{ident}/supplemental-inbound",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def supplemental_inbound(
    request: Request,
    ident: UUID,
    body: SupplementalInboundCommand,
    session: DB,
    accounts: Scope,
    actor: Annotated[
        Principal,
        Depends(require_permission("action:pmc:domestic-warehouse-board:packing-supplement-ib")),
    ],
):
    return success_response(
        request,
        data=WarehouseService(session).command(ident, "ib", body, actor.user_id, accounts),
        meta=META,
    )


@router.post(
    "/orders/{ident}/supplemental-sync",
    response_model=SuccessEnvelope[WarehouseOrderRead, dict],
    responses=ERRORS,
)
def supplemental_sync(
    request: Request,
    ident: UUID,
    body: SupplementalSyncCommand,
    session: DB,
    accounts: Scope,
    actor: Annotated[
        Principal,
        Depends(require_permission("action:pmc:domestic-warehouse-board:packing-supplement-sync")),
    ],
    provider: Annotated[object | None, Depends(warehouse_publication_provider)],
):
    return success_response(
        request,
        data=WarehouseService(session, provider).command(
            ident, "sync", body, actor.user_id, accounts
        ),
        meta=META,
    )


@router.get("/materials", response_model=SuccessEnvelope[MaterialsRead, dict], responses=ERRORS)
def materials(request: Request, session: DB, viewer: Read):
    """耗材清单（纸箱 / 快递袋 / 打包单价）。Everyone who can see the page can read it."""
    data = PackingMaterialService(session).read(
        has_permission(viewer, MANAGE_PERMISSION), has_permission(viewer, CUSTOM_PERMISSION)
    )
    return success_response(request, data=data, meta=META)


@router.get(
    "/materials/unpriced",
    response_model=SuccessEnvelope[UnpricedMaterials, dict],
    responses=ERRORS,
)
def unpriced(request: Request, session: DB, viewer: Read):
    """「未设单价」提醒：只给耗材维护人（packing-materials-manage）返回清单，其他人返回空。"""
    data = (
        unpriced_materials(session)
        if has_permission(viewer, MANAGE_PERMISSION)
        else UnpricedMaterials(items=[], total=0)
    )
    return success_response(request, data=data, meta=META)


@router.post("/materials", response_model=SuccessEnvelope[MaterialsRead, dict], responses=ERRORS)
def create_material(request: Request, body: MaterialCreate, session: DB, _: Read, actor: Materials):
    svc = PackingMaterialService(session)
    svc.create(body, actor.user_id)
    return success_response(request, data=svc.read(True), meta=META)


@router.post(
    "/materials/{ident}/prices",
    response_model=SuccessEnvelope[MaterialsRead, dict],
    responses=ERRORS,
)
def add_material_price(
    request: Request,
    ident: UUID,
    body: MaterialPriceCreate,
    session: DB,
    _: Read,
    actor: Materials,
):
    svc = PackingMaterialService(session)
    before = PackingPrices(session)
    svc.add_price(ident, body, actor.user_id)
    affected, newly = svc.price_effect(ident, before)
    data = svc.read(True, has_permission(actor, CUSTOM_PERMISSION)).model_copy(
        update={"affected_orders": affected, "newly_priced_orders": newly}
    )
    return success_response(request, data=data, meta=META)


@router.post(
    "/materials/{ident}/active",
    response_model=SuccessEnvelope[MaterialsRead, dict],
    responses=ERRORS,
)
def set_material_active(
    request: Request,
    ident: UUID,
    body: MaterialActiveUpdate,
    session: DB,
    _: Read,
    actor: Materials,
):
    svc = PackingMaterialService(session)
    svc.set_active(ident, body, actor.user_id)
    return success_response(request, data=svc.read(True), meta=META)


@router.post("/labor-rates", response_model=SuccessEnvelope[MaterialsRead, dict], responses=ERRORS)
def add_labor_rate(request: Request, body: LaborRateCreate, session: DB, _: Read, actor: Materials):
    svc = PackingMaterialService(session)
    svc.add_labor_rate(body, actor.user_id)
    return success_response(request, data=svc.read(True), meta=META)


@router.post(
    "/materials/custom",
    response_model=SuccessEnvelope[MaterialCustomRead, dict],
    responses=ERRORS,
)
def create_custom_material(
    request: Request,
    body: MaterialCustomCreate,
    session: DB,
    _: Read,
    actor: CustomMaterial,
    accounts: Scope,
):
    """填写装箱时新增自定义规格（单价选填），新规格进耗材清单、标「仓库新增」和新增人。"""
    svc = PackingMaterialService(session)
    ident, created = svc.create_custom(body, actor.user_id, accounts)
    data = MaterialCustomRead(
        material_id=ident,
        created=created,
        materials=svc.read(has_permission(actor, MANAGE_PERMISSION), True),
    )
    return success_response(request, data=data, meta=META)


@router.post("/print-logs", response_model=SuccessEnvelope[PrintLogRead, dict], responses=ERRORS)
def print_logs(request: Request, body: PrintLogCreate, session: DB, actor: Read, accounts: Scope):
    """打开打印对话框时记一次打印（可多张一起）；kind=product_label 记一次打开产品标签（1 张）。
    只记日志，不改打包单。"""
    data = record_prints(session, body.order_ids, actor.user_id, accounts, body.kind)
    return success_response(request, data=data, meta=META)


@router.get("/fees", response_model=SuccessEnvelope[FeeList, dict], responses=ERRORS)
def fees(
    request: Request,
    q: Annotated[FeeQuery, Query()],
    session: DB,
    _: Read,
    viewer: FeeView,
    accounts: Scope,
):
    """打包费 TAB：打包完成在所选月份的单，系统金额 / 审核后金额 / 审核状态。"""
    data = PackingFeeReviewService(session).list(
        q,
        accounts,
        has_permission(viewer, EDIT_PERMISSION),
        has_permission(viewer, REVIEW_PERMISSION),
    )
    return success_response(request, data=data, meta=META)


@router.get(
    "/fees/{ident}/events", response_model=SuccessEnvelope[FeeEvents, dict], responses=ERRORS
)
def fee_events(request: Request, ident: UUID, session: DB, _: Read, __: FeeView, accounts: Scope):
    data = PackingFeeReviewService(session).events(ident, accounts)
    return success_response(request, data=data, meta=META)


@router.post(
    "/fees/{ident}/edit", response_model=SuccessEnvelope[FeeRowRead, dict], responses=ERRORS
)
def fee_edit(
    request: Request,
    ident: UUID,
    body: FeeEditCommand,
    session: DB,
    _: Read,
    actor: FeeEdit,
    accounts: Scope,
):
    data = PackingFeeReviewService(session).edit(ident, body, actor.user_id, accounts)
    return success_response(request, data=data, meta=META)


@router.post(
    "/fees/approve", response_model=SuccessEnvelope[FeeApproveRead, dict], responses=ERRORS
)
def fee_approve(
    request: Request,
    body: FeeApproveCommand,
    session: DB,
    _: Read,
    actor: FeeReview,
    accounts: Scope,
):
    data = PackingFeeReviewService(session).approve(body, actor.user_id, accounts)
    return success_response(request, data=data, meta=META)
