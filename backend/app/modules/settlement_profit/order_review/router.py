"""订单审核接口（PRP §7）。

权限（按 #347 RBAC 登记，迁移里插入）：
- 看：page:finance:order-review:view
- 录成本 / 撤销录入：action:finance:order-review:cost-entry
- 初审 / 撤销初审：action:finance:order-review:review1
- 终审 / 撤销终审：action:finance:order-review:review2
- 重算：action:finance:order-review:recalc
- 导出 Excel：看的权限即可（只读，同查询）
- 批量 / 导入录成本：同录成本权限（第三批）
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Final, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.settlement_profit.order_review import missing_reference, recalc_control, service
from app.modules.settlement_profit.order_review.export import BEIJING, XLSX_MEDIA_TYPE
from app.modules.settlement_profit.order_review.schemas import (
    CostEntryBatchRequest,
    CostEntryBatchResult,
    CostEntryCreate,
    CostEntryRead,
    CostEntryResult,
    CostEntryRevoke,
    CostHistoryData,
    LineCostResult,
    LineCostUpdate,
    LineExportRequest,
    LineFilterBody,
    LineListData,
    LineListMeta,
    LineQueryRequest,
    LookupData,
    PeriodListData,
    RecalcControlRead,
    RecalcControlRequest,
    RecalcRequest,
    RecalcResultData,
    ReviewRequest,
    ReviewResultData,
    SortOrder,
    TransactionTypeListData,
)

READ_PERMISSION: Final = "page:finance:order-review:view"
COST_ENTRY_PERMISSION: Final = "action:finance:order-review:cost-entry"
REVIEW1_PERMISSION: Final = "action:finance:order-review:review1"
REVIEW2_PERMISSION: Final = "action:finance:order-review:review2"
RECALC_PERMISSION: Final = "action:finance:order-review:recalc"

router = APIRouter(prefix="/api/finance/order-review", tags=["Finance Order Review"])

db_session = Annotated[Session, Depends(get_db_session)]
reader = Annotated[Principal, Depends(require_permission(READ_PERMISSION))]
cost_writer = Annotated[Principal, Depends(require_permission(COST_ENTRY_PERMISSION))]
recalculator = Annotated[Principal, Depends(require_permission(RECALC_PERMISSION))]

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    409: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}


def _api_error(exc: service.OrderReviewError) -> ApiError:
    return ApiError(code=exc.code, status_code=exc.status_code, message=exc.message)


def _body_filters(payload: LineFilterBody) -> service.LineFilters:
    return service.LineFilters(
        periods=[(p.store_id, p.period_key) for p in payload.periods],
        store_ids=payload.store_ids,
        statuses=payload.statuses,
        reasons=payload.reasons,
        transaction_types=payload.transaction_types,
        line_kinds=payload.line_kinds,
        fulfillment_types=payload.fulfillment_types,
        source_kinds=payload.source_kinds,
        has_source=payload.has_source,
        search_field=payload.search_field,
        search_values=payload.search_values,
        search_exact=payload.search_exact,
    )


def _csv(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return out


@router.get(
    "/periods",
    responses=ERRORS,
    operation_id="listFinanceOrderReviewPeriods",
    summary="订单审核的期列表（店铺 × 期，含各状态行数）",
)
def get_periods(
    request: Request,
    session: db_session,
    principal: reader,
    store_ids: Annotated[list[str] | None, Query()] = None,
) -> SuccessEnvelope[PeriodListData, None]:
    del principal
    items = service.list_periods(session, store_ids=_csv(store_ids))
    return success_response(request, data=PeriodListData(items=items))


@router.get(
    "/lines",
    responses=ERRORS,
    operation_id="listFinanceOrderReviewLines",
    summary="订单行：收入 / 费用列 + 货本三项 + 成本来源 + 待审原因 + 审核状态",
)
def get_lines(
    request: Request,
    session: db_session,
    principal: reader,
    period_keys: Annotated[list[str] | None, Query()] = None,
    store_ids: Annotated[list[str] | None, Query()] = None,
    status: Annotated[list[str] | None, Query()] = None,
    reason: Annotated[list[str] | None, Query()] = None,
    item_ids: Annotated[list[str] | None, Query()] = None,
    skus: Annotated[list[str] | None, Query()] = None,
    mskus: Annotated[list[str] | None, Query()] = None,
    transaction_types: Annotated[list[str] | None, Query()] = None,
    line_kinds: Annotated[list[str] | None, Query()] = None,
    owner_ids: Annotated[list[str] | None, Query()] = None,
    keyword: Annotated[str | None, Query(max_length=120)] = None,
    fulfillment_types: Annotated[list[str] | None, Query()] = None,
    source_kinds: Annotated[list[str] | None, Query()] = None,
    has_source: Annotated[Literal["yes", "no"] | None, Query()] = None,
    search_field: Annotated[str | None, Query(max_length=20)] = None,
    # max_length 限的是每个值的长度；个数上限由服务层判断。批量搜索请用 POST /lines/query
    search: Annotated[list[str] | None, Query(max_length=service.SEARCH_VALUE_MAX_LENGTH)] = None,
    search_exact: bool = False,
    sort_by: Annotated[str, Query(max_length=40)] = "posted_date",
    sort_order: SortOrder = "desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=service.MAX_PAGE_SIZE)] = 50,
) -> SuccessEnvelope[LineListData, LineListMeta]:
    del principal
    filters = service.LineFilters(
        period_keys=_csv(period_keys),
        store_ids=_csv(store_ids),
        statuses=_csv(status),
        reasons=_csv(reason),
        item_ids=_csv(item_ids),
        skus=_csv(skus),
        mskus=_csv(mskus),
        transaction_types=transaction_types or [],
        line_kinds=_csv(line_kinds),
        owner_ids=_csv(owner_ids),
        keyword=keyword,
        fulfillment_types=_csv(fulfillment_types),
        source_kinds=_csv(source_kinds),
        has_source=has_source,
        search_field=search_field,
        search_values=search or [],
        search_exact=search_exact,
    )
    try:
        items, total = service.list_lines(
            session,
            filters=filters,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(
        request,
        data=LineListData(items=items),
        meta=LineListMeta(total=total, page=page, page_size=page_size),
    )


@router.post(
    "/lines/query",
    responses=ERRORS,
    operation_id="queryFinanceOrderReviewLines",
    summary="订单行查询（只读；条件放请求体，批量搜索不受查询串长度限制）",
)
def query_lines(
    request: Request,
    session: db_session,
    principal: reader,
    payload: LineQueryRequest,
) -> SuccessEnvelope[LineListData, LineListMeta]:
    del principal
    try:
        items, total = service.list_lines(
            session,
            filters=_body_filters(payload),
            page=payload.page,
            page_size=payload.page_size,
            sort_by=payload.sort_by,
            sort_order=payload.sort_order,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(
        request,
        data=LineListData(items=items),
        meta=LineListMeta(total=total, page=payload.page, page_size=payload.page_size),
    )


@router.post(
    "/lines/export",
    response_class=Response,
    responses=ERRORS,
    operation_id="exportFinanceOrderReviewLines",
    summary="订单行导出 Excel（只读；同查询的筛选和排序，最多 5 万行，超过 422 请先缩小筛选）",
)
def export_lines(
    session: db_session,
    principal: reader,
    payload: LineExportRequest,
) -> Response:
    del principal
    try:
        content, total = service.export_lines(
            session,
            filters=_body_filters(payload),
            sort_by=payload.sort_by,
            sort_order=payload.sort_order,
            columns=payload.columns,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    stamp = datetime.now(BEIJING).strftime("%Y%m%d-%H%M")
    filename = f"订单审核_{stamp}_{total}行.xlsx"
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": (
                f'attachment; filename="order-review-{stamp}.xlsx"; '
                f"filename*=UTF-8''{quote(filename)}"
            ),
            "X-Export-Rows": str(total),
        },
    )


@router.get(
    "/lookup",
    responses=ERRORS,
    operation_id="lookupFinanceOrderReviewValues",
    summary="精确搜索弹层候选（item_id / sku / msku / order_no，最多 1000）",
)
def get_lookup(
    request: Request,
    session: db_session,
    principal: reader,
    kind: Annotated[str, Query(max_length=16)],
    q: Annotated[str, Query(max_length=120)] = "",
    limit: Annotated[int, Query(ge=1, le=service.LOOKUP_LIMIT)] = 200,
) -> SuccessEnvelope[LookupData, None]:
    del principal
    try:
        data = service.lookup(session, kind=kind, q=q, limit=limit)
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.get(
    "/transaction-types",
    responses=ERRORS,
    operation_id="listFinanceOrderReviewTransactionTypes",
    summary="订单行里实际出现的交易类型清单（中文名 + 英文原名）",
)
def get_transaction_types(
    request: Request,
    session: db_session,
    principal: reader,
) -> SuccessEnvelope[TransactionTypeListData, None]:
    del principal
    return success_response(
        request, data=TransactionTypeListData(items=service.transaction_types(session))
    )


@router.post(
    "/cost-entries",
    status_code=201,
    responses=ERRORS,
    operation_id="createFinanceOrderReviewCostEntry",
    summary="录成本 / 确认（范围 = MSKU × 发货单或出库单；录入后重算受影响的期）",
)
def post_cost_entry(
    request: Request,
    session: db_session,
    principal: cost_writer,
    payload: CostEntryCreate,
    # 写接口一律要求 Idempotency-Key（PRP §5；#373 复核 P3）：缺失 → 422
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[CostEntryResult, None]:
    try:
        data = service.create_cost_entry(
            session,
            payload,
            actor=principal.user_id,
            actor_role=COST_ENTRY_PERMISSION,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.get(
    "/lines/{line_id}/missing-reference",
    responses=ERRORS,
    operation_id="getFinanceOrderMissingReference",
    summary="原无来源的 WFS 销售行参考单价，仅读取，不保存",
)
def get_missing_reference(
    request: Request, session: db_session, principal: reader, line_id: UUID
) -> SuccessEnvelope[missing_reference.CostReference, None]:
    del principal
    try:
        data = missing_reference.lookup(session, line_id)
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.get(
    "/lines/{line_key}/cost-history",
    responses=ERRORS,
    operation_id="getFinanceOrderReviewLineCostHistory",
    summary="一行的成本修改历史：会套到这一行的全部录入（含被替换、撤销的），新的在前",
)
def get_line_cost_history(
    request: Request, session: db_session, principal: reader, line_key: str
) -> SuccessEnvelope[CostHistoryData, None]:
    del principal
    try:
        data = service.line_cost_history(session, line_key)
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.put(
    "/lines/{line_key}/cost",
    responses=ERRORS,
    operation_id="setFinanceOrderReviewLineCost",
    summary="成本格直接录入：改一行的采购价 / 头程 / 尾程中的一项（按订单录，只入队、不当场重算）",
)
def put_line_cost(
    request: Request,
    session: db_session,
    principal: cost_writer,
    line_key: str,
    payload: LineCostUpdate,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[LineCostResult, None]:
    try:
        data = service.set_line_cost(
            session,
            line_key,
            payload,
            actor=principal.user_id,
            actor_role=COST_ENTRY_PERMISSION,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/cost-entries/batch",
    responses=ERRORS,
    operation_id="createFinanceOrderReviewCostEntries",
    summary="批量 / 导入录成本（一律按修正、原因必填；每条各自成败；dry_run 只校验不写）",
)
def post_cost_entries(
    request: Request,
    session: db_session,
    principal: cost_writer,
    payload: CostEntryBatchRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[CostEntryBatchResult, None]:
    try:
        data = service.create_cost_entries(
            session,
            payload,
            actor=principal.user_id,
            actor_role=COST_ENTRY_PERMISSION,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.get(
    "/cost-entries/{entry_id}",
    responses=ERRORS,
    operation_id="getFinanceOrderReviewCostEntry",
    summary="一条录入记录（撤销前取版本号）",
)
def get_cost_entry(
    request: Request,
    session: db_session,
    principal: reader,
    entry_id: UUID,
) -> SuccessEnvelope[CostEntryRead, None]:
    del principal
    try:
        data = service.get_cost_entry(session, entry_id)
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/cost-entries/{entry_id}/revoke",
    responses=ERRORS,
    operation_id="revokeFinanceOrderReviewCostEntry",
    summary="撤销一条录入（受影响的订单行退回待审并重算）",
)
def post_cost_entry_revoke(
    request: Request,
    session: db_session,
    principal: cost_writer,
    entry_id: UUID,
    payload: CostEntryRevoke,
    # 写接口一律要求 Idempotency-Key（PRP §5；#373 复核 P3）：缺失 → 422
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[CostEntryResult, None]:
    try:
        data = service.revoke_cost_entry(
            session,
            entry_id,
            payload,
            actor=principal.user_id,
            actor_role=COST_ENTRY_PERMISSION,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/review",
    responses=ERRORS,
    operation_id="reviewFinanceOrderReviewLines",
    summary="批量初审 / 终审 / 退回 / 撤销（≤ 500 行，≥ 20 行要 confirm_token，逐行返回结果）",
)
def post_review(
    request: Request,
    session: db_session,
    principal: reader,
    payload: ReviewRequest,
    # 写接口一律要求 Idempotency-Key（PRP §5；#373 复核 P3）：缺失 → 422
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[ReviewResultData, None]:
    needed = REVIEW1_PERMISSION if payload.stage == "first" else REVIEW2_PERMISSION
    if not has_permission(principal, needed):
        raise ApiError(code="FORBIDDEN", status_code=403, message="没有这一步审核的权限")
    try:
        data = service.review_lines(
            session,
            payload,
            actor=principal.user_id,
            actor_role=needed,
            allow_same_reviewer=principal.is_business_super_admin,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key,
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.post(
    "/recalc",
    responses=ERRORS,
    operation_id="recalcFinanceOrderReview",
    summary="重算订单行（按店铺 / 期；已结账的月跳过）",
)
def post_recalc(
    request: Request,
    session: db_session,
    principal: recalculator,
    payload: RecalcRequest,
) -> SuccessEnvelope[RecalcResultData, None]:
    try:
        data = service.recalc(
            session, payload, actor=principal.user_id, request_id=get_request_id(request)
        )
    except service.OrderReviewError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.get(
    "/recalc-control",
    responses=ERRORS,
    operation_id="getFinanceOrderReviewRecalcControl",
    summary="自动重算暂停 / 恢复状态和队列统计（只读）",
)
def get_recalc_control(
    request: Request,
    session: db_session,
    principal: reader,
) -> SuccessEnvelope[RecalcControlRead, None]:
    del principal
    return success_response(request, data=recalc_control.control_status(session))


@router.post(
    "/recalc-control",
    responses=ERRORS,
    operation_id="setFinanceOrderReviewRecalcControl",
    summary="暂停 / 恢复自动重算（同步照常入队；页面手动重算不受影响）",
)
def post_recalc_control(
    request: Request,
    session: db_session,
    principal: recalculator,
    payload: RecalcControlRequest,
    # 写接口一律要求 Idempotency-Key（PRP §5）：缺失 → 422；同一个编号再来只回放当前状态
    # （replayed = true），不再改暂停 / 恢复；同一个编号换了动作或原因 → 409
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[RecalcControlRead, None]:
    try:
        data, replayed = recalc_control.set_paused(
            session,
            action=payload.action,
            actor=principal.user_id,
            reason=payload.reason,
            request_id=get_request_id(request),
            idempotency_key=idempotency_key.strip(),
        )
    except recalc_control.RecalcControlConflict:
        raise _api_error(
            service.OrderReviewError(
                409,
                service.ERR_IDEMPOTENCY_REUSED,
                "这个请求编号已用于另一种暂停 / 恢复请求",
            )
        ) from None
    return success_response(request, data=data.model_copy(update={"replayed": replayed}))
