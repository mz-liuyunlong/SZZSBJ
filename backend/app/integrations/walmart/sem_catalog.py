"""Walmart Sponsored Search (SEM, ``/v3/advertising/sem``) contracts.

Reads: 3 GETs plus 5 POST queries (report-style lookups with filters in the body; they
change nothing, so they are in ``READ_SEMANTIC_NON_GET_KEYS``). The POST query bodies are
objects restricted to the documented filter / paging keys.

Writes (owner authorization 2026-11-24, real write test passed 2026-10-11): create / update /
stop / delete a campaign. They stay behind the same gate as the WFS writes: read-write live
mode, ``MAX_RISK=write``, the key listed in the approved write keys, an ``approval_ref`` and a
shared replay store. Campaign create / update bodies are documented objects; we restrict the
top-level keys to the documented campaign fields.
"""

from __future__ import annotations

from app.integrations.walmart._catalog_base import enabled_registry
from app.integrations.walmart.contracts import ContractRegistry, Field, Operation

_DOC = "https://developer.walmart.com/us-marketplace/docs/"

_TEXT = {"type": "string", "minLength": 1, "maxLength": 255}
_VALUES = {"type": "array", "minItems": 1, "maxItems": 1000, "items": _TEXT}


def _object(properties: dict[str, object], *required: str) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


_PAGE = _object(
    {"offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1}},
    "offset",
    "limit",
)
_SORT = _object(
    {"field": _TEXT, "order": {"type": "string", "enum": ["ASC", "DESC"]}}, "field", "order"
)


def _filters(*fields: str) -> dict[str, object]:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": 50,
        "items": _object(
            {"field": {**_TEXT, **({"enum": list(fields)} if fields else {})}, "values": _VALUES},
            "field",
            "values",
        ),
    }


_SUMMARY = _object({"page": _PAGE, "sort": _SORT, "filters": _filters()})

READ_OPERATIONS = (
    Operation(
        key="sem_campaign_get",
        method="GET",
        path="/v3/advertising/sem/campaigns/{campaignId}",
        fields=(Field("campaignId", "path", required=True),),
        source=_DOC + "get-campaign-details",
    ),
    Operation(
        key="sem_items_recommendations",
        method="GET",
        path="/v3/advertising/sem/items/recommendations",
        fields=(Field("limit", "query", kind="integer", maximum=200),),
        source=_DOC + "get-top-recommended-items-from-your-catalog",
    ),
    Operation(
        key="sem_item_issue_types",
        method="GET",
        path="/v3/advertising/sem/item-issues/issue-types",
        fields=(),
        source=_DOC + "get-issue-types",
    ),
    Operation(
        key="sem_billing_history",
        method="POST",
        path="/v3/advertising/sem/billing-history",
        fields=(),
        has_body=True,
        body_required=True,
        request_schema=_object(
            {
                "page": {
                    **_PAGE,
                    "properties": {
                        "offset": {"type": "integer", "minimum": 0, "maximum": 100000},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                    },
                }
            }
        ),
        mutating=False,
        source=_DOC + "get-billing-history",
    ),
    Operation(
        key="sem_campaigns_performance_summary",
        method="POST",
        path="/v3/advertising/sem/campaigns/performance-summary",
        fields=(),
        has_body=True,
        body_required=True,
        request_schema=_SUMMARY,
        mutating=False,
        source=_DOC + "get-performance-report-for-all-the-campaigns",
    ),
    Operation(
        key="sem_item_level_summary",
        method="POST",
        path="/v3/advertising/sem/campaigns/{campaignId}/item-level-summary",
        fields=(Field("campaignId", "path", required=True),),
        has_body=True,
        body_required=True,
        request_schema=_SUMMARY,
        mutating=False,
        source="https://developer.walmart.com/us-marketplace/reference/getitemlevelsummary",
    ),
    Operation(
        key="sem_item_issues_search",
        method="POST",
        path="/v3/advertising/sem/item-issues/search",
        fields=(),
        has_body=True,
        body_required=False,
        request_schema=_object({"page": _PAGE, "filters": _filters()}),
        mutating=False,
        source="https://developer.walmart.com/us-marketplace/reference/searchitemissues",
    ),
    Operation(
        key="sem_items_eligibility",
        method="POST",
        path="/v3/advertising/sem/items/eligibility",
        fields=(),
        has_body=True,
        body_required=True,
        request_schema=_object({"filters": _filters("sku")}, "filters"),
        mutating=False,
        source=_DOC + "check-eligibility-of-items",
    ),
)

SEM_READ_KEYS: frozenset[str] = frozenset(operation.key for operation in READ_OPERATIONS)
SEM_READ_SEMANTIC_POST_KEYS: frozenset[str] = frozenset(
    operation.key for operation in READ_OPERATIONS if operation.method == "POST"
)


def _campaign(*, create: bool) -> dict[str, object]:
    metadata = _object(
        {
            "name": _TEXT,
            "startDate": {"type": "string", "format": "date"},
            "endDate": {"type": "string", "format": "date"},
            "dailyBudget": {"type": "number", "minimum": 5, "maximum": 2500},
            "totalBudget": {"type": "number", "minimum": 5},
            "biddingStrategyType": {"type": "string", "enum": ["MAXIMIZE_TRAFFIC", "TARGET_ROAS"]},
            "targetRoas": {"type": "number", "minimum": 0},
        },
        *(("name", "startDate", "dailyBudget") if create else ()),
    )
    operations = {
        "type": "array",
        "minItems": int(create),
        "maxItems": 1000,
        "items": _object(
            {
                "operationType": {
                    "type": "string",
                    "enum": ["ADD"] if create else ["ADD", "REMOVE"],
                },
                "skus": _VALUES,
            },
            "operationType",
            "skus",
        ),
    }
    return {
        **_object(
            {"metadata": {**metadata, "minProperties": 1}, "itemsOperations": operations},
            *(("metadata", "itemsOperations") if create else ()),
        ),
        "minProperties": 1,
    }


WRITE_OPERATIONS = (
    Operation(
        key="sem_campaign_create",
        method="POST",
        path="/v3/advertising/sem/campaigns",
        fields=(),
        has_body=True,
        body_required=True,
        request_schema=_campaign(create=True),
        mutating=True,
        source=_DOC + "create-a-new-campaign",
    ),
    Operation(
        key="sem_campaign_update",
        method="PUT",
        path="/v3/advertising/sem/campaigns/{campaignId}",
        fields=(Field("campaignId", "path", required=True),),
        has_body=True,
        body_required=True,
        request_schema=_campaign(create=False),
        mutating=True,
        source=_DOC + "update-an-existing-campaign",
    ),
    Operation(
        key="sem_campaign_stop",
        method="PUT",
        path="/v3/advertising/sem/campaigns/{campaignId}/stop",
        fields=(Field("campaignId", "path", required=True),),
        mutating=True,
        source=_DOC + "stop-a-campaign",
    ),
    Operation(
        key="sem_campaign_delete",
        method="DELETE",
        path="/v3/advertising/sem/campaigns/{campaignId}",
        fields=(Field("campaignId", "path", required=True),),
        mutating=True,
        source=_DOC + "delete-a-campaign",
    ),
)
SEM_WRITE_KEYS: frozenset[str] = frozenset(operation.key for operation in WRITE_OPERATIONS)
SEM_WRITE_PERMISSION = "action:walmart:sem:campaigns:write"


def sem_read_registry(*, approved_keys: frozenset[str] = frozenset()) -> ContractRegistry:
    return enabled_registry(READ_OPERATIONS, approved_keys)


def sem_write_registry(*, approved_keys: frozenset[str] = frozenset()) -> ContractRegistry:
    return enabled_registry(WRITE_OPERATIONS, approved_keys)
