from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_any_permission, require_permission
from app.db.session import get_db_session
from app.modules.data_pages.daily_sales_export import (
    DAILY_SALES_EXPORT_COLUMNS,
    export_daily_sales_csv,
)
from app.modules.data_pages.field_access import (
    ORDER_PROFIT_GROSS_PROFIT_PERMISSION,
    ORDER_PROFIT_MARGIN_PERMISSION,
    filter_daily_sales_list_data,
    filter_order_profit_export_columns,
    filter_order_profit_list_data,
    filter_order_profit_trend_data,
    require_sales_sort_access,
)
from app.modules.data_pages.lifecycle_manual import set_manual_lifecycle
from app.modules.data_pages.listing_exact_facets import compact_facet_label
from app.modules.data_pages.order_profit_export import (
    ORDER_PROFIT_EXPORT_COLUMNS,
    export_order_profit_csv,
)
from app.modules.data_pages.registry import (
    DATA_PAGE_API_REGISTRY,
    registry_source_objects,
)
from app.modules.data_pages.schemas import (
    DailySalesListData,
    DailySalesQuery,
    DailySalesReadMeta,
    DataPageFilterOptionsData,
    ListingArchiveActionData,
    ListingArchiveRequest,
    ListingGptAnalysisLinkRead,
    ListingGptAnalysisLinkUpdateRequest,
    ListingLifecycleBatchSetData,
    ListingLifecycleBatchSetRequest,
    ListingManagementBatchSearchRequest,
    ListingManagementExactRequest,
    ListingManagementFacetBatchData,
    ListingManagementFacetBatchRequest,
    ListingManagementFacetData,
    ListingManagementFacetRequest,
    ListingManagementFilterOptionsData,
    ListingManagementListData,
    ListingManagementQuery,
    ListingManagementReadMeta,
    ListingManagementSummaryData,
    ListingTagBatchSetData,
    ListingTagBatchSetRequest,
    ListingTagCreateRequest,
    ListingTagListData,
    ListingTagRead,
    ListingTagUpdateRequest,
    OrderProfitListData,
    OrderProfitQuery,
    OrderProfitReadMeta,
    OrderProfitTrendData,
)
from app.modules.data_pages.service import (
    DailySalesService,
    ListingManagementService,
    OrderProfitService,
)
from app.modules.integration_sync.dependencies import require_source_account_scope

router = APIRouter(tags=["DATA-PAGES"])
db_session = Annotated[Session, Depends(get_db_session)]
source_scope = Annotated[frozenset[str], Depends(require_source_account_scope)]
_DAILY_SALES_REGISTRY = DATA_PAGE_API_REGISTRY["daily_sales"]
_ORDER_PROFIT_REGISTRY = DATA_PAGE_API_REGISTRY["order_profit"]
_LISTING_REGISTRY = DATA_PAGE_API_REGISTRY["listing_management"]
daily_sales_principal = Annotated[
    Principal,
    Depends(require_permission(_DAILY_SALES_REGISTRY.permission)),
]
order_profit_principal = Annotated[
    Principal,
    Depends(require_permission(_ORDER_PROFIT_REGISTRY.permission)),
]
listing_principal = Annotated[
    Principal,
    Depends(require_permission(_LISTING_REGISTRY.permission)),
]

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
    500: {"model": ErrorEnvelope},
}


def _daily_sales_meta(
    *,
    latest_calculated_at: datetime | None,
    page: int,
    page_size: int,
    total: int,
    partial: bool,
    input_missing: bool,
) -> DailySalesReadMeta:
    return DailySalesReadMeta(
        source_objects=registry_source_objects("daily_sales"),
        latest_calculated_at=latest_calculated_at,
        page=page,
        page_size=page_size,
        total=total,
        partial=partial,
        input_missing=input_missing,
    )


def _order_profit_meta(
    *,
    latest_calculated_at: datetime | None,
    page: int,
    page_size: int,
    total: int,
    partial: bool,
    input_missing: bool,
) -> OrderProfitReadMeta:
    return OrderProfitReadMeta(
        source_objects=registry_source_objects("order_profit"),
        latest_calculated_at=latest_calculated_at,
        page=page,
        page_size=page_size,
        total=total,
        partial=partial,
        input_missing=input_missing,
    )


def _listing_meta(
    *,
    latest_calculated_at: datetime | None,
    page: int,
    page_size: int,
    total: int,
) -> ListingManagementReadMeta:
    return ListingManagementReadMeta(
        source_objects=[
            *registry_source_objects("listing_management"),
            "mart_listing_ad_status_current",
        ],
        latest_calculated_at=latest_calculated_at,
        page=page,
        page_size=page_size,
        total=total,
    )


def _has_missing_costs(items: Any) -> bool:
    return any(item.missing_cost_codes for item in items)


def _is_partial(items: Any) -> bool:
    return any(item.cost_status != "complete" for item in items)


@router.get(
    "/api/data-pages/filter-options",
    response_model=SuccessEnvelope[DataPageFilterOptionsData, Any],
    responses=ERRORS,
)
def get_data_page_filter_options(
    request: Request,
    query: Annotated[DailySalesQuery, Query()],
    session: db_session,
    _: daily_sales_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[DataPageFilterOptionsData, Any]:
    return success_response(
        request,
        data=DailySalesService(session).filter_options(query, account_refs),
        meta=None,
    )


@router.get(
    f"{_ORDER_PROFIT_REGISTRY.route_path}/filter-options",
    response_model=SuccessEnvelope[DataPageFilterOptionsData, Any],
    responses=ERRORS,
)
def get_order_profit_filter_options(
    request: Request,
    query: Annotated[OrderProfitQuery, Query()],
    session: db_session,
    _: order_profit_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[DataPageFilterOptionsData, Any]:
    return success_response(
        request,
        data=OrderProfitService(session).filter_options(query, account_refs),
        meta=None,
    )


@router.get(
    f"{_DAILY_SALES_REGISTRY.route_path}/export",
    response_class=Response,
    responses=ERRORS,
)
def export_daily_sales(
    query: Annotated[DailySalesQuery, Depends()],
    session: db_session,
    principal: daily_sales_principal,
    account_refs: source_scope,
    period: Annotated[Literal["day", "month"], Query()] = "day",
    dimension: Annotated[Literal["item_id", "sku", "msku"], Query()] = "item_id",
    columns: Annotated[str | None, Query()] = None,
) -> Response:
    require_sales_sort_access(
        query.sort_field,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
    )
    columns = filter_order_profit_export_columns(
        columns,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
        available_columns=tuple(DAILY_SALES_EXPORT_COLUMNS),
    )
    csv_text, filename = export_daily_sales_csv(
        DailySalesService(session),
        query=query,
        account_refs=account_refs,
        period=period,
        dimension=dimension,
        columns=columns,
    )

    return Response(
        content=csv_text.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.get(
    _DAILY_SALES_REGISTRY.route_path,
    response_model=SuccessEnvelope[DailySalesListData, DailySalesReadMeta],
    responses=ERRORS,
)
def list_daily_sales(
    request: Request,
    query: Annotated[DailySalesQuery, Query()],
    session: db_session,
    principal: daily_sales_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[DailySalesListData, DailySalesReadMeta]:
    require_sales_sort_access(
        query.sort_field,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
    )
    data, total, latest_calculated_at = DailySalesService(session).list_daily_sales(
        query,
        account_refs,
        principal=principal,
    )
    data = filter_daily_sales_list_data(
        data,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
    )
    return success_response(
        request,
        data=data,
        meta=_daily_sales_meta(
            latest_calculated_at=latest_calculated_at,
            page=query.page,
            page_size=query.page_size,
            total=total,
            partial=_is_partial(data.items),
            input_missing=_has_missing_costs(data.items),
        ),
    )


@router.get(
    _ORDER_PROFIT_REGISTRY.route_path,
    response_model=SuccessEnvelope[OrderProfitListData, OrderProfitReadMeta],
    responses=ERRORS,
)
def list_order_profit(
    request: Request,
    query: Annotated[OrderProfitQuery, Query()],
    session: db_session,
    principal: order_profit_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[OrderProfitListData, OrderProfitReadMeta]:
    require_sales_sort_access(
        query.sort_field,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
    )
    data, total, latest_calculated_at = OrderProfitService(session).list_order_profit(
        query=query,
        account_refs=account_refs,
    )
    data = filter_order_profit_list_data(
        data,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
    )
    return success_response(
        request,
        data=data,
        meta=_order_profit_meta(
            latest_calculated_at=latest_calculated_at,
            page=query.page,
            page_size=query.page_size,
            total=total,
            partial=_is_partial(data.items),
            input_missing=_has_missing_costs(data.items),
        ),
    )


@router.get(
    f"{_ORDER_PROFIT_REGISTRY.route_path}/export",
    response_class=Response,
    responses=ERRORS,
)
def export_order_profit(
    query: Annotated[OrderProfitQuery, Depends()],
    session: db_session,
    principal: order_profit_principal,
    account_refs: source_scope,
    period: Annotated[Literal["day", "month"], Query()] = "day",
    dimension: Annotated[Literal["item_id", "sku", "msku"], Query()] = "item_id",
    columns: Annotated[str | None, Query()] = None,
) -> Response:
    require_sales_sort_access(
        query.sort_field,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
    )
    columns = filter_order_profit_export_columns(
        columns,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
        available_columns=tuple(ORDER_PROFIT_EXPORT_COLUMNS),
    )
    csv_text, filename = export_order_profit_csv(
        OrderProfitService(session),
        query=query,
        account_refs=account_refs,
        period=period,
        dimension=dimension,
        columns=columns,
    )

    return Response(
        content=csv_text.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.get(
    f"{_ORDER_PROFIT_REGISTRY.route_path}/trend",
    response_model=SuccessEnvelope[OrderProfitTrendData, Any],
    responses=ERRORS,
)
def order_profit_trend(
    request: Request,
    query: Annotated[OrderProfitQuery, Query()],
    session: db_session,
    principal: order_profit_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[OrderProfitTrendData, Any]:
    data = OrderProfitService(session).order_profit_trend(
        query=query,
        account_refs=account_refs,
    )
    data = filter_order_profit_trend_data(
        data,
        can_view_gross_profit=has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
        can_view_profit_margin=has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION),
    )
    return success_response(
        request,
        data=data,
        meta=None,
    )


@router.post(
    f"{_LISTING_REGISTRY.route_path}/export/batch-search",
    dependencies=[Depends(require_any_permission("page:products:listing-management:view"))],
    response_class=Response,
    responses=ERRORS,
)
def export_listing_management_batch_search(
    payload: ListingManagementBatchSearchRequest,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> Response:
    """Read-only CSV export using a validated JSON batch instead of a long GET URL."""
    csv_text = ListingManagementService(session).export_listing_csv(
        payload.as_query(),
        account_refs,
        columns=",".join(payload.columns) if payload.columns else None,
    )
    filename = f"listing-management-{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv"
    return Response(
        content=csv_text.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/api/listings/walmart/export",
    dependencies=[Depends(require_any_permission("page:products:listing-management:view"))],
    response_class=Response,
    responses=ERRORS,
)
def export_listing_management(
    query: Annotated[ListingManagementQuery, Depends()],
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
    columns: Annotated[str | None, Query()] = None,
) -> Response:
    csv_text = ListingManagementService(session).export_listing_csv(
        query,
        account_refs,
        columns=columns,
    )
    filename = f"listing-management-{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv"

    return Response(
        content=csv_text.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.get(
    "/api/listings/tags",
    response_model=SuccessEnvelope[ListingTagListData, Any],
    responses=ERRORS,
)
def list_listing_tags(
    request: Request,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingTagListData, Any]:
    return success_response(
        request,
        data=ListingManagementService(session).list_tags(account_refs),
        meta=None,
    )


@router.post(
    "/api/listings/tags",
    response_model=SuccessEnvelope[ListingTagRead, Any],
    responses=ERRORS,
)
def create_listing_tag(
    request: Request,
    payload: ListingTagCreateRequest,
    session: db_session,
    _: listing_principal,
) -> SuccessEnvelope[ListingTagRead, Any]:
    try:
        data = ListingManagementService(session).create_tag(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return success_response(request, data=data, meta=None)


@router.patch(
    "/api/listings/tags/{tag_id}",
    response_model=SuccessEnvelope[ListingTagRead, Any],
    responses=ERRORS,
)
def update_listing_tag(
    request: Request,
    tag_id: str,
    payload: ListingTagUpdateRequest,
    session: db_session,
    _: listing_principal,
) -> SuccessEnvelope[ListingTagRead, Any]:
    try:
        data = ListingManagementService(session).update_tag(tag_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return success_response(request, data=data, meta=None)


@router.delete(
    "/api/listings/tags/{tag_id}",
    response_model=SuccessEnvelope[dict[str, bool], Any],
    responses=ERRORS,
)
def delete_listing_tag(
    request: Request,
    tag_id: str,
    session: db_session,
    _: listing_principal,
) -> SuccessEnvelope[dict[str, bool], Any]:
    try:
        ListingManagementService(session).delete_tag(tag_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return success_response(request, data={"deleted": True}, meta=None)


@router.post(
    "/api/listings/tags/batch-set",
    response_model=SuccessEnvelope[ListingTagBatchSetData, Any],
    responses=ERRORS,
)
def batch_set_listing_tags(
    request: Request,
    payload: ListingTagBatchSetRequest,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingTagBatchSetData, Any]:
    try:
        data = ListingManagementService(session).batch_set_tags(
            payload=payload,
            account_refs=account_refs,
        )
    except PermissionError as exc:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return success_response(request, data=data, meta=None)


@router.get(
    f"{_LISTING_REGISTRY.route_path}/summary",
    response_model=SuccessEnvelope[ListingManagementSummaryData, Any],
    responses=ERRORS,
)
def listing_summary(
    request: Request,
    query: Annotated[ListingManagementQuery, Query()],
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementSummaryData, Any]:
    return success_response(
        request,
        data=ListingManagementService(session).listing_summary(query, account_refs),
        meta=None,
    )


@router.post(
    f"{_LISTING_REGISTRY.route_path}/summary/batch-search",
    response_model=SuccessEnvelope[ListingManagementSummaryData, Any],
    responses=ERRORS,
)
def listing_summary_batch_search(
    request: Request,
    payload: ListingManagementBatchSearchRequest,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementSummaryData, Any]:
    return success_response(
        request,
        data=ListingManagementService(session).listing_summary(payload.as_query(), account_refs),
        meta=None,
    )


@router.get(
    f"{_LISTING_REGISTRY.route_path}/filter-options",
    response_model=SuccessEnvelope[ListingManagementFilterOptionsData, Any],
    responses=ERRORS,
)
def listing_filter_options(
    request: Request,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementFilterOptionsData, Any]:
    return success_response(
        request,
        data=ListingManagementService(session).listing_filter_options(account_refs),
        meta=None,
    )


# The data-page view permission is insufficient for manual lifecycle writes.
@router.post(
    f"{_LISTING_REGISTRY.route_path}/lifecycle/batch-set",
    response_model=SuccessEnvelope[ListingLifecycleBatchSetData, Any],
    responses=ERRORS,
)
def set_listing_lifecycle_batch(
    request: Request,
    payload: ListingLifecycleBatchSetRequest,
    session: db_session,
    principal: Annotated[
        Principal,
        Depends(require_permission("action:products:listing-management:edit-lifecycle")),
    ],
    account_refs: source_scope,
) -> SuccessEnvelope[ListingLifecycleBatchSetData, Any]:
    try:
        updated, unchanged = set_manual_lifecycle(
            session=session,
            listing_ids=payload.listing_ids,
            stage=payload.stage,
            reason=payload.reason,
            actor_ref=str(principal.user_id),
            account_refs=account_refs,
        )
    except PermissionError as exc:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return success_response(
        request,
        data=ListingLifecycleBatchSetData(
            updated_listings=updated, unchanged_listings=unchanged, stage=payload.stage
        ),
        meta=None,
    )


@router.post(
    f"{_LISTING_REGISTRY.route_path}/{{listing_id}}/archive",
    dependencies=[Depends(require_any_permission("page:products:listing-management:view"))],
    response_model=SuccessEnvelope[ListingArchiveActionData, Any],
    responses=ERRORS,
)
def archive_listing_management_item(
    request: Request,
    listing_id: str,
    payload: ListingArchiveRequest,
    session: db_session,
    principal: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingArchiveActionData, Any]:
    try:
        data = ListingManagementService(session).archive_listing(
            listing_id=listing_id,
            account_refs=account_refs,
            actor_ref=principal.user_id,
            reason=payload.reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return success_response(request, data=data, meta=None)


@router.post(
    f"{_LISTING_REGISTRY.route_path}/{{listing_id}}/restore",
    dependencies=[Depends(require_any_permission("page:products:listing-management:view"))],
    response_model=SuccessEnvelope[ListingArchiveActionData, Any],
    responses=ERRORS,
)
def restore_listing_management_item(
    request: Request,
    listing_id: str,
    session: db_session,
    principal: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingArchiveActionData, Any]:
    try:
        data = ListingManagementService(session).restore_listing(
            listing_id=listing_id,
            account_refs=account_refs,
            actor_ref=principal.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return success_response(request, data=data, meta=None)


@router.get(
    f"{_LISTING_REGISTRY.route_path}/{{listing_id}}/gpt-analysis",
    response_model=SuccessEnvelope[ListingGptAnalysisLinkRead, Any],
    responses=ERRORS,
)
def get_listing_gpt_analysis(
    request: Request,
    listing_id: str,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingGptAnalysisLinkRead, Any]:
    try:
        data = ListingManagementService(session).get_gpt_analysis_link(
            listing_id=listing_id,
            account_refs=account_refs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return success_response(request, data=data, meta=None)


@router.put(
    f"{_LISTING_REGISTRY.route_path}/{{listing_id}}/gpt-analysis",
    response_model=SuccessEnvelope[ListingGptAnalysisLinkRead, Any],
    responses=ERRORS,
)
def update_listing_gpt_analysis(
    request: Request,
    listing_id: str,
    payload: ListingGptAnalysisLinkUpdateRequest,
    session: db_session,
    principal: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingGptAnalysisLinkRead, Any]:
    try:
        data = ListingManagementService(session).update_gpt_analysis_link(
            listing_id=listing_id,
            payload=payload,
            account_refs=account_refs,
            actor_ref=principal.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return success_response(request, data=data, meta=None)


@router.post(
    f"{_LISTING_REGISTRY.route_path}/batch-search",
    response_model=SuccessEnvelope[ListingManagementListData, ListingManagementReadMeta],
    responses=ERRORS,
)
def list_walmart_listings_batch_search(
    request: Request,
    payload: ListingManagementBatchSearchRequest,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementListData, ListingManagementReadMeta]:
    query = payload.as_query()
    data, total, latest_calculated_at = ListingManagementService(session).list_listings(
        query, account_refs
    )
    return success_response(
        request,
        data=data,
        meta=_listing_meta(
            latest_calculated_at=latest_calculated_at,
            page=query.page,
            page_size=query.page_size,
            total=total,
        ),
    )


@router.get(
    _LISTING_REGISTRY.route_path,
    response_model=SuccessEnvelope[ListingManagementListData, ListingManagementReadMeta],
    responses=ERRORS,
)
def list_walmart_listings(
    request: Request,
    query: Annotated[ListingManagementQuery, Query()],
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementListData, ListingManagementReadMeta]:
    data, total, latest_calculated_at = ListingManagementService(session).list_listings(
        query,
        account_refs,
    )
    return success_response(
        request,
        data=data,
        meta=_listing_meta(
            latest_calculated_at=latest_calculated_at,
            page=query.page,
            page_size=query.page_size,
            total=total,
        ),
    )


@router.post(
    f"{_LISTING_REGISTRY.route_path}/query",
    response_model=SuccessEnvelope[ListingManagementListData, ListingManagementReadMeta],
    responses=ERRORS,
)
def query_listing_exact(
    request: Request,
    payload: ListingManagementExactRequest,
    session: db_session,
    principal: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementListData, ListingManagementReadMeta]:
    return list_walmart_listings_batch_search(request, payload, session, principal, account_refs)


@router.post(
    f"{_LISTING_REGISTRY.route_path}/summary/query",
    response_model=SuccessEnvelope[ListingManagementSummaryData, Any],
    responses=ERRORS,
)
def summary_listing_exact(
    request: Request,
    payload: ListingManagementExactRequest,
    session: db_session,
    principal: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementSummaryData, Any]:
    return listing_summary_batch_search(request, payload, session, principal, account_refs)


@router.post(
    f"{_LISTING_REGISTRY.route_path}/export/query",
    dependencies=[Depends(require_any_permission("page:products:listing-management:view"))],
    response_class=Response,
    responses=ERRORS,
)
def export_listing_exact(
    payload: ListingManagementExactRequest,
    session: db_session,
    principal: listing_principal,
    account_refs: source_scope,
) -> Response:
    return export_listing_management_batch_search(payload, session, principal, account_refs)


@router.post(
    f"{_LISTING_REGISTRY.route_path}/facet-options",
    response_model=SuccessEnvelope[ListingManagementFacetData, Any],
    responses=ERRORS,
)
def listing_exact_facet_options(
    request: Request,
    payload: ListingManagementFacetRequest,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementFacetData, Any]:
    result = ListingManagementService(session).listing_exact_facet_options(
        payload.as_query(), account_refs, payload.field, payload.offset, payload.limit
    )
    return success_response(request, data=result, meta=None)


@router.post(
    f"{_LISTING_REGISTRY.route_path}/facet-options/batch",
    response_model=SuccessEnvelope[ListingManagementFacetBatchData, Any],
    responses=ERRORS,
)
def listing_exact_facet_batch_options(
    request: Request,
    payload: ListingManagementFacetBatchRequest,
    session: db_session,
    _: listing_principal,
    account_refs: source_scope,
) -> SuccessEnvelope[ListingManagementFacetBatchData, Any]:
    # Sequential reads on the same scoped session; never parallelize a Session.
    service = ListingManagementService(session)
    query = payload.as_query()
    if payload.complete:
        if any(payload.fields.values()):
            raise HTTPException(status_code=422, detail="Complete facet offsets must be zero")
        try:
            items = service.listing_complete_facet_batch(query, account_refs, list(payload.fields))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        items = {
            field: service.listing_exact_facet_options(
                query, account_refs, field, offset, payload.limit
            )
            for field, offset in payload.fields.items()
        }
    if payload.complete and payload.compact_labels:
        for page in items.values():
            for option in page.options:
                if compact_facet_label(option.value, option.label) == "":
                    option.label = ""
    return success_response(request, data=ListingManagementFacetBatchData(items=items), meta=None)
