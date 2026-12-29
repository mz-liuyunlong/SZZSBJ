"""US Marketplace contracts. Reference slugs identify the reviewed API pages.

Unknown quotas start at one request/minute locally. Every non-GET uses the
existing write gate, including POST searches. Order and inventory writes
validate line items before signing.
"""

import json
import os
import re
from dataclasses import replace
from typing import Any, cast

from app.integrations.walmart import marketplace_write_schemas as writes
from app.integrations.walmart.contracts import ContractError, Field, Operation
from app.integrations.walmart.marketplace_transfers import transfer_limits
from app.integrations.walmart.public_wire import MAX_TRANSFER_BYTES, identity_digest
from app.integrations.walmart.reports_catalog import REPORT_REQUEST_BODY_SCHEMA


def _integer(name: str, low: int = 0, high: int | None = None) -> Field:
    bounds = {"minimum": low, **({"maximum": high} if high is not None else {})}
    return Field(name, "query", kind="integer", schema={"type": "integer", **bounds})


def _strings(limit: int) -> dict[str, Any]:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": limit,
        "items": {"type": "string", "minLength": 1},
    }


def _records(limit: int) -> dict[str, Any]:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": limit,
        "items": {"type": "object", "minProperties": 1},
    }


def _required_header(name: str) -> Field:
    return Field(name, "header", required=True, schema={"type": "string", "minLength": 1})


def _response_media(key: str) -> list[str]:
    if key in {
        "carrier_label_print",
        "inbound_label_generate",
        "inbound_label_download",
        "inbound_bol",
        "tax_form_download",
    }:
        return ["application/pdf", "application/octet-stream"]
    if key == "recon_legacy_file":
        return ["application/octet-stream", "application/zip", "text/csv"]
    return [
        "application/octet-stream",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
    ]


def _route(
    key: str,
    method: str,
    path: str,
    family: str,
    reference: str,
    limit: int,
    *,
    fields: tuple[Field, ...] = (),
    properties: dict[str, Any] | None = None,
    required: tuple[str, ...] = (),
    hourly: bool = False,
    group: str | None = None,
    download: bool = False,
) -> Operation:
    if key in {
        "wfs_quantity_recommendations",
        "wfs_unpublished",
        "tax_forms",
        "tax_form_download",
        "wfs_tracking",
        "inbound_quote_create",
        "inbound_booking_create",
        "inbound_booking_delete",
        "inbound_label_generate",
        "inbound_label_download",
        "inbound_bol",
        "inbound_schedule",
        "inbound_schedule_update",
    }:
        fields = (*fields, Field("WM_GLOBAL_VERSION", "header", required=True, enum=("3.1",)))
    basic = key in {
        "wfs_quantity_recommendations",
        "simplified_shipping_get",
        "simplified_shipping_create",
        "simplified_shipping_update",
        "simplified_shipping_fc_update",
    }
    write = method != "GET"
    schema: dict[str, Any] | None = (
        None
        if properties is None
        else {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "minProperties": 1,
            "additionalProperties": False,
        }
    )
    if schema is not None and key == "schedule_create":
        schema["oneOf"] = [
            {
                "type": "object",
                "properties": {"frequency": {"enum": [frequency]}},
                "required": ["frequency", "repeatsEvery", *extras],
            }
            for frequency, extras in {
                "HOURLY": [],
                "DAILY": ["hour"],
                "WEEKLY": ["hour", "dayOfWeek"],
                "MONTHLY": ["hour", "dayOfMonth"],
                "YEARLY": ["hour", "dayOfMonth", "monthOfYear"],
            }.items()
        ]
    if schema is not None and key == "assortment_reject":
        schema["oneOf"] = [
            {"type": "object", "required": [field]}
            for field in ("filterCriteria", "itemRecommendationUniqueIds")
        ]
    if schema is not None and key == "sem_campaign_recommendations":
        schema["minProperties"] = 0
    permission = f"action:walmart:{family}:write" if write else f"action:walmart:{family}:read"
    if key in {"order_refund", "return_refund", "order_cancel", "order_ship", "order_acknowledge"}:
        permission = f"action:walmart:{family}:{key}:write"
    return Operation(
        key=key,
        method=method,
        path=path,
        fields=fields,
        enabled=True,
        has_body=schema is not None,
        body_required=schema is not None and key != "sem_campaign_recommendations",
        request_schema=schema,
        source="https://developer.walmart.com/us-marketplace/reference/" + reference,
        family=family,
        permission=permission,
        mutating=write,
        response_kind="file" if download else "json",
        wire={
            **({"provider_basic": True} if basic else {}),
            **({"pending_file": True} if key == "inbound_label_download" else {}),
            "response_media": _response_media(key) if download else ["application/json"],
            **(
                transfer_limits(2_000_000 if schema or write else 0, MAX_TRANSFER_BYTES)
                if download
                else {
                    "max_request_bytes": 2_000_000 if schema or write else 0,
                    "max_response_bytes": 4 * 1024 * 1024,
                }
            ),
            **({"return_write_response": True} if write else {}),
            "rate_rules": [
                {"group": group or key, "limit": limit, "window_ms": 3600000 if hourly else 60000}
            ],
        },
    )


def _reports() -> tuple[Operation, ...]:
    # Separate keys bind each report family to its own supported versions.
    specs: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
        ("report_item_versions", ("ITEM",), ("v2", "v3", "v4", "v5", "v6")),
        ("report_item_performance_versions", ("ITEM_PERFORMANCE",), ("v2", "v3")),
        (
            "report_additional_v1",
            (
                "ASSORTMENT_RECOMMENDATIONS",
                "CANCELLATION",
                "DELIVERY_DEFECT",
                "INCENTIVES_ELIGIBLE_ENROLLED_REPORT",
                "PRICING_INSIGHTS_IMPROVE_BUYBOX_WINS",
                "PRICING_INSIGHTS_IMPROVE_PCS",
                "PRICING_INSIGHTS_ISSUES",
                "PRICING_INSIGHTS_REDUCED_REFERRAL_FEE_OPPORTUNITIES",
                "PRICING_INSIGHTS_REPRICER_OPPORTUNITIES",
                "PRICING_INSIGHTS_STALE_INVENTORY",
                "PRICING_INSIGHTS_UPDATE_REPRICER_PRICE",
                "RETURN_OVERRIDES",
                "RRF_ELIGIBLE_ENROLLED_REPORT",
                "SHIPPING_CONFIGURATION",
                "SHIPPING_PROGRAM",
                "WALMART_FUNDED_OPTED_OUT_REPORT",
            ),
            ("v1",),
        ),
    )
    return tuple(
        replace(
            _route(
                key,
                "POST",
                "/v3/reports/reportRequests",
                "reports",
                "generatereport",
                1,
                group="report_extensions_create",
                fields=(
                    Field("reportType", "query", required=True, enum=names),
                    Field("reportVersion", "query", required=True, enum=versions),
                ),
            ),
            has_body=True,
            body_required=True,
            request_schema={
                **REPORT_REQUEST_BODY_SCHEMA,
                "properties": {
                    **cast(dict[str, Any], REPORT_REQUEST_BODY_SCHEMA["properties"]),
                    **(
                        {
                            "dateGranularity": {
                                "type": "string",
                                "enum": ["DAILY", "WEEKLY", "MONTHLY", "QUARTERLY"],
                            }
                        }
                        if key == "report_item_performance_versions"
                        else {}
                    ),
                },
            },
        )
        for key, names, versions in specs
    )


_IDENTITIES = {
    "tax_forms": ("wm_partner_id", "wm.tenant_id"),
    "tax_form_download": ("wm_partner_id", "wm.tenant_id"),
    "mcs_channel_get": ("loggedinuser", "partnerId"),
    "mcs_channel_update": ("loggedinuser",),
    "wfs_unpublished": ("wm_audit.origin_source",),
}


def _bind_identities(operations: tuple[Operation, ...]) -> tuple[Operation, ...]:
    # Only digests enter signed contracts. Missing store metadata denies these
    # operations at admission without disabling the rest of the registry.
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError
        return row

    try:
        config = json.loads(
            os.environ.get("SZZSBJ_WALMART_MARKETPLACE_IDENTITIES", "{}"), object_pairs_hook=unique
        )
        allowed = {name for names in _IDENTITIES.values() for name in names}
        if (
            not isinstance(config, dict)
            or len(config) > 200
            or any(not re.fullmatch(r"(?:CN|HK)[0-9]{4}", store) for store in config)
            or any(
                not isinstance(row, dict)
                or not row.keys() <= allowed
                or not all(
                    isinstance(v, str)
                    and v.strip()
                    and v == v.strip()
                    and v.isascii()
                    and v.isprintable()
                    and len(v) <= 256
                    for v in row.values()
                )
                for row in config.values()
            )
        ):
            raise ValueError
    except ValueError:
        raise ContractError("WALMART_MARKETPLACE_IDENTITIES_INVALID") from None
    result = []
    for op in operations:
        names = _IDENTITIES.get(op.key)
        if names:
            pins = {
                store: identity_digest(store, {n: row[n] for n in names})
                for store, row in config.items()
                if all(n in row for n in names)
            }
            op = replace(op, wire={**(op.wire or {}), "identity_sha256": pins})
        result.append(op)
    return tuple(result)


def marketplace_extensions() -> tuple[Operation, ...]:
    return _bind_identities(_operations())


def _operations() -> tuple[Operation, ...]:
    return (
        *_reports(),
        _route(
            "catalog_search",
            "POST",
            "/v3/items/catalog/search",
            "items",
            "getcatalogsearch",
            200,
            fields=(
                _integer("page"),
                _integer("limit", 1),
                Field("nextCursor", "query"),
            ),
            properties={
                "query": {"type": "object", "minProperties": 1},
                "filters": {"type": "array", "minItems": 1, "maxItems": 1000},
                "sort": {"type": "object", "minProperties": 1},
            },
            group="catalog_search_shared",
        ),
        _route(
            "dispute_status",
            "POST",
            "/v3/items/dispute/duplicates/status",
            "items",
            "poststatus",
            10,
            properties={
                "issues": {
                    **_records(100),
                    "items": {
                        "type": "object",
                        "required": ["productId", "productIdType"],
                        "properties": {
                            "productId": {"type": "string", "minLength": 1},
                            "productIdType": {"type": "string", "minLength": 1},
                        },
                    },
                }
            },
            required=("issues",),
        ),
        _route(
            "dispute_contest",
            "POST",
            "/v3/items/dispute/duplicates/contest",
            "items",
            "postcontest",
            10,
            properties={
                "issues": {
                    **_records(100),
                    "items": {
                        "type": "object",
                        "required": ["productId", "productIdType"],
                        "properties": {
                            "productId": {"type": "string", "minLength": 1},
                            "productIdType": {"type": "string", "minLength": 1},
                        },
                    },
                }
            },
            required=("issues",),
        ),
        _route(
            "review_items_update",
            "PUT",
            "/v3/growth/reviews-accelerator/items/status",
            "growth",
            "bulkupdateitemstatus",
            100,
            properties={
                "status": {"type": "string", "enum": ["ENROLL", "DISENROLL"]},
                "items": _records(1000),
            },
            required=("items", "status"),
            hourly=True,
        ),
        _route(
            "assortment_reject",
            "PUT",
            "/v3/growth/assortment/recommendations/rejections",
            "growth",
            "rejectassortmentrecommendations-1",
            20,
            properties={
                "recommendationType": {"type": "string", "enum": ["ITEM"]},
                "filterCriteria": {"type": "object", "minProperties": 1},
                "itemRecommendationUniqueIds": _strings(100),
                "rejectionCodes": {
                    **_strings(1000),
                    "items": {
                        "type": "string",
                        "enum": [
                            "ITEM_DISCONTINUED",
                            "NOT_SELLING_THESE_ITEMS",
                            "ITEM_SEASONAL_OR_NOT_RELEVANT",
                            "COMPETITOR_ITEM",
                            "NOT_SELLING_THESE_CATEGORIES",
                            "NOT_AUTHORIZED",
                            "LIMITED_TO_OTHER_MARKETPLACE",
                            "NOT_SELLING_THESE_BRANDS",
                            "ALREADY_SELLING_ON_WALMART",
                            "ITEM_NOT_PROFITABLE",
                            "INVENTORY_NOT_AVAILABLE",
                            "HIGH_LOGISTICS_OR_FULFILLMENT_COST",
                            "WRONG_PRODUCT_INFO",
                            "OTHER_REASON",
                        ],
                    },
                },
                "customRejectionMessage": {"type": "string", "minLength": 1, "maxLength": 500},
            },
            required=("recommendationType", "rejectionCodes"),
            hourly=True,
        ),
        _route(
            "pricing_insights",
            "POST",
            "/v3/price/getPricingInsights",
            "price",
            "pricinginsights",
            2,
            required=("pageNumber",),
            properties={
                "pageNumber": {"type": "integer", "minimum": 0},
                "filter": {"type": "array", "minItems": 1, "maxItems": 1000},
                "searchCriteria": {"type": "object", "minProperties": 1},
                "sort": {"type": "object", "minProperties": 1},
            },
        ),
        _route(
            "repricer_create",
            "POST",
            "/v3/repricer/strategy",
            "price",
            "createstrategy",
            20,
            properties={
                "repricerStrategy": {"type": "string", "minLength": 1},
                "enabled": {"type": "boolean"},
                "enableRepricerForPromotion": {"type": "boolean"},
                "restoreSellerPriceWithoutTarget": {"type": "boolean"},
                "enableBuyboxMeetExternal": {"type": "boolean"},
                "compareWith3pOfferOnly": {"type": "boolean"},
                "strategies": {"type": "array", "minItems": 1, "maxItems": 1000},
            },
            hourly=True,
        ),
        _route(
            "repricer_update",
            "PUT",
            "/v3/repricer/strategy/{strategyCollectionId}",
            "price",
            "updatestrategy",
            10,
            fields=(Field("strategyCollectionId", "path", required=True),),
            properties={
                "repricerStrategy": {"type": "string", "minLength": 1},
                "enabled": {"type": "boolean"},
                "enableRepricerForPromotion": {"type": "boolean"},
                "restoreSellerPriceWithoutTarget": {"type": "boolean"},
                "enableBuyboxMeetExternal": {"type": "boolean"},
                "compareWith3pOfferOnly": {"type": "boolean"},
                "strategies": {"type": "array", "minItems": 1, "maxItems": 1000},
            },
            hourly=True,
        ),
        _route(
            "repricer_delete",
            "DELETE",
            "/v3/repricer/strategy/{strategyCollectionId}",
            "price",
            "deletestrategy",
            10,
            fields=(Field("strategyCollectionId", "path", required=True),),
            hourly=True,
        ),
        _route(
            "repricer_feed",
            "POST",
            "/v3/repricerFeeds",
            "price",
            "getrepricerfeed",
            6,
            properties={
                "ItemFeedHeader": {"type": "object", "minProperties": 1},
                "Item": _records(10000),
            },
            hourly=True,
        ),
        _route(
            "incentives_auto_enroll",
            "PUT",
            "/v3/price/incentives/wfpreference",
            "price",
            "updatewalmartfundedincentivesenrollmentstatus",
            1,
            fields=(Field("autoEnrollEnabled", "query", required=True, kind="boolean"),),
        ),
        _route(
            "cap_preference",
            "POST",
            "/v3/cppreference",
            "price",
            "optcapprograminprice",
            30,
            properties={
                "subsidyEnrolled": {"type": "boolean"},
                "subsidyPreference": {"type": "boolean"},
            },
        ),
        _route(
            "inventory_multinode_update",
            "PUT",
            "/v3/inventories/{sku}",
            "inventory",
            "updatemultinodeinventory",
            200,
            fields=(Field("sku", "path", required=True),),
            properties={"inventories": writes.INVENTORIES},
            required=("inventories",),
        ),
        _route(
            "wfs_quantity_recommendations",
            "POST",
            "/v3/wfs/recommendation/shipment-quantity",
            "wfs",
            "getshipmentquantityrecommendations",
            100,
            properties={
                "listOfGtins": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 1000,
                    "items": {"type": "string", "minLength": 1},
                },
                "listOfSkus": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 1000,
                    "items": {"type": "string", "minLength": 1},
                },
            },
        ),
        _route(
            "wfs_unpublished",
            "GET",
            "/v3/wfs/recommendation/unpublished",
            "wfs",
            "getunpublishedrecommendations",
            1,
            fields=(
                _required_header("wm_audit.origin_source"),
                _integer("limit", 1, 300),
                _integer("offset"),
                Field("customerFavorite", "query", kind="boolean"),
                Field("showInsights", "query", kind="boolean"),
                Field("sort_by", "query"),
                Field("sort_order", "query", enum=("ASC", "DESC")),
            ),
        ),
        _route(
            "shipnode_create",
            "POST",
            "/v3/settings/shipping/shipnodes",
            "shipping",
            "createfulfillmentcenter",
            10,
            properties={
                "shipNodeHeader": {"type": "object", "minProperties": 1},
                "shipNode": {"type": "array", "minItems": 1, "maxItems": 1000},
            },
        ),
        _route(
            "shipnode_update",
            "PUT",
            "/v3/settings/shipping/shipnodes",
            "shipping",
            "updatefulfillmentcenter",
            60,
            properties={
                "shipNodeHeader": {"type": "object", "minProperties": 1},
                "shipNode": {"type": "object", "minProperties": 1},
            },
        ),
        _route(
            "shipnode_associate",
            "POST",
            "/v3/settings/shipping/3plshipnodes",
            "shipping",
            "associate3pfulfillmentcenter",
            10,
            properties={
                "shipNodeHeader": {"type": "object", "minProperties": 1},
                "shipNode": {"type": "array", "minItems": 1, "maxItems": 1000},
            },
        ),
        _route(
            "items_onhold_search",
            "POST",
            "/v3/items/onhold/search",
            "items",
            "wercsfeedback",
            30,
            properties={
                "query": {"type": "object", "minProperties": 1},
                "filters": {"type": "array", "minItems": 1, "maxItems": 1000},
                "sort": {"type": "object", "minProperties": 1},
            },
            hourly=True,
        ),
        _route(
            "wfs_tracking",
            "GET",
            "/v3/fulfillment/inbound-shipments-tracking",
            "wfs",
            "getshipmenttracking",
            1,
            fields=(
                Field("shipmentId", "query", required=True),
                Field("responseGroup", "query"),
                Field("modeType", "query", required=True, enum=("Parcel", "LTL", "FTL")),
                _integer("limit", 1, 50),
                _integer("offset", 0, 50000),
            ),
        ),
        _route(
            "carrier_quote_legacy_get",
            "GET",
            "/v3/fulfillment/carrier-rate-quotes/{shipmentId}/{mode}",
            "wfs",
            "getcarrierratequote",
            150,
            fields=(
                Field("shipmentId", "path", required=True),
                Field("mode", "path", required=True),
            ),
        ),
        _route(
            "carrier_quote_legacy_create",
            "POST",
            "/v3/fulfillment/carrier-rate-quotes",
            "wfs",
            "createcarrierratequotes",
            8,
            properties={
                "shipmentId": {"type": "string", "minLength": 1},
                "shipmentSource": {"type": "string", "minLength": 1},
                "pickupFromDateTime": {"type": "string", "minLength": 1},
                "pickupToDateTime": {"type": "string", "minLength": 1},
                "deliveryFromDateTime": {"type": "string", "minLength": 1},
                "deliveryToDateTime": {"type": "string", "minLength": 1},
                "customer": {"type": "object", "minProperties": 1},
                "originLocation": {"type": "object", "minProperties": 1},
                "destinationLocation": {"type": "object", "minProperties": 1},
                "returnLocation": {"type": "object", "minProperties": 1},
                "shipmentPackages": {
                    **_records(500),
                    "items": {
                        "type": "object",
                        "required": [
                            "packageSequenceNumber",
                            "weight",
                            "weightUOM",
                            "length",
                            "height",
                            "width",
                            "lengthUOM",
                        ],
                        "properties": {
                            "packageSequenceNumber": {"type": "integer"},
                            "weight": {"type": "number", "minimum": -1, "maximum": 150},
                            "weightUOM": {"type": "string", "enum": ["LB"]},
                            "lengthUOM": {"type": "string", "enum": ["IN"]},
                            **{
                                d: {"type": "number", "minimum": -1}
                                for d in ("length", "height", "width")
                            },
                        },
                    },
                },
                "mode": {"type": "string", "minLength": 1},
                "freightClass": {"type": "string", "minLength": 1},
                "declaredValue": {"type": "integer"},
                "loadTypes": {"type": "array", "minItems": 1, "maxItems": 1000},
            },
            required=("shipmentId", "originLocation", "shipmentPackages", "mode"),
        ),
        _route(
            "carrier_quote_confirm",
            "POST",
            "/v3/fulfillment/carrier-rate-quote/confirm",
            "wfs",
            "confirmcarrierratequote",
            8,
            properties={
                "shipmentId": {"type": "string", "minLength": 1},
                "quoteId": {"type": "string", "minLength": 1},
                "mode": {"type": "string", "minLength": 1},
            },
            required=("shipmentId",),
        ),
        _route(
            "carrier_label_print",
            "POST",
            "/v3/fulfillment/carrier-label/{shipmentId}",
            "wfs",
            "printcarrierlabel",
            30,
            fields=(Field("shipmentId", "path", required=True),),
            properties={"shipDate": {"type": "string", "format": "date-time"}},
            required=("shipDate",),
            download=True,
        ),
        _route(
            "inbound_quote_create",
            "POST",
            "/v3/fulfillment/inbound-shipments-quote",
            "wfs",
            "createcarrierratequote",
            10,
            properties={"payload": {"type": "object", "minProperties": 1}},
            required=("payload",),
        ),
        _route(
            "inbound_booking_create",
            "POST",
            "/v3/fulfillment/inbound-shipments-booking",
            "wfs",
            "submitbookingquotes",
            8,
            properties={"payload": {"type": "object", "minProperties": 1}},
            required=("payload",),
        ),
        _route(
            "inbound_booking_delete",
            "DELETE",
            "/v3/fulfillment/inbound-shipments-booking",
            "wfs",
            "voidcarrierratequotes",
            10,
            fields=(
                Field("shipmentId", "query", required=True),
                Field("mode", "query", required=True, enum=("Parcel", "LTL", "FTL")),
            ),
        ),
        _route(
            "inbound_label_generate",
            "POST",
            "/v3/fulfillment/generate-label",
            "wfs",
            "generatelabel",
            20,
            properties={"payload": {"type": "object", "minProperties": 1}},
            required=("payload",),
            download=True,
        ),
        _route(
            "inbound_label_download",
            "GET",
            "/v3/fulfillment/download-label",
            "wfs",
            "downloadlabel",
            300,
            fields=(
                Field("shipmentId", "query", required=True),
                Field("labelType", "query", required=True),
                Field("labelSize", "query", required=True),
            ),
            download=True,
        ),
        _route(
            "inbound_bol",
            "GET",
            "/v3/fulfillment/inbound-shipments-bol",
            "wfs",
            "printbilloflading",
            10,
            fields=(
                Field("shipmentId", "query", required=True),
                Field("mode", "query", required=True),
            ),
            download=True,
        ),
        _route(
            "inbound_schedule",
            "GET",
            "/v3/fulfillment/inbound-seller-schedule",
            "wfs",
            "inboundsellerschedule",
            1,
            fields=(
                Field("quoteType", "query", required=True),
                Field("shipmentId", "query", required=True),
                Field("quoteId", "query", required=True),
            ),
        ),
        _route(
            "inbound_schedule_update",
            "POST",
            "/v3/fulfillment/inbound-schedule-update",
            "wfs",
            "updatepickupschedulequote",
            1,
            properties={"payload": {"type": "object", "minProperties": 1}},
            required=("payload",),
        ),
        _route(
            "orders_wfs_list",
            "GET",
            "/v3/orders",
            "orders",
            "getallorders",
            5000,
            group="provider_orders_list",
            fields=(
                Field("shipNodeType", "query", required=True, enum=("WFSFulfilled",)),
                *(
                    Field(name, "query")
                    for name in (
                        "sku",
                        "customerOrderId",
                        "purchaseOrderId",
                        "createdStartDate",
                        "createdEndDate",
                        "fromExpectedShipDate",
                        "toExpectedShipDate",
                        "lastModifiedStartDate",
                        "lastModifiedEndDate",
                        "shippingProgramType",
                    )
                ),
                Field(
                    "status",
                    "query",
                    enum=("Created", "Acknowledged", "Shipped", "Delivered", "Cancelled"),
                ),
                Field("orderType", "query", enum=("REGULAR", "REPLACEMENT", "PREORDER")),
                *(
                    Field(name, "query", kind="boolean")
                    for name in (
                        "productInfo",
                        "replacementInfo",
                        "incentiveInfo",
                    )
                ),
                _integer("limit", 1, 200),
                Field("nextCursor", "query"),
            ),
        ),
        _route(
            "mcs_order_create",
            "POST",
            "/v3/fulfillment/orders-fulfillments",
            "wfs",
            "createfulfillment",
            600,
            properties={
                "header": {"type": "object", "minProperties": 1},
                "payload": {"type": "object", "minProperties": 1},
            },
            required=("payload",),
        ),
        _route(
            "mcs_order_promise",
            "POST",
            "/v3/fulfillment/orders-fulfillments/fetchOrderPromiseOptions",
            "wfs",
            "promisefulfillments",
            20,
            properties={
                "header": {"type": "object", "minProperties": 1},
                "payload": {"type": "object", "minProperties": 1},
            },
            required=("payload",),
        ),
        _route(
            "mcs_order_cancel",
            "POST",
            "/v3/fulfillment/orders-fulfillments/cancel",
            "wfs",
            "cancelfulfillment",
            600,
            properties={
                "header": {"type": "object", "minProperties": 1},
                "payload": {"type": "object", "minProperties": 1},
            },
            required=("payload",),
        ),
        _route(
            "mcs_return_create",
            "POST",
            "/v3/fulfillment/return-orders",
            "wfs",
            "createreturnfulfillment",
            60,
            properties={
                "header": {"type": "object", "minProperties": 1},
                "payload": {"type": "object", "minProperties": 1},
            },
            required=("header", "payload"),
        ),
        _route(
            "mcs_return_cancel",
            "POST",
            "/v3/fulfillment/return-orders/{orderId}/cancel",
            "wfs",
            "cancelreturnfulfillment",
            60,
            fields=(Field("orderId", "path", required=True),),
        ),
        _route(
            "mcs_channel_create",
            "POST",
            "/v3/fulfillment/orders-fulfillments/channel-details",
            "wfs",
            "mcsselleronboarding",
            1,
            properties={
                "header": {"type": "object", "minProperties": 1},
                "payload": {"type": "object", "minProperties": 1},
            },
            required=("payload",),
        ),
        _route(
            "mcs_channel_get",
            "GET",
            "/v3/fulfillment/orders-fulfillments/channel-details",
            "wfs",
            "getmcssellerorderchannelids",
            1,
            fields=(
                Field("partnerId", "query", required=True),
                _required_header("loggedInUser"),
                Field("wm_mart_id", "header", required=True, enum=("202",)),
            ),
        ),
        _route(
            "mcs_channel_update",
            "PUT",
            "/v3/fulfillment/orders-fulfillments/channel-details",
            "wfs",
            "updatemcsselleronboarding",
            1,
            fields=(_required_header("loggedInUser"),),
            properties={
                "header": {"type": "object", "minProperties": 1},
                "payload": {"type": "object", "minProperties": 1},
            },
            required=("payload",),
        ),
        _route(
            "order_acknowledge",
            "POST",
            "/v3/orders/{purchaseOrderId}/acknowledge",
            "orders",
            "acknowledgeorders-1",
            60,
            fields=(Field("purchaseOrderId", "path", required=True),),
        ),
        _route(
            "order_ship",
            "POST",
            "/v3/orders/{purchaseOrderId}/shipping",
            "orders",
            "shippingupdates-1",
            60,
            fields=(
                Field("purchaseOrderId", "path", required=True),
                Field("processMode", "query", enum=("PARTIAL_UPDATE",)),
            ),
            properties={"orderShipment": writes.ORDER_SHIPMENT},
            required=("orderShipment",),
        ),
        _route(
            "order_cancel",
            "POST",
            "/v3/orders/{purchaseOrderId}/cancel",
            "orders",
            "cancelorderlines-1",
            60,
            fields=(Field("purchaseOrderId", "path", required=True),),
            properties={"orderCancellation": writes.ORDER_CANCELLATION},
            required=("orderCancellation",),
        ),
        _route(
            "order_refund",
            "POST",
            "/v3/orders/{purchaseOrderId}/refund",
            "orders",
            "refundorderlines-1",
            60,
            fields=(Field("purchaseOrderId", "path", required=True),),
            properties={"orderRefund": writes.ORDER_REFUND},
            required=("orderRefund",),
        ),
        _route(
            "return_refund",
            "POST",
            "/v3/returns/{returnOrderId}/refund",
            "returns",
            "issuerefund",
            60,
            fields=(Field("returnOrderId", "path", required=True),),
            properties=writes.RETURN_REFUND_FIELDS,
            required=("customerOrderId", "refundLines"),
        ),
        _route(
            "shipping_template_create",
            "POST",
            "/v3/settings/shipping/templates",
            "shipping",
            "createshippingtemplates",
            60,
            properties={
                "name": {"type": "string", "minLength": 1},
                "type": {"type": "string", "minLength": 1},
                "rateModelType": {"type": "string", "minLength": 1},
                "status": {"type": "string", "minLength": 1},
                "shippingMethods": {"type": "array", "minItems": 1, "maxItems": 1000},
                "shippingType": {"type": "string", "minLength": 1},
                "fulfillmentCenterIds": {"type": "array", "minItems": 1, "maxItems": 1000},
            },
        ),
        _route(
            "shipping_template_update",
            "PUT",
            "/v3/settings/shipping/templates/{templateId}",
            "shipping",
            "updateshippingtemplates",
            100,
            fields=(Field("templateId", "path", required=True),),
            properties={
                "name": {"type": "string", "minLength": 1},
                "type": {"type": "string", "enum": ["DEFAULT", "CUSTOM", "DELIVERR"]},
                "rateModelType": {
                    "type": "string",
                    "enum": ["TIERED_PRICING", "PER_SHIPMENT_PRICING"],
                },
                "status": {"type": "string", "enum": ["ACTIVE", "INACTIVE"]},
                "shippingMethods": _records(1000),
                "shippingType": {"type": "string", "minLength": 1},
                "fulfillmentCenterIds": {"type": "array", "minItems": 1, "maxItems": 1000},
            },
            required=("name", "type", "rateModelType", "status", "shippingMethods"),
        ),
        _route(
            "shipping_template_delete",
            "DELETE",
            "/v3/settings/shipping/templates/{templateId}",
            "shipping",
            "deleteshippingtemplatedetails",
            100,
            fields=(Field("templateId", "path", required=True),),
        ),
        _route(
            "item_associations",
            "POST",
            "/v3/items/associations",
            "items",
            "getitemassociations",
            200,
            properties={"items": _records(50)},
            required=("items",),
            group="catalog_search_shared",
        ),
        _route(
            "shipping_account_create",
            "POST",
            "/v3/settings/shipping/account",
            "shipping",
            "createaccountlevelsettings",
            10,
            properties={
                "carrierWeekendCalendar": {"type": "object", "minProperties": 1},
                "calendarDayOffOverrides": {"type": "object", "minProperties": 1},
            },
            required=("calendarDayOffOverrides",),
        ),
        _route(
            "shipping_account_update",
            "PUT",
            "/v3/settings/shipping/account",
            "shipping",
            "updateaccountlevelsettings",
            100,
            properties={
                "carrierWeekendCalendar": {"type": "object", "minProperties": 1},
                "calendarDayOffOverrides": {"type": "object", "minProperties": 1},
            },
            required=("calendarDayOffOverrides",),
        ),
        _route(
            "simplified_shipping_get",
            "GET",
            "/v3/settings/shipping/simplifiedshippingsettings",
            "shipping",
            "getsimplifiedshippingsettings",
            50,
        ),
        _route(
            "simplified_shipping_create",
            "POST",
            "/v3/settings/shipping/simplifiedshippingsettings/account",
            "shipping",
            "createsimplifiedshippingsettings",
            5,
            properties={"simplifiedShippingSettings": {"type": "object", "minProperties": 1}},
            required=("simplifiedShippingSettings",),
        ),
        _route(
            "simplified_shipping_update",
            "PUT",
            "/v3/settings/shipping/simplifiedshippingsettings/account",
            "shipping",
            "updatesimplifiedshippingsettings",
            25,
            properties={"simplifiedShippingSettings": {"type": "object", "minProperties": 1}},
            required=("simplifiedShippingSettings",),
        ),
        _route(
            "simplified_shipping_fc_update",
            "PUT",
            "/v3/settings/shipping/simplifiedshippingsettings/fulfillmentcenter",
            "shipping",
            "updatefclevelsimplifiedshippingsettings",
            25,
            properties={"simplifiedShippingSettings": {"type": "object", "minProperties": 1}},
            required=("simplifiedShippingSettings",),
        ),
        _route(
            "shipping_estimate",
            "POST",
            "/v3/shipping/labels/shipping-estimates",
            "shipping",
            "getshippingestimate",
            100,
            properties={
                "boxDimensions": {"type": "object", "minProperties": 1},
                "deliverByDate": {"type": "string", "minLength": 1},
                "shipByDate": {"type": "string", "minLength": 1},
                "fromAddress": {"type": "object", "minProperties": 1},
                "toAddress": {"type": "object", "minProperties": 1},
                "carriers": {"type": "array", "minItems": 1, "maxItems": 1000},
                "packageType": {"type": "string", "minLength": 1},
                "includeServicesNotMeetingDeliveryPromise": {"type": "boolean"},
                "purchaseOrderId": {"type": "string", "minLength": 1},
                "boxItems": {"type": "array", "minItems": 1, "maxItems": 1000},
                "addOns": {"type": "boolean"},
                "hasBattery": {"type": "boolean"},
            },
            required=(
                "boxDimensions",
                "fromAddress",
                "toAddress",
                "packageType",
                "purchaseOrderId",
                "boxItems",
            ),
        ),
        _route(
            "label_create",
            "POST",
            "/v3/shipping/labels",
            "shipping",
            "createlabel",
            100,
            properties={
                "packageType": {"type": "string", "minLength": 1},
                "boxDimensions": {"type": "object", "minProperties": 1},
                "boxItems": {"type": "array", "minItems": 1, "maxItems": 1000},
                "fromAddress": {"type": "object", "minProperties": 1},
                "purchaseOrderId": {"type": "string", "minLength": 1},
                "carrierName": {"type": "string", "minLength": 1},
                "carrierServiceType": {"type": "string", "minLength": 1},
                "addOns": {
                    **_strings(1000),
                    "items": {"type": "string", "enum": ["SIGNATURE", "INSURANCE"]},
                },
                "returnAddress": {"type": "object", "minProperties": 1},
                "hasBattery": {"type": "boolean"},
                "hazmat": {"type": "boolean"},
                "hazmatConsent": {"type": "string", "enum": ["FULLY_REGULATED", "REGULATED"]},
                "accountType": {"type": "string", "minLength": 1},
                "shipOnDate": {
                    "type": "string",
                    "format": "date",
                    "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
                },
            },
            required=(
                "packageType",
                "boxDimensions",
                "boxItems",
                "purchaseOrderId",
                "carrierName",
                "carrierServiceType",
            ),
        ),
        _route(
            "label_discard",
            "DELETE",
            "/v3/shipping/labels/carriers/{carrierShortName}/trackings/{trackingNo}",
            "shipping",
            "discardlabel",
            100,
            fields=(
                Field("carrierShortName", "path", required=True),
                Field("trackingNo", "path", required=True),
            ),
        ),
        _route(
            "scan_form",
            "POST",
            "/v3/shipping/scan-form",
            "shipping",
            "scanform",
            100,
            properties={
                "scanFormId": {"type": "string", "minLength": 1},
                "carrierName": {"type": "string", "minLength": 1},
                "shipOnDate": {
                    "type": "string",
                    "format": "date",
                    "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
                },
                "fromAddress": {"type": "object", "minProperties": 1},
                "trackingNumbers": _strings(200),
                "carrierServiceType": {"type": "string", "minLength": 1},
                "documentFormat": {"type": "string", "minLength": 1},
            },
            required=(
                "scanFormId",
                "carrierName",
                "shipOnDate",
                "fromAddress",
                "trackingNumbers",
                "documentFormat",
            ),
        ),
        _route(
            "negative_feedback_summary",
            "GET",
            "/v3/insights/performance/negativeFeedback/summary",
            "insights",
            "getnegativefeedback",
            1,
            fields=(_integer("reportDuration", 1),),
        ),
        _route(
            "negative_feedback_report",
            "GET",
            "/v3/insights/performance/negativeFeedback/report",
            "insights",
            "getnegativefeedbackreport",
            1,
            fields=(_integer("reportDuration", 1),),
            download=True,
        ),
        _route(
            "item_not_received_summary",
            "GET",
            "/v3/insights/performance/itemNotReceived/summary",
            "insights",
            "getinr",
            1,
            fields=(_integer("reportDuration", 1),),
        ),
        _route(
            "item_not_received_report",
            "GET",
            "/v3/insights/performance/itemNotReceived/report",
            "insights",
            "getinrreport",
            1,
            fields=(_integer("reportDuration", 1),),
            download=True,
        ),
        _route(
            "returns_metric_summary",
            "GET",
            "/v3/insights/performance/returns/summary",
            "insights",
            "getreturns-1",
            1,
            fields=(
                _integer("reportDuration", 1),
                Field("conditionType", "query", enum=("ALL", "NEW", "RESOLD")),
            ),
        ),
        _route(
            "returns_metric_report",
            "GET",
            "/v3/insights/performance/returns/report",
            "insights",
            "getreturnreport",
            1,
            fields=(
                _integer("reportDuration", 1),
                Field("conditionType", "query", enum=("NEW", "RESOLD")),
            ),
            download=True,
        ),
        _route(
            "refunds_metric_summary",
            "GET",
            "/v3/insights/performance/refunds/summary",
            "insights",
            "getrefunds",
            1,
            fields=(_integer("reportDuration", 1),),
        ),
        _route(
            "refunds_metric_report",
            "GET",
            "/v3/insights/performance/refunds/report",
            "insights",
            "getrefundsordersreport",
            1,
            fields=(_integer("reportDuration", 1),),
            download=True,
        ),
        _route(
            "late_shipment_summary",
            "GET",
            "/v3/insights/performance/lateShipment/summary",
            "insights",
            "getlsr",
            1,
            fields=(
                Field(
                    "reportDuration",
                    "query",
                    kind="integer",
                    schema={"type": "integer", "enum": [14, 30, 60, 90]},
                ),
                Field("shippingMethod", "query", enum=("ALL_METHODS", "TWO_DAY", "ONE_DAY")),
            ),
        ),
        _route(
            "late_shipment_report",
            "GET",
            "/v3/insights/performance/lateShipment/report",
            "insights",
            "getlsrreport",
            1,
            fields=(
                Field(
                    "reportDuration",
                    "query",
                    kind="integer",
                    schema={"type": "integer", "enum": [14, 30, 60, 90]},
                ),
                Field("shippingMethod", "query", enum=("ALL_METHODS", "TWO_DAY", "ONE_DAY")),
            ),
            download=True,
        ),
        _route(
            "recon_legacy_file",
            "GET",
            "/v3/report/reconreport/reconFile",
            "recon",
            "getreconreportv1-1",
            100,
            fields=(
                Field("reportDate", "query", required=True),
                Field("reportVersion", "query", enum=("v1",)),
            ),
            download=True,
        ),
        _route(
            "entity_match", "GET", "/v3/settings/entitymatchprofile", "tax", "getentitymatch", 300
        ),
        _route(
            "tax_forms",
            "GET",
            "/v1/settings/gettaxformprofile",
            "tax",
            "gettaxforms",
            300,
            fields=(_required_header("WM_PARTNER_ID"), _required_header("WM.TENANT_ID")),
        ),
        _route(
            "tax_form_download",
            "GET",
            "/v1/settings/downloadtaxformprofile",
            "tax",
            "downloadtaxform",
            60,
            fields=(
                _required_header("WM_PARTNER_ID"),
                _required_header("WM.TENANT_ID"),
                Field("payoutYear", "query", required=True),
                Field("taxFormType", "query", required=True),
                Field("formId", "query", required=True),
            ),
            download=True,
        ),
        _route(
            "sem_item_recommendations",
            "GET",
            "/v3/advertising/sem/items/recommendations",
            "sem",
            "getitemrecommendations",
            10,
            group="provider_sem_items_recommendations",
            fields=(_integer("limit", 1, 200),),
        ),
        _route(
            "sem_campaign_recommendations",
            "POST",
            "/v3/advertising/sem/campaigns/recommendations/search",
            "sem",
            "searchcampaignrecommendations",
            10,
            properties={
                "page": {
                    "type": "object",
                    "required": ["offset", "limit"],
                    "properties": {
                        "offset": {"type": "integer", "minimum": 0},
                        "limit": {"type": "integer", "minimum": 1},
                    },
                    "additionalProperties": False,
                },
                "sort": {
                    "type": "object",
                    "required": ["field", "order"],
                    "properties": {
                        "field": {"type": "string", "enum": ["adspend"]},
                        "order": {"type": "string", "enum": ["ASC", "DESC"]},
                    },
                    "additionalProperties": False,
                },
                "filters": {
                    **_records(2),
                    "items": {
                        "type": "object",
                        "required": ["field", "values"],
                        "properties": {
                            "field": {
                                "type": "string",
                                "enum": ["campaignIds", "recommendationType"],
                            },
                            "values": _strings(10000),
                        },
                        "additionalProperties": False,
                    },
                },
            },
        ),
        _route(
            "webhook_subscribe",
            "POST",
            "/v3/webhooks/subscriptions",
            "webhooks",
            "createsubscription",
            200,
            properties={"events": {"type": "array", "minItems": 1, "maxItems": 1000}},
            required=("events",),
        ),
        _route(
            "webhook_delete",
            "DELETE",
            "/v3/webhooks/subscriptions/{subscriptionId}",
            "webhooks",
            "deletesubscription",
            10,
            fields=(Field("subscriptionId", "path", required=True),),
        ),
        _route(
            "webhook_test",
            "POST",
            "/v3/webhooks/test",
            "webhooks",
            "testnotification",
            10,
            properties={
                "eventType": {"type": "string", "minLength": 1},
                "eventVersion": {"type": "string", "minLength": 1},
                "resourceName": {"type": "string", "minLength": 1},
                "eventUrl": {"type": "string", "minLength": 1},
                "authDetails": {"type": "object", "minProperties": 1},
                "headers": {"type": "object", "minProperties": 1},
            },
            required=("eventType", "eventVersion", "resourceName", "eventUrl"),
        ),
        _route(
            "schedule_create",
            "POST",
            "/v3/reports/schedules",
            "reports",
            "createreportschedule",
            60,
            fields=(
                Field("reportType", "query", required=True),
                Field("reportVersion", "query"),
            ),
            properties={
                "frequency": {"type": "string", "minLength": 1},
                "repeatsEvery": {"type": "integer", "minimum": 1},
                "hour": {"type": "integer", "minimum": 0, "maximum": 23},
                "dayOfMonth": {"type": "integer", "minimum": 1, "maximum": 31},
                "dayOfWeek": {"type": "integer", "minimum": 0, "maximum": 6},
                "monthOfYear": {"type": "integer", "minimum": 1, "maximum": 12},
                "scheduleStartDate": {
                    "type": "string",
                    "format": "date",
                    "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
                },
                "filters": {"type": "object", "minProperties": 1},
            },
            required=("frequency",),
        ),
        _route(
            "schedule_update",
            "PUT",
            "/v3/reports/schedules/{scheduleId}",
            "reports",
            "updatereportschedule",
            60,
            fields=(Field("scheduleId", "path", required=True),),
            properties={
                "repeatsEvery": {"type": "integer", "minimum": 1},
                "hour": {"type": "integer", "minimum": 0, "maximum": 23},
                "dayOfMonth": {"type": "integer", "minimum": 1, "maximum": 31},
                "dayOfWeek": {"type": "integer", "minimum": 0, "maximum": 6},
                "monthOfYear": {"type": "integer", "minimum": 1, "maximum": 12},
                "scheduleStartDate": {
                    "type": "string",
                    "format": "date",
                    "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
                },
            },
        ),
        _route(
            "schedule_delete",
            "DELETE",
            "/v3/reports/schedules/{scheduleId}",
            "reports",
            "deletereportschedule",
            60,
            fields=(Field("scheduleId", "path", required=True),),
        ),
        _route(
            "departments_list",
            "GET",
            "/v3/utilities/taxonomy/departments",
            "items",
            "getdepartmentlist",
            1,
        ),
        _route(
            "department_categories",
            "GET",
            "/v3/utilities/taxonomy/departments/{departmentId}",
            "items",
            "getcategories",
            1,
            fields=(Field("departmentId", "path", required=True),),
        ),
        _route(
            "carrier_quote_legacy_cancel",
            "DELETE",
            "/v3/fulfillment/carrier-rate-quote/{shipmentId}",
            "wfs",
            "voidcarrierratequote",
            1,
            fields=(Field("shipmentId", "path", required=True),),
        ),
    )
