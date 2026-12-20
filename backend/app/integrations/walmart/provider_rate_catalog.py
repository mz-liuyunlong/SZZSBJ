"""Main-project defaults for verified packaged Walmart operation quotas.

Values use US Marketplace defaults or explicitly noted local fallbacks as
per-store admission ceilings. Walmart may assign seller/app-specific limits;
observed token headers and 429 replenishment data can tighten a live bucket.
This catalog does not grant provider or store permission.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.walmart import public_wire
from app.integrations.walmart.reports_catalog import REPORT_TYPES

MINUTE = 60_000
HOUR = 3_600_000


def _rule(
    group: str,
    limit: int,
    window_ms: int,
    *,
    query_present: bool | None = None,
) -> dict[str, Any]:
    rule: dict[str, Any] = {"group": group, "limit": limit, "window_ms": window_ms}
    if query_present is not None:
        rule["query_present"] = query_present
    return rule


def _one(
    key: str,
    method: str,
    path: str,
    limit: int,
    window_ms: int,
    *,
    group: str | None = None,
) -> tuple[str, str, tuple[dict[str, Any], ...]]:
    return (
        method,
        path,
        (_rule(group or f"provider_{key}", limit, window_ms),),
    )


RATE_PROFILES: dict[str, tuple[str, str, tuple[dict[str, Any], ...]]] = {
    # Feed status endpoints share one provider bucket.
    "feed_status_list": _one(
        "feed_status_list", "GET", "/v3/feeds", 5000, MINUTE, group="feeds_status"
    ),
    "feed_item_status": _one(
        "feed_item_status", "GET", "/v3/feeds/{feedId}", 5000, MINUTE, group="feeds_status"
    ),
    "wfs_inventory": _one("wfs_inventory", "GET", "/v3/wfs/inventory", 100, MINUTE),
    "inbound_shipments": _one(
        "inbound_shipments", "GET", "/v3/fulfillment/inbound-shipments", 32, MINUTE
    ),
    "inbound_shipment_items": _one(
        "inbound_shipment_items",
        "GET",
        "/v3/fulfillment/inbound-shipment-items",
        300,
        MINUTE,
    ),
    "inventory_log": _one("inventory_log", "GET", "/v3/fulfillment/inventory-log", 500, MINUTE),
    "insights_listing_quality_items": _one(
        "insights_listing_quality_items",
        "POST",
        "/v3/insights/items/listingQuality/items",
        1,
        MINUTE,
    ),
    "insights_seller_incentives": _one(
        "insights_seller_incentives", "GET", "/v3/insights/sellerIncentives", 1, MINUTE
    ),
    "insights_unpublished_items": _one(
        "insights_unpublished_items",
        "GET",
        "/v3/insights/items/unpublished/items",
        100,
        MINUTE,
    ),
    "insights_unpublished_counts": _one(
        "insights_unpublished_counts",
        "GET",
        "/v3/insights/items/unpublished/counts",
        100,
        MINUTE,
    ),
    "insights_listing_quality_score": _one(
        "insights_listing_quality_score",
        "GET",
        "/v3/insights/items/listingQuality/score",
        10,
        HOUR,
    ),
    "items_list": (
        "GET",
        "/v3/items",
        (
            _rule("items_list", 300, MINUTE, query_present=False),
            _rule("items_list", 60, MINUTE, query_present=True),
        ),
    ),
    "item_get": (
        "GET",
        "/v3/items/{itemId}",
        (
            _rule("item_get", 900, MINUTE, query_present=False),
            _rule("item_get", 60, MINUTE, query_present=True),
        ),
    ),
    "items_search": (
        "GET",
        "/v3/items/walmart/search",
        (
            _rule("provider_items_search", 200, MINUTE),
            {
                **_rule("provider_items_search_spec", 1000, 24 * HOUR),
                "match": {"responseFormat": "SPEC"},
            },
        ),
    ),
    "price_incentives_list": _one(
        "price_incentives_list", "GET", "/v3/price/incentives", 3, MINUTE
    ),
    "shipping_settings_get": _one(
        "shipping_settings_get",
        "GET",
        "/v3/settings/shippingprofile",
        100,
        MINUTE,
        group="provider_shipping_profile_get",
    ),
    "inventories_sku_get": _one(
        "inventories_sku_get",
        "GET",
        "/v3/inventories/{sku}",
        200,
        MINUTE,
        group="provider_inventory_by_sku_nodes",
    ),
    "utilities_taxonomy": _one("utilities_taxonomy", "GET", "/v3/utilities/taxonomy", 20, MINUTE),
    "webhooks_event_types": _one(
        "webhooks_event_types", "GET", "/v3/webhooks/eventTypes", 5, MINUTE
    ),
    "webhooks_subscriptions_list": _one(
        "webhooks_subscriptions_list", "GET", "/v3/webhooks/subscriptions", 50, MINUTE
    ),
    "webhook_subscription_status_update": _one(
        "webhook_subscription_status_update",
        "PATCH",
        "/v3/webhooks/subscriptions/{subscriptionId}",
        5,
        MINUTE,
    ),
    # Local defaults where the US quota table does not enumerate the exact route.
    # Different routes have separate buckets unless the US table groups them.
    "return_get": _one(
        "return_get",
        "GET",
        "/v3/returns/{returnOrderId}",
        50,
        MINUTE,
    ),
    "recon_report_dates": _one(
        "recon_report_dates",
        "GET",
        "/v3/report/reconreport/availableReconFiles",
        100,
        MINUTE,
    ),
    "recon_report_json": _one(
        "recon_report_json",
        "GET",
        "/v3/report/reconreport/reconFileJson",
        100,
        MINUTE,
    ),
    # Preserve finance and SEM buckets in both the local and signed rules.
    # Other versions of the same report share the existing creation limit.
    "report_request_create": (
        "POST",
        "/v3/reports/reportRequests",
        tuple(
            {
                **_rule(
                    "provider_report_" + name.lower()
                    if name in {"SEM_PERFORMANCE", "WFS_STORAGE_FEE", "SETTLEMENT"}
                    else "report_extensions_create",
                    1,
                    MINUTE,
                ),
                "match": {"reportType": name},
            }
            for name in REPORT_TYPES
        ),
    ),
    "insights_listing_quality_count": _one(
        "insights_listing_quality_count",
        "GET",
        "/v3/insights/items/listingQuality/count",
        1,
        MINUTE,
    ),
    "wfs_shipment_quantities": _one(
        "wfs_shipment_quantities", "PUT", "/v3/fulfillment/shipment-quantities", 1, MINUTE
    ),
    "orders_list": _one("orders_list", "GET", "/v3/orders", 5000, MINUTE),
    "order_get": _one("order_get", "GET", "/v3/orders/{purchaseOrderId}", 5000, MINUTE),
    "orders_released": _one("orders_released", "GET", "/v3/orders/released", 60, MINUTE),
    "inventory_get": _one("inventory_get", "GET", "/v3/inventory", 200, MINUTE),
    "inventories_list": _one("inventories_list", "GET", "/v3/inventories", 200, MINUTE),
    "inventory_by_sku_nodes": _one(
        "inventory_by_sku_nodes", "GET", "/v3/inventories/{sku}", 200, MINUTE
    ),
    "partner_profile_get": _one(
        "partner_profile_get", "GET", "/v3/settings/partnerprofile", 50, MINUTE
    ),
    "shipping_carriers_list": _one(
        "shipping_carriers_list", "GET", "/v3/shipping/labels/carriers", 100, MINUTE
    ),
    "report_requests_list": _one(
        "report_requests_list", "GET", "/v3/reports/reportRequests", 200, MINUTE
    ),
    "report_request_status_get": _one(
        "report_request_status_get",
        "GET",
        "/v3/reports/reportRequests/{requestId}",
        20,
        HOUR,
    ),
    "report_download": _one("report_download", "GET", "/v3/reports/downloadReport", 20, HOUR),
    "payment_statement": _one(
        "payment_statement", "GET", "/v3/report/payment/statement", 15, MINUTE
    ),
    "payment_performance": _one(
        "payment_performance", "GET", "/v3/report/payment/performance", 15, MINUTE
    ),
    "returns_list": _one("returns_list", "GET", "/v3/returns", 50, MINUTE),
    "lagtime_get": _one("lagtime_get", "GET", "/v3/lagtime", 20, HOUR),
    "items_spec": _one("items_spec", "POST", "/v3/items/spec", 3, MINUTE),
    "shipping_templates_list": _one(
        "shipping_templates_list", "GET", "/v3/settings/shipping/templates", 300, MINUTE
    ),
    "shipping_template_get": _one(
        "shipping_template_get",
        "GET",
        "/v3/settings/shipping/templates/{templateId}",
        750,
        MINUTE,
    ),
    "shipping_shipnodes_list": _one(
        "shipping_shipnodes_list", "GET", "/v3/settings/shipping/shipnodes", 50, MINUTE
    ),
    "shipping_profile_get": _one(
        "shipping_profile_get", "GET", "/v3/settings/shippingprofile", 100, MINUTE
    ),
    "sww_package_types_list": _one(
        "sww_package_types_list",
        "GET",
        "/v3/shipping/labels/carriers/{carrierShortName}/package-types",
        100,
        MINUTE,
    ),
    "sww_ship_on_date_get": _one(
        "sww_ship_on_date_get",
        "GET",
        "/v3/shipping/ship-nodes/{shipNodeId}/ship-on-date",
        100,
        MINUTE,
    ),
    "shipping_account_get": _one(
        "shipping_account_get", "GET", "/v3/settings/shipping/account", 50, MINUTE
    ),
    "shipping_carrier_methods_list": _one(
        "shipping_carrier_methods_list", "GET", "/v3/settings/shipping/carriers", 10, MINUTE
    ),
    "review_accelerator_items": _one(
        "review_accelerator_items",
        "POST",
        "/v3/growth/reviews-accelerator/items",
        20,
        MINUTE,
    ),
    "review_accelerator_categories": _one(
        "review_accelerator_categories",
        "POST",
        "/v3/growth/reviews-accelerator/categories",
        100,
        HOUR,
    ),
    "assortment_recommendations": _one(
        "assortment_recommendations",
        "POST",
        "/v3/growth/assortment/recommendations",
        500,
        MINUTE,
    ),
    "assortment_categorization_counts": _one(
        "assortment_categorization_counts",
        "POST",
        "/v3/growth/assortment/recommendations/categorization/counts",
        200,
        HOUR,
    ),
    "sem_items_recommendations": _one(
        "sem_items_recommendations", "GET", "/v3/advertising/sem/items/recommendations", 10, MINUTE
    ),
    "sem_campaign_get": _one(
        "sem_campaign_get",
        "GET",
        "/v3/advertising/sem/campaigns/{campaignId}",
        10,
        MINUTE,
    ),
    "sem_item_issue_types": _one(
        "sem_item_issue_types",
        "GET",
        "/v3/advertising/sem/item-issues/issue-types",
        10,
        MINUTE,
    ),
    "sem_billing_history": _one(
        "sem_billing_history",
        "POST",
        "/v3/advertising/sem/billing-history",
        10,
        MINUTE,
    ),
    "sem_campaigns_performance_summary": _one(
        "sem_campaigns_performance_summary",
        "POST",
        "/v3/advertising/sem/campaigns/performance-summary",
        10,
        MINUTE,
    ),
    "sem_item_level_summary": _one(
        "sem_item_level_summary",
        "POST",
        "/v3/advertising/sem/campaigns/{campaignId}/item-level-summary",
        10,
        MINUTE,
    ),
    "sem_item_issues_search": _one(
        "sem_item_issues_search",
        "POST",
        "/v3/advertising/sem/item-issues/search",
        10,
        MINUTE,
    ),
    "sem_items_eligibility": _one(
        "sem_items_eligibility",
        "POST",
        "/v3/advertising/sem/items/eligibility",
        10,
        MINUTE,
    ),
    "sem_campaign_create": _one(
        "sem_campaign_create", "POST", "/v3/advertising/sem/campaigns", 5, MINUTE
    ),
    "sem_campaign_update": _one(
        "sem_campaign_update",
        "PUT",
        "/v3/advertising/sem/campaigns/{campaignId}",
        5,
        MINUTE,
    ),
    "sem_campaign_stop": _one(
        "sem_campaign_stop",
        "PUT",
        "/v3/advertising/sem/campaigns/{campaignId}/stop",
        5,
        MINUTE,
    ),
    "sem_campaign_delete": _one(
        "sem_campaign_delete",
        "DELETE",
        "/v3/advertising/sem/campaigns/{campaignId}",
        5,
        MINUTE,
    ),
    "inventory_update_single": _one("inventory_update_single", "PUT", "/v3/inventory", 200, MINUTE),
    "price_update_single": _one("price_update_single", "PUT", "/v3/price", 100, HOUR),
    "item_retire": _one("item_retire", "DELETE", "/v3/items/{sku}", 900, MINUTE),
    "wfs_inbound_shipment_create": _one(
        "wfs_inbound_shipment_create",
        "POST",
        "/v3/fulfillment/inbound-shipments",
        500,
        MINUTE,
    ),
    "wfs_shipment_label": _one(
        "wfs_shipment_label", "POST", "/v3/fulfillment/shipment-label", 20, MINUTE
    ),
    "wfs_inbound_preview": _one(
        "wfs_inbound_preview", "POST", "/v3/fulfillment/inbound-preview", 60, HOUR
    ),
    "wfs_inbound_shipment_cancel": _one(
        "wfs_inbound_shipment_cancel",
        "DELETE",
        "/v3/fulfillment/inbound-shipments/{inboundOrderId}",
        10,
        MINUTE,
    ),
    "wfs_shipment_tracking": _one(
        "wfs_shipment_tracking", "POST", "/v3/fulfillment/shipment-tracking", 2, MINUTE
    ),
}


def selected_rules_for_request(request: Any) -> list[dict[str, Any]] | None:
    """Return selected rules only for exact packaged contracts or wire profiles."""
    if request.wire is not None:
        return public_wire.selected_rules(request.wire, request.query)
    profile = RATE_PROFILES.get(request.key)
    if profile is None:
        return None
    method, path, rules = profile
    contract = request.contract
    if (
        request.method != method
        or not isinstance(contract, Mapping)
        or contract.get("key") != request.key
        or contract.get("method") != method
        or contract.get("path") != path
    ):
        raise public_wire.WireRejected("WALMART_RATE_RULE_INVALID")
    if "rate_rules" in contract and contract["rate_rules"] != list(rules):
        raise public_wire.WireRejected("WALMART_RATE_RULE_INVALID")
    return public_wire.selected_rate_rules(list(rules), request.query)
