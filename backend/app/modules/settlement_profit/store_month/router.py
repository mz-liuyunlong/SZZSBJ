"""结算利润接口（SP-1：只读汇总、对平、手动重算；方案 v0.8 §5）。

权限（迁移 0121 登记）：
- 看：page:finance:settlement-profit:view
- 手动重算：action:finance:settlement-profit:recalc（一次一个店铺 × 月）
审核、调整、结账的动作键在 SP-2 / SP-4 登记。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.settlement_profit.store_month import service
from app.modules.settlement_profit.store_month.schemas import (
    RecalcData,
    RecalcRequest,
    ReconcileData,
    StoresData,
    SummaryData,
)

READ_PERMISSION: Final = "page:finance:settlement-profit:view"
RECALC_PERMISSION: Final = "action:finance:settlement-profit:recalc"

router = APIRouter(prefix="/api/finance/settlement-profit", tags=["Finance Settlement Profit"])

db_session = Annotated[Session, Depends(get_db_session)]
reader = Annotated[Principal, Depends(require_permission(READ_PERMISSION))]
recalculator = Annotated[Principal, Depends(require_permission(RECALC_PERMISSION))]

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
