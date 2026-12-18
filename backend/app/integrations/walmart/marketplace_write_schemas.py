"""Signed US order, return and multi-node stock request shapes.

The generic validator runs these same rules before dispatch and after signature
verification. Provider state (including amounts already refunded) stays remote.
"""

from typing import Any

Schema = dict[str, Any]


def _object(fields: dict[str, Schema], *required: str) -> Schema:
    return {
        "type": "object",
        "properties": fields,
        "required": list(required),
        "additionalProperties": False,
    }


def _list(item: Schema) -> Schema:
    return {"type": "array", "minItems": 1, "maxItems": 1000, "items": item}


def _wrap(key: str, item: Schema) -> Schema:
    return _object({key: _list(item)}, key)


def _enum(*values: str) -> Schema:
    return {"type": "string", "enum": list(values)}


_TEXT = {"type": "string", "pattern": r"\S"}
_NUMBER = {"type": "integer", "minimum": 1}
_POSITIVE = {"anyOf": [_NUMBER, {"type": "string", "pattern": r"^[1-9][0-9]*$"}]}
_QUANTITY = _object(
    {"unitOfMeasurement": _enum("EA", "Each", "EACH"), "amount": _POSITIVE},
    "unitOfMeasurement",
    "amount",
)
_TRACKING = _object(
    {
        "shipDateTime": {
            "anyOf": [
                {"type": "integer", "minimum": 1_000_000_000_000, "maximum": 9_999_999_999_999},
                {"type": "string", "pattern": r"^[1-9][0-9]{12}$"},
            ]
        },
        "carrierName": {
            **_object({"carrier": _TEXT, "otherCarrier": _TEXT}),
            "oneOf": [{"required": ["carrier"]}, {"required": ["otherCarrier"]}],
        },
        "methodCode": _TEXT,
        "trackingNumber": _TEXT,
        "trackingURL": {"type": "string"},
    },
    "shipDateTime",
    "carrierName",
    "methodCode",
    "trackingNumber",
)
_SHIPPED = _object(
    {"status": _enum("Shipped"), "statusQuantity": _QUANTITY, "trackingInfo": _TRACKING},
    "status",
    "statusQuantity",
    "trackingInfo",
)
_CANCELLED = _object(
    {
        "status": _enum("Cancelled"),
        "statusQuantity": _QUANTITY,
        "cancellationReason": _enum(
            "CUSTOMER_REQUESTED_SELLER_TO_CANCEL",
            "SELLER_CANCEL_OUT_OF_STOCK",
            "SELLER_CANCEL_PRICING_ERROR",
            "SELLER_CANCEL_ADDRESS_NOT_SERVICEABLE",
            "SELLER_CANCEL_FRAUD_STOP_SHIPMENT",
        ),
    },
    "status",
    "statusQuantity",
    "cancellationReason",
)


def _order(line: Schema) -> Schema:
    return _object({"purchaseOrderId": _TEXT, "orderLines": _wrap("orderLine", line)}, "orderLines")


def _status_line(status: Schema, *, shipping: bool = False) -> Schema:
    return _object(
        {
            "lineNumber": _POSITIVE,
            "orderLineStatuses": _wrap("orderLineStatus", status),
            **({"intentToCancelOverride": {"type": "boolean"}} if shipping else {}),
        },
        "lineNumber",
        "orderLineStatuses",
    )


ORDER_SHIPMENT = _order(_status_line(_SHIPPED, shipping=True))
ORDER_CANCELLATION = _order(_status_line(_CANCELLED))


def _money(maximum: float) -> Schema:
    return _object(
        {"currency": _enum("USD"), "amount": {"type": "number", "maximum": maximum}},
        "currency",
        "amount",
    )


_CHARGE = _object(
    {
        "chargeType": _TEXT,
        "chargeName": _TEXT,
        "chargeAmount": _money(-0.01),
        "tax": _object({"taxName": _TEXT, "taxAmount": _money(0)}, "taxName", "taxAmount"),
    },
    "chargeType",
    "chargeName",
    "chargeAmount",
)
_REFUND_CHARGE = _object({"refundReason": _TEXT, "charge": _CHARGE}, "refundReason", "charge")
_REFUND = _object(
    {
        "refundComments": {"type": "string"},
        "refundCharges": _wrap("refundCharge", _REFUND_CHARGE),
    },
    "refundCharges",
)
ORDER_REFUND = _order(
    _object(
        {
            "lineNumber": _POSITIVE,
            "isFullRefund": {"type": "boolean"},
            "refunds": _wrap("refund", _REFUND),
        },
        "lineNumber",
        "refunds",
    )
)

RETURN_REFUND_FIELDS = {
    "customerOrderId": _TEXT,
    "returnOrderId": _TEXT,
    "refundLines": _list(
        _object(
            {
                "returnOrderLineNumber": _NUMBER,
                "quantity": _object(
                    {"unitOfMeasure": _enum("EA", "EACH", "Each"), "measurementValue": _NUMBER},
                    "unitOfMeasure",
                    "measurementValue",
                ),
            },
            "returnOrderLineNumber",
            "quantity",
        )
    ),
}
INVENTORIES = _wrap(
    "nodes",
    _object(
        {
            "shipNode": _TEXT,
            "inputQty": _object(
                {"unit": _enum("EACH"), "amount": {"type": "integer", "minimum": 0}},
                "unit",
                "amount",
            ),
            "inventoryAvailableDate": {
                "type": "string",
                "format": "date",
                "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
            },
        },
        "shipNode",
        "inputQty",
    ),
)
