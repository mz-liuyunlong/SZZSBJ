"""WooCommerce product management: authenticated catalog access."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.core.api import ApiError, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import (
    has_permission,
    require_any_permission,
    require_capability,
    require_permission,
)
from app.modules.woocommerce_config.service import WooCommerceConfigError

from .permissions import (
    CATALOG_VIEW,
    LISTING_VIEW,
    PERFORMANCE_VIEW,
    WooScope,
    deny_scope,
    resolve_woo_scope,
)
from .price_edit import PriceEditRequest, update_price
from .service import (
    ListingLookup,
    RuleWrite,
    read_catalog,
    read_listing_links,
    read_product_description,
    read_rules,
    read_sync_stores,
    save_rules,
)

router = APIRouter(prefix="/api/woocommerce/products", tags=["WooCommerce products"])
CatalogReader = Annotated[Principal, Depends(require_permission(CATALOG_VIEW))]
ListingLinkReader = Annotated[
    Principal, Depends(require_any_permission(LISTING_VIEW, PERFORMANCE_VIEW))
]
SyncReader = Annotated[Principal, Depends(require_permission("page:data-center:task-center:view"))]
Scope = Annotated[WooScope, Depends(resolve_woo_scope)]
Admin = Annotated[
    Principal,
    Depends(
        require_capability(
            "page:products:woocommerce-product-management:view",
            "action:products:woocommerce-product-management:rules-view",
        )
    ),
]
# Reuse the existing pricing action; do not grant remote writes with read access alone.
PRICE_EDIT_PERMISSION = "action:products:product-management:recalculate-pricing"


@router.get(
    "", response_model=SuccessEnvelope[dict[str, object], None], operation_id="listWooCatalog"
)
def list_products(
    request: Request,
    principal: CatalogReader,
    scope: Scope,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(50, ge=1, le=1000),
    keyword: str = Query("", max_length=255),
    search_type: Literal["all", "name", "sku", "id"] = "all",
    store: Annotated[list[UUID] | None, Query()] = None,
    brand: Annotated[list[str] | None, Query()] = None,
    stock: Annotated[list[str] | None, Query()] = None,
    description: Annotated[list[Literal["complete", "unconfirmed"]] | None, Query()] = None,
    link_status: Literal["all", "linked", "unlinked"] = "all",
    status: Literal["all", "publish", "draft", "pending", "private", "other"] = "all",
    sort_key: str = Query("listedAt", max_length=32),
    sort_order: Literal["ascend", "descend"] = "descend",
):
    if scope.stores is not None and not scope.stores:
        deny_scope()
    store = store or []
    brand = brand or []
    stock = stock or []
    description = description or []
    if any(len(v) > 200 for v in (store, brand, stock, description)):
        raise ApiError(code="WOO_FILTER_LIMIT", status_code=422)
    try:
        data = read_catalog(
            page=page,
            page_size=page_size,
            keyword=keyword,
            search_type=search_type,
            stores_filter=store,
            brands_filter=brand,
            stock_filter=stock,
            description_filter=description,
            link_status=link_status,
            status=status,
            sort_key=sort_key,
            sort_order=sort_order,
            visible_store_ids=scope.stores,
            listing_accounts=scope.accounts
            if has_permission(principal, LISTING_VIEW)
            else frozenset(),
        )
        can_edit_price = has_permission(principal, PRICE_EDIT_PERMISSION)
        for row in data["items"]:
            row["canEditPrice"] = can_edit_price
        return success_response(request, data=data, meta=None)
    except WooCommerceConfigError as exc:
        raise ApiError(code=exc.code, status_code=exc.status) from None


@router.get(
    "/rules",
    response_model=SuccessEnvelope[dict[str, object], None],
    operation_id="getWooProductRules",
)
def get_rules(request: Request, _: Admin):
    try:
        return success_response(request, data=read_rules(), meta=None)
    except WooCommerceConfigError as exc:
        raise ApiError(code=exc.code, status_code=exc.status) from None


@router.put(
    "/rules",
    response_model=SuccessEnvelope[dict[str, object], None],
    operation_id="saveWooProductRules",
)
def put_rules(
    request: Request,
    payload: RuleWrite,
    principal: Annotated[
        Principal,
        Depends(
            require_capability(
                "page:products:woocommerce-product-management:view",
                "action:products:woocommerce-product-management:rules-edit",
            )
        ),
    ],
):
    try:
        return success_response(
            request, data=save_rules(payload, actor=principal.user_id), meta=None
        )
    except WooCommerceConfigError as exc:
        raise ApiError(code=exc.code, status_code=exc.status) from None


@router.post(
    "/listing-links",
    response_model=SuccessEnvelope[list[dict[str, object]], None],
    operation_id="lookupWooListingLinks",
)
def listing_links(request: Request, payload: ListingLookup, _: ListingLinkReader, scope: Scope):
    identities = [
        item
        for item in payload.identities
        if scope.accounts is None or item.source_account_ref in scope.accounts
    ]
    return success_response(
        request,
        data=read_listing_links(
            ListingLookup(identities=identities), visible_store_ids=scope.stores
        ),
        meta=None,
    )


@router.get(
    "/sync-stores",
    response_model=SuccessEnvelope[list[dict[str, str]], None],
    operation_id="listWooSyncStoreLabels",
)
def sync_store_labels(request: Request, _: SyncReader, scope: Scope):
    return success_response(request, data=read_sync_stores(scope.stores), meta=None)


@router.get(
    "/description/{store_id}/{product_id}",
    response_model=SuccessEnvelope[dict[str, object], None],
    operation_id="getWooProductDescription",
)
def product_description(
    request: Request,
    store_id: UUID,
    product_id: int,
    _: CatalogReader,
    scope: Scope,
):
    scope.require_store(store_id)
    if not 0 < product_id <= 9223372036854775807:
        raise ApiError(code="WOO_PRODUCT_ID_INVALID", status_code=422)
    try:
        return success_response(
            request, data=read_product_description(store_id, product_id), meta=None
        )
    except WooCommerceConfigError as exc:
        raise ApiError(code=exc.code, status_code=exc.status) from None


@router.put(
    "/{store_id}/{product_id}/price",
    response_model=SuccessEnvelope[dict[str, object], None],
    operation_id="updateWooProductPrice",
)
def put_product_price(
    request: Request,
    store_id: UUID,
    product_id: int,
    payload: PriceEditRequest,
    _: CatalogReader,
    principal: Annotated[Principal, Depends(require_permission(PRICE_EDIT_PERMISSION))],
    scope: Scope,
):
    scope.require_store(store_id)
    try:
        return success_response(
            request,
            data=update_price(store_id, product_id, payload, actor=principal.user_id),
            meta=None,
        )
    except WooCommerceConfigError as exc:
        raise ApiError(code=exc.code, status_code=exc.status) from None


@router.get(
    "/publish-records",
    response_model=SuccessEnvelope[dict[str, object], None],
    operation_id="listWooPublishRecords",
)
def publish_records(
    request: Request,
    _: Annotated[
        Principal,
        Depends(
            require_capability(
                "page:products:woocommerce-product-management:view",
                "action:products:woocommerce-product-management:publish-records",
            )
        ),
    ],
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(50, ge=1, le=200),
):
    from .auto_publish_repository import read_records

    return success_response(request, data=read_records(page, page_size), meta=None)
