"""US Marketplace extensions for the shared, independently approved gateway.

Registration is not store authorization. Rate defaults are documented by Walmart;
response caps are local transport bounds, not provider limits.
"""

from app.integrations.walmart.contracts import Field, Operation
from app.integrations.walmart.marketplace_extensions import marketplace_extensions
from app.integrations.walmart.public_feed_catalog import reviewed_feed_operations
from app.integrations.walmart.public_wire import MAX_TRANSFER_BYTES

REFERENCE = "https://developer.walmart.com/us-marketplace/reference/"
RATE_SOURCE = "https://developer.walmart.com/us-marketplace/docs/rate-limiting"


def _get(
    key: str,
    path: str,
    family: str,
    reference: str,
    limit: int,
    fields: tuple[Field, ...] = (),
    *,
    window_ms: int = 60_000,
    kind: str = "json",
    rate_group: str | None = None,
    lowercase_market: bool = False,
) -> Operation:
    return Operation(
        key=key,
        method="GET",
        path=path,
        fields=fields,
        source=REFERENCE + reference,
        enabled=True,
        family=family,
        permission=f"action:walmart:{family}:read",
        response_kind=kind,
        wire={
            **({"lowercase_market": True} if lowercase_market else {}),
            "response_media": [
                {
                    "json": "application/json",
                    "file": "application/octet-stream",
                    "pdf": "application/pdf",
                    "zip": "application/zip",
                }[kind]
            ],
            "max_request_bytes": 0,
            "max_response_bytes": 4 * 1024 * 1024 if kind == "json" else MAX_TRANSFER_BYTES,
            **({"large_transfer": True} if kind != "json" else {}),
            "rate_rules": [{"group": rate_group or key, "limit": limit, "window_ms": window_ms}],
        },
    )


def _positive(name: str, *, maximum: int = 2_147_483_647) -> Field:
    return Field(
        name,
        "query",
        kind="integer",
        schema={"type": "integer", "minimum": 1, "maximum": maximum},
    )


def _path_id(name: str) -> Field:
    return Field(name, "path", required=True, schema={"type": "string", "minLength": 1})


def _required_query(name: str) -> Field:
    return Field(name, "query", required=True, schema={"type": "string", "minLength": 1})


def reviewed_public_operations() -> tuple[Operation, ...]:
    """Return reviewed contracts only. Store authorization is independent."""
    duration = (_positive("reportDuration"),)
    shipping_method = (
        *duration,
        Field("shippingMethod", "query", enum=("ALL_METHODS", "TWO_DAY", "ONE_DAY")),
    )
    mcs_page = (
        _positive("limit", maximum=50),
        Field(
            "offset",
            "query",
            kind="integer",
            schema={"type": "integer", "minimum": 0, "maximum": 50000},
        ),
        Field("fromOrderDate", "query", schema={"type": "string", "format": "date"}),
        Field("toOrderDate", "query", schema={"type": "string", "format": "date"}),
    )
    return (
        *reviewed_feed_operations(),
        *marketplace_extensions(),
        *(
            _get(
                key,
                "/v3/insights/performance/" + metric + "/report",
                "insights",
                ref,
                1,
                shipping_method if metric in {"otd", "vtr"} else duration,
                kind="file",
            )
            for key, metric, ref in (
                ("seller_response_rate_report", "srr", "getsrrordersreport"),
                ("cancellations_report", "cancellations", "getcancellationsordersreport"),
                ("on_time_delivery_report", "otd", "getotdordersreport"),
                ("valid_tracking_rate_report", "vtr", "getvtrordersreport"),
                ("sss_on_time_shipment_report", "sss/ots", "getorderssssotsreport"),
                ("sss_carrier_method_accuracy_report", "sss/cma", "getordersssscmareport"),
                ("sss_ship_from_location_accuracy_report", "sss/sfla", "getordersssssflareport"),
            )
        ),
        _get(
            "report_schedules_list",
            "/v3/reports/schedules",
            "reports",
            "getallreportschedules",
            100,
            (Field("reportType", "query", required=True, enum=("ITEM", "INVENTORY", "BUYBOX")),),
        ),
        _get(
            "wfs_inventory_health_download",
            "/v3/report/wfs/getInventoryHealthReport",
            "wfs",
            "getinventoryhealthreport",
            5,
            kind="file",
        ),
        _get(
            "wfs_inventory_reconciliation_download",
            "/v3/report/wfs/inventoryReconciliationReport",
            "wfs",
            "getinventoryreconciliationreport",
            1,
            (
                Field(
                    "monthYear",
                    "query",
                    required=True,
                    schema={"type": "string", "pattern": r"^(0[1-9]|1[0-2])-[0-9]{4}$"},
                ),
                Field("gtin", "query"),
                Field("WM_GLOBAL_VERSION", "header", required=True, enum=("3.1",)),
            ),
            lowercase_market=True,
            window_ms=3_600_000,
            kind="file",
        ),
        _get(
            "shipping_scan_form_download",
            "/v3/shipping/scan-form",
            "operations",
            "getscanformbymanifestid",
            100,
            (_required_query("manifestId"),),
            kind="file",
        ),
        _get(
            "shipping_label_pdf",
            "/v3/shipping/labels/carriers/{carrierShortName}/trackings/{trackingNo}",
            "operations",
            "getlabelbytrackingandcarrier",
            100,
            (_path_id("carrierShortName"), _path_id("trackingNo")),
            kind="pdf",
        ),
        _get(
            "feed_error_report",
            "/v3/feeds/{feedId}/errorReport",
            "feeds",
            "getfeederrorreport",
            60,
            (
                _path_id("feedId"),
                Field("feedType", "query", required=True, enum=("FITMENT_ACES", "FITMENT_PIES")),
            ),
            window_ms=3_600_000,
            kind="zip",
        ),
        _get(
            "items_groups_count",
            "/v3/items/groups/count",
            "marketplace",
            "getvariantcount",
            100,
            (Field("variantGroupId", "query"),),
        ),
        _get(
            "items_count_by_status",
            "/v3/items/count",
            "marketplace",
            "getcountbystatus",
            200,
            (
                Field(
                    "status",
                    "query",
                    enum=("PUBLISHED", "UNPUBLISHED", "SYSTEM_PROBLEM", "IN_PROGRESS", "ALL"),
                ),
            ),
            rate_group="items_taxonomy",
        ),
        _get(
            "items_gtin_exemption_status",
            "/v3/items/gtin-exemption/status",
            "marketplace",
            "getgtinexemption",
            100,
            (
                Field("category", "query"),
                Field("productType", "query"),
                Field("brand", "query"),
                Field(
                    "exemptionStatus",
                    "query",
                    enum=("APPROVED", "DENIED", "PROCESSING", "NEEDS_INFO", "CLOSED"),
                ),
                Field("submissionId", "query"),
                Field("submissionTimeFrom", "query", kind="integer"),
                Field("submissionTimeUpto", "query", kind="integer"),
                Field(
                    "sortBy",
                    "query",
                    enum=(
                        "category",
                        "productType",
                        "brand",
                        "exemptionStatus",
                        "submissionId",
                        "submissionTime",
                    ),
                ),
                Field("sortOrder", "query", enum=("ASC", "DESC")),
                Field("nextCursor", "query"),
                _positive("limit", maximum=1000),
            ),
        ),
        _get(
            "items_assets_list",
            "/v3/items/assets",
            "marketplace",
            "getallassets",
            50,
            (
                _positive("page"),
                _positive("limit"),
                Field(
                    "linkedGtins",
                    "query",
                    kind="array",
                    schema={"type": "array", "items": {"type": "string"}},
                ),
                Field("richMediaTitle", "query"),
                Field("richMediaType", "query", enum=("VIDEO",)),
            ),
        ),
        _get(
            "promotional_prices_get",
            "/v3/promo/sku/{sku}",
            "operations",
            "getpromotionalprices",
            1000,
            (_path_id("sku"),),
        ),
        _get(
            "wfs_inbound_shipment_errors",
            "/v3/fulfillment/inbound-shipment-errors",
            "wfs",
            "getinboundordererrors",
            10,
            (Field("offset", "query"), Field("limit", "query"), Field("inboundOrderId", "query")),
        ),
        _get(
            "shipping_template_activation_status",
            "/v3/settings/shipping/templates/activationStatus",
            "misc",
            "getshippingtemplateactivationstatus",
            10,
        ),
        _get(
            "shipping_shipnodes_coverage",
            "/v3/settings/shipping/shipnodes/coverage",
            "misc",
            "getcoverageforfulfillmentcenters",
            100,
        ),
        _get(
            "shipping_third_party_providers",
            "/v3/settings/shipping/3plproviders",
            "misc",
            "get3pfulfillmentproviders",
            10,
        ),
        _get(
            "api_platform_status",
            "/v3/utilities/apiStatus",
            "misc",
            "getapiplatformstatus",
            100,
        ),
        _get(
            "shipping_labels_by_purchase_order",
            "/v3/shipping/labels/purchase-orders/{purchaseOrderId}",
            "operations",
            "getlabel",
            100,
            (_path_id("purchaseOrderId"),),
        ),
        _get(
            "report_schedule_get",
            "/v3/reports/schedules/{scheduleId}",
            "reports",
            "getsinglereportschedule",
            100,
            (_path_id("scheduleId"),),
        ),
        _get(
            "seller_response_rate_summary",
            "/v3/insights/performance/srr/summary",
            "insights",
            "getsrr",
            1,
            duration,
        ),
        _get(
            "valid_tracking_rate_summary",
            "/v3/insights/performance/vtr/summary",
            "insights",
            "getvtr",
            1,
            shipping_method,
        ),
        _get(
            "on_time_delivery_summary",
            "/v3/insights/performance/otd/summary",
            "insights",
            "getotd",
            1,
            shipping_method,
        ),
        _get(
            "cancellations_summary",
            "/v3/insights/performance/cancellations/summary",
            "insights",
            "getcancel",
            1,
            duration,
        ),
        _get(
            "sss_on_time_shipment_summary",
            "/v3/insights/performance/sss/ots/summary",
            "insights",
            "getots",
            1,
            duration,
        ),
        _get(
            "sss_carrier_method_accuracy_summary",
            "/v3/insights/performance/sss/cma/summary",
            "insights",
            "getcma",
            1,
            duration,
        ),
        _get(
            "sss_ship_from_location_accuracy_summary",
            "/v3/insights/performance/sss/sfla/summary",
            "insights",
            "getsfla",
            1,
            duration,
        ),
        _get(
            "assortment_recommendation_variants",
            "/v3/growth/assortment/recommendations/variants",
            "growth",
            "getassortmentrecommendationvariants",
            500,
            (_required_query("primaryVariantItemId"), Field("nextCursor", "query")),
            window_ms=3_600_000,
        ),
        _get(
            "assortment_recommendation_trends",
            "/v3/growth/assortment/recommendations/trends",
            "growth",
            "getassortmentrecommendationtrends-1",
            500,
            (_required_query("recommendationUniqueId"), Field("trendTypes", "query")),
            window_ms=3_600_000,
        ),
        _get(
            "repricer_strategies_list",
            "/v3/repricer/strategies",
            "operations",
            "getstrategies",
            50,
            window_ms=3_600_000,
        ),
        _get(
            "mcs_fulfillment_orders_status",
            "/v3/fulfillment/orders-fulfillments/status",
            "wfs",
            "getfulfillmentordersstatus",
            20,
            (
                *mcs_page,
                Field("orderNumber", "query"),
                Field("trackingNumber", "query"),
                Field("shipmentNumber", "query"),
                Field("sortOrder", "query", enum=("asc", "desc")),
                Field("sortBy", "query", enum=("orderDate",)),
            ),
        ),
        _get(
            "mcs_return_orders_status",
            "/v3/fulfillment/return-orders",
            "wfs",
            "getreturnordersstatus",
            60,
            mcs_page,
        ),
    )
