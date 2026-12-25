"""销售 → 评价加速器接口（只读，Rocky 2026-12-14）。

权限：看页面 page:sales:review-accelerator:view；导出另要 action:sales:review-accelerator:export。
全量报表要求同一角色具备全店和全部来源，个人限制优先。
每次导出写审计（finance_export.common）。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.db.session import get_db_session
from app.modules.finance_export.common import EXPORT_MAX_ROWS, export_xlsx, too_large
from app.modules.iam.global_access import require_global_access
from app.modules.review_accelerator import export, service
from app.modules.review_accelerator.schemas import (
    ReviewAccListData,
    ReviewAccOptionsRead,
    ReviewAccRowRead,
    ReviewAccStoreRead,
    ReviewAccSummaryRead,
)

ERR_STORE_INVALID: Final = "REVIEW_ACC_STORE_INVALID"

router = APIRouter(prefix="/api/sales/review-accelerator", tags=["Sales Review Accelerator"])

db_session = Annotated[Session, Depends(get_db_session)]
reader = Annotated[Principal, Depends(require_global_access(export.VIEW_PERMISSION))]
exporter = Annotated[
    Principal,
    Depends(require_global_access(export.VIEW_PERMISSION, action=export.EXPORT_PERMISSION)),
]
StoreIds = Annotated[list[str] | None, Query(max_length=50)]
Text = Annotated[str | None, Query(max_length=128)]

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}


def _filters(
    start: date,
    end: date,
    store_id: list[str] | None,
    owner: str | None,
    status: str | None,
    sku_or_item: str | None,
) -> service.Filters:
    stores = sorted({v.strip() for v in (store_id or []) if v and v.strip()})
    if any(not v.isdigit() or len(v) > 32 for v in stores):
        raise ApiError(code=ERR_STORE_INVALID, status_code=422, message="店铺参数不合格")
    return service.Filters(
        start=start,
        end=end,
        store_ids=stores or None,
        owner=(owner or "").strip() or None,
        status=(status or "").strip() or None,
        sku_or_item=(sku_or_item or "").strip() or None,
    )


def _error(exc: service.ReviewAcceleratorError) -> ApiError:
    return ApiError(code=exc.code, status_code=422, message=exc.message)


def _row(row: service.SnapshotRow) -> ReviewAccRowRead:
    return ReviewAccRowRead(
        snapshot_date=row.snapshot_date,
        store_id=row.store_id,
        store_name=row.store_name,
        item_id=row.item_id,
        matched=row.matched,
        msku=row.msku,
        local_sku=row.local_sku,
        product_name=row.product_name,
        owner=row.owner,
        status=row.status,
        enrolled_at=row.enrolled_at,
        reviews_collected=row.reviews_collected,
        price_usd=row.price,
    )


@router.get(
    "/items",
    responses=ERRORS,
    operation_id="listSalesReviewAcceleratorItems",
    summary="评价加速器：一行 = 快照日 × 店铺 × 商品，商品信息来自 Listing 管理",
)
def list_items(
    request: Request,
    session: db_session,
    principal: reader,
    start: date,
    end: date,
    store_id: StoreIds = None,
    owner: Text = None,
    status: Text = None,
    sku_or_item: Text = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=service.MAX_PAGE_SIZE)] = 50,
) -> SuccessEnvelope[ReviewAccListData, None]:
    del principal
    filters = _filters(start, end, store_id, owner, status, sku_or_item)
    try:
        total, rows = service.page_rows(session, filters, page=page, page_size=page_size)
    except service.ReviewAcceleratorError as exc:
        raise _error(exc) from None
    return success_response(
        request,
        data=ReviewAccListData(
            page=page, page_size=page_size, total=total, rows=[_row(r) for r in rows]
        ),
    )


@router.get(
    "/summary",
    responses=ERRORS,
    operation_id="getSalesReviewAcceleratorSummary",
    summary="评价加速器统计卡：报名商品数、本周 / 本月新增评论、本月评价加速器费用",
)
def get_summary(
    request: Request,
    session: db_session,
    principal: reader,
    start: date,
    end: date,
    store_id: StoreIds = None,
    owner: Text = None,
    status: Text = None,
    sku_or_item: Text = None,
) -> SuccessEnvelope[ReviewAccSummaryRead, None]:
    del principal
    filters = _filters(start, end, store_id, owner, status, sku_or_item)
    try:
        result = service.summary(session, filters)
    except service.ReviewAcceleratorError as exc:
        raise _error(exc) from None
    return success_response(
        request,
        data=ReviewAccSummaryRead(
            latest_snapshot_date=result.latest_snapshot_date,
            enrolled_items=result.enrolled_items,
            week_new_reviews=result.week_new_reviews,
            month=result.month,
            month_new_reviews=result.month_new_reviews,
            month_fee_usd=result.month_fee_usd,
        ),
    )


@router.get(
    "/options",
    responses=ERRORS,
    operation_id="getSalesReviewAcceleratorOptions",
    summary="评价加速器筛选项：有快照的店铺（名称只从店铺维表取）、出现过的报名状态",
)
def get_options(
    request: Request, session: db_session, principal: reader
) -> SuccessEnvelope[ReviewAccOptionsRead, None]:
    del principal
    result = service.options(session)
    return success_response(
        request,
        data=ReviewAccOptionsRead(
            stores=[ReviewAccStoreRead(store_id=i, store_name=n) for i, n in result.stores],
            statuses=result.statuses,
        ),
    )


@router.get(
    "/items/export",
    response_class=Response,
    responses=ERRORS,
    operation_id="exportSalesReviewAcceleratorItems",
    summary="评价加速器导出 Excel：同页面筛选和排序，全部行，最多 5 万行（超过 422）",
)
def export_items(
    request: Request,
    session: db_session,
    principal: reader,
    allowed: exporter,
    start: date,
    end: date,
    store_id: StoreIds = None,
    owner: Text = None,
    status: Text = None,
    sku_or_item: Text = None,
) -> Response:
    del allowed
    filters = _filters(start, end, store_id, owner, status, sku_or_item)

    def load() -> tuple[int, list[service.SnapshotRow]]:
        try:
            service.check(filters)
        except service.ReviewAcceleratorError as exc:
            raise _error(exc) from None
        total = service.count_rows(session, filters)
        if total > EXPORT_MAX_ROWS:
            raise too_large(total)
        return total, service.all_rows(session, filters, limit=EXPORT_MAX_ROWS)

    return export_xlsx(
        session=session,
        request=request,
        principal=principal,
        page_key=export.PAGE_KEY,
        title="评价加速器",
        slug="review-accelerator",
        filters={
            "start": filters.start,
            "end": filters.end,
            "store_ids": filters.store_ids,
            "owner": filters.owner,
            "status": filters.status,
            "sku_or_item": filters.sku_or_item,
        },
        columns=export.columns(),
        load=load,
    )
