"""US read-only Growth POST contracts, with separate filters for each operation."""

from __future__ import annotations

from app.integrations.walmart._catalog_base import enabled_registry
from app.integrations.walmart.contracts import ContractRegistry, Field, Operation

REVIEW_ACCELERATOR_ITEMS_KEY = "review_accelerator_items"
REVIEW_ACCELERATOR_ITEMS_PATH = "/v3/growth/reviews-accelerator/items"
REVIEW_ACCELERATOR_ITEM_STATUSES = ("ENROLLED", "COMPLETE", "ELIGIBLE", "ENROLLED_FAV")
REVIEW_ACCELERATOR_DATE_RANGES = ("7DAYS", "30DAYS")
# Existing finance sync uses the status/date filter. Search and sort are optional.
REVIEW_ACCELERATOR_FILTER_BODY_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "search": {
            "type": "array",
            "items": {"type": "object", "minProperties": 1},
            "maxItems": 1000,
        },
        "sort": {"type": "array", "items": {"type": "object", "minProperties": 1}, "maxItems": 100},
        "filter": {
            "type": "object",
            "properties": {
                "itemStatus": {
                    "type": "string",
                    "enum": list(REVIEW_ACCELERATOR_ITEM_STATUSES),
                },
                "dateRange": {"type": "string", "enum": list(REVIEW_ACCELERATOR_DATE_RANGES)},
            },
            "required": ["itemStatus", "dateRange"],
            "additionalProperties": False,
        },
    },
    "required": ["filter"],
    "additionalProperties": False,
}


def _recommendations(key: str, choices: list[str]) -> dict[str, object]:
    return {
        "type": "object",
        "required": [key],
        "additionalProperties": False,
        "properties": {
            key: {"type": "string", "enum": choices},
            "meta": {"type": "object"},
            "filterCriteria": {"type": "object"},
        },
    }


_OPERATIONS = (
    Operation(
        key=REVIEW_ACCELERATOR_ITEMS_KEY,
        method="POST",
        path=REVIEW_ACCELERATOR_ITEMS_PATH,
        fields=(
            Field("scrollId", "query", required=True, schema={"type": "string", "minLength": 1}),
        ),
        has_body=True,
        body_required=True,
        request_schema=REVIEW_ACCELERATOR_FILTER_BODY_SCHEMA,
        mutating=False,
        source=("https://developer.walmart.com/us-marketplace/reference/getirpitems"),
    ),
    # 2026-11-24 second batch (owner: open everything probed OK): three more read-semantic
    # POST queries in the Growth family. Bodies are filter / paging objects only.
    Operation(
        key="review_accelerator_categories",
        method="POST",
        path="/v3/growth/reviews-accelerator/categories",
        fields=(),
        has_body=True,
        body_required=True,
        request_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "itemStatus": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string", "enum": ["ENROLLED", "ELIGIBLE", "COMPLETE"]},
                }
            },
        },
        mutating=False,
        source="https://developer.walmart.com/us-marketplace/reference/getirpcategories",
    ),
    Operation(
        key="assortment_recommendations",
        method="POST",
        path="/v3/growth/assortment/recommendations",
        fields=(),
        has_body=True,
        body_required=True,
        request_schema=_recommendations("recommendationType", ["ITEM"]),
        mutating=False,
        source=(
            "https://developer.walmart.com/us-marketplace/reference/getassortmentrecommendations-1"
        ),
    ),
    Operation(
        key="assortment_categorization_counts",
        method="POST",
        path="/v3/growth/assortment/recommendations/categorization/counts",
        fields=(),
        has_body=True,
        body_required=True,
        request_schema=_recommendations("categorizationType", ["BRAND", "CATEGORY"]),
        mutating=False,
        source=(
            "https://developer.walmart.com/us-marketplace/reference/"
            "getcategorizationdetailsofassortmentrecommendations-1"
        ),
    ),
)


def growth_read_registry(*, approved_keys: frozenset[str] = frozenset()) -> ContractRegistry:
    return enabled_registry(_OPERATIONS, approved_keys)
