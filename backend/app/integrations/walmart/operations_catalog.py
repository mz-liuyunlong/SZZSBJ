"""Additional US Marketplace read operations from the official reference.

Read operations and separately registered protected-only write contracts.
New writes require independent owner approval and are never enabled by default.
"""

from __future__ import annotations

from dataclasses import replace

from app.integrations.walmart.contracts import ContractError, ContractRegistry, Field, Operation

_OPERATIONS = (
    Operation(
        key="inventory_get",
        method="GET",
        path="/v3/inventory",
        fields=(
            Field("sku", "query", required=True),
            Field("shipNode", "query"),
        ),
        source="https://developer.walmart.com/us-marketplace/reference/getinventory",
    ),
    Operation(
        key="inventories_list",
        method="GET",
        path="/v3/inventories",
        fields=(
            Field("nextCursor", "query"),
            Field(
                "limit",
                "query",
                kind="integer",
                maximum=50,
                schema={"type": "integer", "minimum": 1, "maximum": 50},
            ),
        ),
        source="https://developer.walmart.com/us-marketplace/reference/getmultinodeinventoryforallskuandallshipnodes",
    ),
    Operation(
        key="inventory_by_sku_nodes",
        method="GET",
        path="/v3/inventories/{sku}",
        fields=(Field("sku", "path", required=True), Field("shipNode", "query")),
        source="https://developer.walmart.com/us-marketplace/reference/getmultinodeinventoryforskuandallshipnodes",
    ),
    Operation(
        key="partner_profile_get",
        method="GET",
        path="/v3/settings/partnerprofile",
        fields=(),
        source="https://developer.walmart.com/us-marketplace/reference/getpartnerconfigurations",
    ),
    Operation(
        key="price_incentives_list",
        method="GET",
        path="/v3/price/incentives",
        fields=(
            Field(
                "limit",
                "query",
                kind="integer",
                schema={"type": "integer", "minimum": 1, "maximum": 200},
            ),
            Field("offset", "query", kind="integer", schema={"type": "integer", "minimum": 0}),
            Field(
                "sortBy",
                "query",
                enum=(
                    "ITEM_ID",
                    "PRODUCT_NAME",
                    "CURRENT_PRICE",
                    "EXPIRATION_DATE",
                    "ENROLLMENT_DATE",
                ),
            ),
            Field("sortOrder", "query", enum=("ASC", "DESC")),
            Field("incentiveType", "query", enum=("REDUCED_REFERRAL", "WALMART_FUNDED")),
            Field("incentiveStatus", "query", required=True, enum=("ELIGIBLE", "ENROLLED")),
        ),
        source="https://developer.walmart.com/us-marketplace/reference/get_v3-price-incentives",
    ),
    Operation(
        key="report_requests_list",
        method="GET",
        path="/v3/reports/reportRequests",
        fields=(
            Field("reportType", "query", required=True),
            Field("reportVersion", "query"),
            Field("requestStatus", "query", enum=("RECEIVED", "INPROGRESS", "READY", "ERROR")),
            Field("src", "query", enum=("SC", "API", "Scheduler")),
            Field("requestSubmissionStartDate", "query"),
            Field("requestSubmissionEndDate", "query"),
        ),
        source="https://developer.walmart.com/us-marketplace/reference/getrequestsstatus",
    ),
    Operation(
        key="shipping_settings_get",
        method="GET",
        path="/v3/settings/shippingprofile",
        fields=(),
        source="https://developer.walmart.com/us-marketplace/reference/getshippingconfigurations",
    ),
    Operation(
        key="shipping_carriers_list",
        method="GET",
        path="/v3/shipping/labels/carriers",
        fields=(),
        source="https://developer.walmart.com/us-marketplace/reference/getcarriers",
    ),
    Operation(
        key="report_request_status_get",
        method="GET",
        path="/v3/reports/reportRequests/{requestId}",
        fields=(Field("requestId", "path", required=True),),
        source="https://developer.walmart.com/us-marketplace/reference/getsinglerequeststatus",
    ),
)


def operations_read_registry(*, approved_keys: frozenset[str] = frozenset()) -> ContractRegistry:
    known = frozenset(operation.key for operation in _OPERATIONS)
    if approved_keys - known:
        raise ContractError("WALMART_APPROVED_OPERATION_UNKNOWN")
    return ContractRegistry(
        tuple(
            Operation(
                key=op.key,
                method=op.method,
                path=op.path,
                fields=op.fields,
                has_body=op.has_body,
                source=op.source,
                enabled=op.key in approved_keys,
                request_schema=op.request_schema,
                request_content_type=op.request_content_type,
                body_required=op.body_required,
                media_supported=op.media_supported,
                mutating=False,
            )
            for op in _OPERATIONS
        )
    )


# Deliberately narrow subsets of the official JSON contracts. No feed upload,
# notification destination/authentication changes, or promotion bulk replacement.
_SKU = {"type": "string", "minLength": 1, "maxLength": 100}
_QUANTITY = {
    "type": "object",
    "properties": {
        "unit": {"type": "string", "enum": ["EACH"]},
        "amount": {"type": "integer", "minimum": 0, "maximum": 1000000},
    },
    "required": ["unit", "amount"],
    "additionalProperties": False,
}
_PRICE = {
    "type": "object",
    "properties": {
        "currency": {"type": "string", "enum": ["USD"]},
        "amount": {"type": "number", "minimum": 0.01, "maximum": 1000000},
    },
    "required": ["currency", "amount"],
    "additionalProperties": False,
}
_PROTECTED_WRITES = (
    Operation(
        key="inventory_update_single",
        method="PUT",
        path="/v3/inventory",
        fields=(Field("sku", "query", required=True, schema=_SKU), Field("shipNode", "query")),
        has_body=True,
        body_required=True,
        mutating=True,
        request_schema={
            "type": "object",
            "properties": {"sku": _SKU, "quantity": _QUANTITY},
            "required": ["sku", "quantity"],
            "additionalProperties": False,
        },
        source="https://developer.walmart.com/us-marketplace/reference/updateinventoryforanitem",
    ),
    Operation(
        key="price_update_single",
        method="PUT",
        path="/v3/price",
        fields=(),
        has_body=True,
        body_required=True,
        mutating=True,
        request_schema={
            "type": "object",
            "properties": {
                "sku": _SKU,
                "pricing": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "currentPriceType": {
                                "type": "string",
                                "enum": ["REDUCED", "CLEARANCE"],
                            },
                            "currentPrice": _PRICE,
                        },
                        "required": ["currentPriceType", "currentPrice"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["sku", "pricing"],
            "additionalProperties": False,
        },
        source="https://developer.walmart.com/global-marketplace/docs/update-pricing-for-a-single-item-us-only",
    ),
    Operation(
        key="item_retire",
        method="DELETE",
        path="/v3/items/{sku}",
        fields=(Field("sku", "path", required=True, schema=_SKU),),
        mutating=True,
        source="https://developer.walmart.com/us-marketplace/reference/retireanitem",
    ),
    Operation(
        key="webhook_subscription_status_update",
        method="PATCH",
        path="/v3/webhooks/subscriptions/{subscriptionId}",
        fields=(Field("subscriptionId", "path", required=True),),
        has_body=True,
        body_required=True,
        mutating=True,
        request_schema={
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["ACTIVE", "INACTIVE"]},
            },
            "required": ["status"],
            "additionalProperties": False,
        },
        source="https://developer.walmart.com/us-marketplace/reference/updatesubscription",
    ),
)
PROTECTED_WRITE_KEYS = frozenset(op.key for op in _PROTECTED_WRITES)


def protected_write_registry(*, approved_keys: frozenset[str] = frozenset()) -> ContractRegistry:
    if approved_keys - PROTECTED_WRITE_KEYS:
        raise ContractError("WALMART_APPROVED_OPERATION_UNKNOWN")
    return ContractRegistry(
        tuple(replace(op, enabled=op.key in approved_keys) for op in _PROTECTED_WRITES)
    )
