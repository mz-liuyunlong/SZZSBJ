"""Main-server retry rules. Never used to grant permission or change signed risk."""

from app.integrations.walmart.contract_signing import READ_SEMANTIC_NON_GET_KEYS
from app.integrations.walmart.contracts import Operation

# Only these reviewed POSTs return data without starting a job or mutating state.
# A new operation, renamed key or path change defaults to full write protection.
_QUERY_PATHS = {
    "catalog_search": "/v3/items/catalog/search",
    "dispute_status": "/v3/items/dispute/duplicates/status",
    "pricing_insights": "/v3/price/getPricingInsights",
    "wfs_quantity_recommendations": "/v3/wfs/recommendation/shipment-quantity",
    "items_onhold_search": "/v3/items/onhold/search",
    "mcs_order_promise": "/v3/fulfillment/orders-fulfillments/fetchOrderPromiseOptions",
    "item_associations": "/v3/items/associations",
    "shipping_estimate": "/v3/shipping/labels/shipping-estimates",
    "sem_campaign_recommendations": "/v3/advertising/sem/campaigns/recommendations/search",
}

REPORT_CREATES = frozenset(
    {
        "report_request_create",
        "report_item_versions",
        "report_item_performance_versions",
        "report_additional_v1",
    }
)

WIRE_KEY_PREFIX = "gw:v2:"


def is_query_post(operation: Operation) -> bool:
    if operation.method != "POST" or operation.key in REPORT_CREATES:
        return False
    if operation.wire is None:
        return not operation.is_write and operation.key in READ_SEMANTIC_NON_GET_KEYS
    return (
        operation.is_write
        and operation.wire.get("return_write_response") is True
        and _QUERY_PATHS.get(operation.key) == operation.path
    )
