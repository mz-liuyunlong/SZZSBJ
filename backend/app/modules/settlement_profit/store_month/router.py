"""结算利润接口（SP-1：只读汇总、对平、手动重算；方案 v0.8 §5）。

权限（迁移 0121 登记）：
- 看：page:finance:settlement-profit:view
- 手动重算：action:finance:settlement-profit:recalc（一次一个店铺 × 月）
审核、调整、结账的动作键在 SP-2 / SP-4 登记。
SP-3a：看公司级费用（页面权限）、手动重算公司级费用（重算权限），不新增权限键。
权限只按角色授予的权限键判断（管理员角色带 * 全有），不写死任何角色。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.settlement_profit.store_month import company_cost_service, review, service
from app.modules.settlement_profit.store_month.schemas import (
    CompanyCostMonthData,
    CompanyCostRecalcData,
    CompanyCostRecalcRequest,
    RecalcData,
    RecalcRequest,
    ReconcileData,
    StoresData,
    SummaryData,
)

READ_PERMISSION: Final = "page:finance:settlement-profit:view"
RECALC_PERMISSION: Final = "action:finance:settlement-profit:recalc"
# SP-2（迁移 0123 登记）
ADJUST_PERMISSION: Final = "action:finance:settlement-profit:adjust"
REVIEW1_PERMISSION: Final = "action:finance:settlement-profit:review1"
REVIEW2_PERMISSION: Final = "action:finance:settlement-profit:review2"

router = APIRouter(prefix="/api/finance/settlement-profit", tags=["Finance Settlement Profit"])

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


@router.get(
    "/summary",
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
    q: Annotated[str | None, Query(max_length=128)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=service.MAX_PAGE_SIZE)] = 100,
) -> SuccessEnvelope[SummaryData, None]:
    try:
        data = service.summary(
            session,
            bill_month=bill_month,
            store_ids=_stores(store_id),
            q=q,
            page=page,
            page_size=page_size,
        )
    except service.StoreMonthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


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
    summary="手动重算一个店铺 × 月（同步，最长 60 秒；暂停开关不挡）",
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


# --------------------------------------------------------------------------- SP-3a：公司级费用


@router.get(
    "/company-cost",
    responses=ERRORS,
    operation_id="getFinanceSettlementProfitCompanyCost",
    summary="公司级费用（层二）：本账单月总额、分摊参数、各负责人明细、暂算原因（只读）",
)
def get_company_cost(
    request: Request, session: db_session, _: reader, bill_month: date
) -> SuccessEnvelope[CompanyCostMonthData, None]:
    if bill_month.day != 1:
        raise ApiError(
            code=service.ERR_MONTH, status_code=422, message="bill_month 必须是月初（YYYY-MM-01）"
        )
    return success_response(request, data=company_cost_service.month_data(session, bill_month))


@router.post(
    "/company-cost/recalc",
    responses=ERRORS,
    operation_id="recalcFinanceSettlementProfitCompanyCost",
    summary="手动重算一个账单月的公司级费用与纯利（同步，最长 60 秒；暂停开关不挡）",
)
def post_company_cost_recalc(
    request: Request,
    session: db_session,
    principal: recalculator,
    payload: CompanyCostRecalcRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[CompanyCostRecalcData, None]:
    try:
        data = company_cost_service.recalc(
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
