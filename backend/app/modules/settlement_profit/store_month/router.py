"""结算利润接口（SP-1：只读汇总、对平、手动重算；方案 v0.8 §5）。

权限（迁移 0121 登记）：
- 看：page:finance:settlement-profit:view
- 手动重算：action:finance:settlement-profit:recalc（一次一个店铺 × 月）
审核、调整、结账的动作键在 SP-2 / SP-4 登记。
"""

from __future__ import annotations

import gzip
import logging
import re
from datetime import date
from typing import Annotated, Any, Final, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.settlement_profit.order_review.export import XLSX_MEDIA_TYPE
from app.modules.settlement_profit.store_month import review, sample_fees, service
from app.modules.settlement_profit.store_month.export import (
    FIXED,
    TITLES,
    ProfitExportRequest,
    scoped_stores,
    workbook,
)
from app.modules.settlement_profit.store_month.paging import SORT_KEYS, PageRequest
from app.modules.settlement_profit.store_month.schemas import (
    RecalcData,
    RecalcRequest,
    ReconcileData,
    StoresData,
    SummaryData,
)
from app.modules.table_views import TableViewPolicy, table_view_router

READ_PERMISSION: Final = "page:finance:settlement-profit:view"
EXPORT_PERMISSION: Final = "action:finance:settlement-profit:export"
RECALC_PERMISSION: Final = "action:finance:settlement-profit:recalc"
# SP-2（迁移 0123 登记）
ADJUST_PERMISSION: Final = "action:finance:settlement-profit:adjust"
REVIEW1_PERMISSION: Final = "action:finance:settlement-profit:review1"
REVIEW2_PERMISSION: Final = "action:finance:settlement-profit:review2"

router = APIRouter(prefix="/api/finance/settlement-profit", tags=["Finance Settlement Profit"])

router.include_router(
    table_view_router(
        TableViewPolicy(
            page="finance_settlement_profit",
            path="/table-views",
            permission=READ_PERMISSION,
            fixed=FIXED,
            allowed=frozenset(TITLES),
        )
    )
)
audit = logging.getLogger("audit.settlement_profit")

db_session = Annotated[Session, Depends(get_db_session)]
reader = Annotated[Principal, Depends(require_permission(READ_PERMISSION))]
recalculator = Annotated[Principal, Depends(require_permission(RECALC_PERMISSION))]
adjuster = Annotated[Principal, Depends(require_permission(ADJUST_PERMISSION))]

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    409: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
    503: {"model": ErrorEnvelope},
}
STORE_LIST = r"^[0-9]{1,32}(,[0-9]{1,32})*$"


def _api_error(exc: service.StoreMonthError) -> ApiError:
    return ApiError(code=exc.code, status_code=exc.status_code, message=exc.message)


def _stores(value: str | None) -> list[str] | None:
    return [part for part in value.split(",") if part] if value else None


@router.post(
    "/export",
    response_class=Response,
    operation_id="exportSettlementProfit",
    summary="按筛选、币种、排序和可见列导出全部商品，最多 5 万行",
    responses={
        **ERRORS,
        200: {"content": {XLSX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}},
    },
)
def export_profit(
    request: Request,
    payload: ProfitExportRequest,
    session: db_session,
    principal: reader,
    _: Annotated[Principal, Depends(require_permission(EXPORT_PERMISSION))],
) -> Response:
    count = 0
    outcome = "failed"
    scope = "unresolved"
    try:
        # 独立请求会话只读，账期、权限和商品投影使用同一快照。
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        stores = scoped_stores(session, principal, payload.store_id)
        scope = ",".join(stores) if stores else "all"
        content, count = workbook(session, payload, stores)
        outcome = "success"
    except service.StoreMonthError as exc:
        outcome = exc.code
        raise _api_error(exc) from exc
    finally:
        audit.info(
            "profit_export actor=%s month=%s period=%r stores=%s "
            "currency=%s rows=%s status=%s request=%s",
            principal.user_id,
            payload.bill_month,
            payload.period,
            scope,
            payload.currency,
            count,
            outcome,
            get_request_id(request),
        )
    filename = f"结算利润_{payload.bill_month:%Y-%m}_{payload.currency}_{count}行.xlsx"
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename),
        },
    )


def _accepts_gzip(header: str) -> bool:
    for entry in header.lower().split(","):
        name, _, params = entry.strip().partition(";")
        if name.strip() != "gzip":
            continue
        if not params:
            return True
        match = re.fullmatch(r"\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?)", params)
        return bool(match and float(match[1]) > 0)
    return False


@router.get(
    "/summary",
    response_model=SuccessEnvelope[SummaryData, None],
    responses=ERRORS,
    operation_id="getFinanceSettlementProfitSummary",
    summary="结算利润：店铺 × ItemID × 账单月（只读），附店铺合计单列项和筛选范围合计",
)
def get_summary(
    request: Request,
    session: db_session,
    _: reader,
    bill_month: date,
    store_id: Annotated[str | None, Query(pattern=STORE_LIST, max_length=600)] = None,
    period: Annotated[str | None, Query(max_length=40)] = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=service.MAX_PAGE_SIZE)] = 100,
    split_fees: bool = False,
    hide_zero: bool = False,
    income_view: bool = False,
    platform_view: bool = False,
    currency: Literal["USD", "CNY"] | None = None,
    sort_key: Annotated[str | None, Query(max_length=40)] = None,
    sort_order: Literal["ascend", "descend"] | None = None,
    detail: Annotated[str | None, Query(pattern="^[0-9a-f]{64}$")] = None,
) -> Response:
    try:
        if (
            (currency and not platform_view)
            or ((sort_key is not None or detail) and not currency)
            or (sort_key is None) != (sort_order is None)
            or (sort_key is not None and sort_key not in SORT_KEYS)
        ):
            raise service.StoreMonthError(422, "INVALID_PROFIT_VIEW", "展示模式或排序参数不正确")
        presentation = (
            PageRequest(currency, sort_key, sort_order == "descend", detail) if currency else None
        )
        data = service.summary(
            session,
            bill_month=bill_month,
            store_ids=_stores(store_id),
            period=period,
            q=q,
            split_fees=split_fees,
            hide_zero=hide_zero,
            income_view=income_view,
            platform_view=platform_view,
            presentation=presentation,
            page=page,
            page_size=page_size,
        )
        if detail:
            data.items = [r for r in data.items if r.display and r.display.version == detail]
            if len(data.items) != 1:
                raise service.StoreMonthError(
                    409, "PROFIT_ROW_CHANGED", "商品或费用已变化，请刷新列表"
                )
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    envelope = SuccessEnvelope[SummaryData, None](data=data, request_id=get_request_id(request))
    body = envelope.model_dump_json().encode()
    headers = {"Vary": "Accept-Encoding", "Cache-Control": "private, no-store"}
    if len(body) >= 4096 and _accepts_gzip(request.headers.get("accept-encoding", "")):
        body = gzip.compress(body, compresslevel=4)
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type="application/json", headers=headers)


@router.get(
    "/reconcile",
    responses=ERRORS,
    operation_id="getFinanceSettlementProfitReconcile",
    summary="每店每期对平结果和各组成部分（只读）",
)
def get_reconcile(
    request: Request,
    session: db_session,
    _: reader,
    bill_month: date,
    store_id: Annotated[str | None, Query(pattern=STORE_LIST, max_length=600)] = None,
) -> SuccessEnvelope[ReconcileData, None]:
    try:
        data = service.reconcile(session, bill_month=bill_month, store_ids=_stores(store_id))
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.get(
    "/stores",
    responses=ERRORS,
    operation_id="getFinanceSettlementProfitStores",
    summary="重算弹窗的店铺选项：店铺维表全部有效店铺，每家标这个账单月有没有期（只读）",
)
def get_stores(
    request: Request,
    session: db_session,
    _: reader,
    bill_month: date,
) -> SuccessEnvelope[StoresData, None]:
    try:
        data = service.stores(session, bill_month=bill_month)
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/recalc",
    responses=ERRORS,
    operation_id="recalcFinanceSettlementProfit",
    summary="按店铺重算单个账期或全部账期（同步，最长 60 秒；暂停开关不挡）",
)
def post_recalc(
    request: Request,
    session: db_session,
    principal: recalculator,
    payload: RecalcRequest,
    # 写接口一律带 Idempotency-Key（方案 §5）；同一个编号 = 同一次重算，
    # 再来按第一次结果回放（终审 P2-04）
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[RecalcData, None]:
    try:
        data = service.recalc(
            session,
            payload,
            actor=principal.user_id,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


# --------------------------------------------------------------------------- SP-2：审核与调整

KIND_LIST = r"^[a-z_]{1,32}(,[a-z_]{1,32})*$"
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


def _split(value: str | None) -> list[str] | None:
    return [part for part in value.split(",") if part] if value else None


@router.get(
    "/store-items",
    responses=ERRORS,
    operation_id="listFinanceSettlementProfitStoreItems",
    summary="店铺级项目（9 种）与审核 / 指定状态（只读）",
)
def get_store_items(
    request: Request,
    session: db_session,
    _: reader,
    bill_month: date,
    store_id: Annotated[str | None, Query(pattern=STORE_LIST, max_length=600)] = None,
    kind: Annotated[str | None, Query(pattern=KIND_LIST, max_length=300)] = None,
    review_status: Annotated[str | None, Query(pattern=KIND_LIST, max_length=200)] = None,
    assign_status: Annotated[str | None, Query(pattern=KIND_LIST, max_length=100)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 100,
) -> SuccessEnvelope[review.StoreItemsData, None]:
    return success_response(
        request,
        data=review.list_store_items(
            session,
            bill_month=bill_month,
            store_ids=_split(store_id),
            kinds=_split(kind),
            review_statuses=_split(review_status),
            assign_statuses=_split(assign_status),
            page=page,
            page_size=page_size,
        ),
    )


def _review(
    request: Request,
    session: Session,
    principal: Principal,
    target: review.Target,
    payload: review.ReviewRequest,
    idempotency_key: str,
) -> SuccessEnvelope[review.ReviewResultData, None]:
    needed = REVIEW1_PERMISSION if payload.stage == "first" else REVIEW2_PERMISSION
    if not has_permission(principal, needed):
        raise ApiError(code="FORBIDDEN", status_code=403, message="没有这一步审核的权限")
    try:
        data = review.review(
            session,
            target,
            payload,
            actor=principal.user_id,
            actor_role=needed,
            allow_same_reviewer=principal.is_business_super_admin,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/store-items/review",
    responses=ERRORS,
    operation_id="reviewFinanceSettlementProfitStoreItems",
    summary="店铺级项目批量初审 / 终审 / 退回 / 撤销（初审要 review1、终审要 review2）",
)
def post_store_items_review(
    request: Request,
    session: db_session,
    principal: reader,
    payload: review.ReviewRequest,
    idempotency_key: IdempotencyKey,
) -> SuccessEnvelope[review.ReviewResultData, None]:
    return _review(request, session, principal, "store_item", payload, idempotency_key)


@router.get(
    "/adjustments",
    responses=ERRORS,
    operation_id="listFinanceSettlementProfitAdjustments",
    summary="调整记录（指定商品、备注；含已撤销）",
)
def get_adjustments(
    request: Request,
    session: db_session,
    _: reader,
    bill_month: date,
    store_id: Annotated[str | None, Query(pattern=STORE_LIST, max_length=600)] = None,
) -> SuccessEnvelope[review.AdjustmentsData, None]:
    return success_response(
        request,
        data=review.list_adjustments(session, bill_month=bill_month, store_ids=_split(store_id)),
    )


@router.post(
    "/adjustments",
    responses=ERRORS,
    operation_id="createFinanceSettlementProfitAdjustment",
    summary="指定商品（待指定 → ItemID）或备注（含「改按销售额分」）；写完同步重算",
)
def post_adjustment(
    request: Request,
    session: db_session,
    principal: adjuster,
    payload: review.AdjustmentCreate,
    idempotency_key: IdempotencyKey,
) -> SuccessEnvelope[review.AdjustmentResult, None]:
    try:
        data = review.create_adjustment(
            session,
            payload,
            actor=principal.user_id,
            actor_role=ADJUST_PERMISSION,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/adjustments/{adjustment_id}/revoke",
    responses=ERRORS,
    operation_id="revokeFinanceSettlementProfitAdjustment",
    summary="撤销调整（原因必填，乐观锁）；写完同步重算",
)
def post_adjustment_revoke(
    request: Request,
    session: db_session,
    principal: adjuster,
    adjustment_id: UUID,
    payload: review.AdjustmentRevoke,
    idempotency_key: IdempotencyKey,
) -> SuccessEnvelope[review.AdjustmentResult, None]:
    del idempotency_key  # 撤销本身幂等：同一人同一原因再来按回放处理
    try:
        data = review.revoke_adjustment(
            session,
            adjustment_id,
            payload,
            actor=principal.user_id,
            actor_role=ADJUST_PERMISSION,
            request_id=get_request_id(request),
        )
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/adjustments/review",
    responses=ERRORS,
    operation_id="reviewFinanceSettlementProfitAdjustments",
    summary="调整记录批量初审 / 终审 / 退回 / 撤销（初审要 review1、终审要 review2）",
)
def post_adjustments_review(
    request: Request,
    session: db_session,
    principal: reader,
    payload: review.ReviewRequest,
    idempotency_key: IdempotencyKey,
) -> SuccessEnvelope[review.ReviewResultData, None]:
    return _review(request, session, principal, "adjustment", payload, idempotency_key)


def _sample_access(
    session: Session, principal: Principal, store_id: str, *, write: bool = False
) -> None:
    from app.modules.iam.rbac_repository import RbacRepository

    repo = RbacRepository(session)
    if write and not all(
        has_permission(principal, k) for k in (ADJUST_PERMISSION, RECALC_PERMISSION)
    ):
        raise ApiError(code="FORBIDDEN", status_code=403)
    if not (
        {"primary", "*"} & repo.resolve_business_scope(principal, scope_type="source_account")
        and {store_id, "*"} & repo.resolve_business_scope(principal, scope_type="finance_store")
    ):
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)


@router.get(
    "/sample-fees",
    responses=ERRORS,
    operation_id="getSettlementSampleFees",
    summary="店月样品费与版本记录",
    response_model=SuccessEnvelope[sample_fees.Ledger, None],
)
def get_samples(
    request: Request,
    session: db_session,
    principal: reader,
    scope: Annotated[sample_fees.Scope, Query()],
) -> SuccessEnvelope[sample_fees.Ledger, None]:
    _sample_access(session, principal, scope.store_id)
    return success_response(request, data=sample_fees.ledger(session, scope))


def _save_sample(
    request: Request,
    session: Session,
    principal: Principal,
    payload: sample_fees.Save | sample_fees.Revoke,
    token: str,
    entry_id: UUID | None = None,
) -> SuccessEnvelope[sample_fees.Ledger, None]:
    _sample_access(session, principal, payload.store_id, write=True)
    try:
        data = sample_fees.change(session, payload, principal.user_id, token, entry_id)
    except service.StoreMonthError as exc:
        raise _api_error(exc) from None
    return success_response(request, data=data)


@router.post(
    "/sample-fees",
    responses=ERRORS,
    operation_id="saveSettlementSampleFees",
    summary="保存样品费并重算整月",
    response_model=SuccessEnvelope[sample_fees.Ledger, None],
)
def save_samples(
    request: Request,
    session: db_session,
    principal: reader,
    payload: sample_fees.Save,
    idempotency_key: IdempotencyKey,
) -> SuccessEnvelope[sample_fees.Ledger, None]:
    return _save_sample(request, session, principal, payload, idempotency_key)


@router.post(
    "/sample-fees/{entry_id}/revoke",
    responses=ERRORS,
    operation_id="revokeSettlementSampleFees",
    summary="撤销样品费并重算整月",
    response_model=SuccessEnvelope[sample_fees.Ledger, None],
)
def revoke_samples(
    request: Request,
    session: db_session,
    principal: reader,
    entry_id: UUID,
    payload: sample_fees.Revoke,
    idempotency_key: IdempotencyKey,
) -> SuccessEnvelope[sample_fees.Ledger, None]:
    return _save_sample(request, session, principal, payload, idempotency_key, entry_id)
