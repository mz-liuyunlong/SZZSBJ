"""US feed defaults and explicitly reviewed upload envelopes (main project only).

Source: https://developer.walmart.com/us-marketplace/docs/rate-limiting
The quota inventory includes specialist programs. Only reviewed_feed_operations()
creates callable contracts. The caller still needs independent per-store and
exact-event approvals. Never infer a grant from a feed type or its file size.
"""

from typing import Any

from app.integrations.walmart.contracts import Field, Operation
from app.integrations.walmart.marketplace_transfers import transfer_limits
from app.integrations.walmart.public_wire import INLINE_BODY_MAX

REFERENCE = "https://developer.walmart.com/us-marketplace/reference/"
HOUR = 3_600_000
DAY = 24 * HOUR
MB = 1_000_000
# Requests, window in ms, provider file limit in decimal bytes (None = N/A).
FEED_LIMITS: dict[str, tuple[int, int, int | None]] = {
    "MP_ITEM": (10, HOUR, 25 * MB),
    "MP_ITEM_MATCH": (20, HOUR, 25 * MB),
    "MP_MAINTENANCE": (10, HOUR, 25 * MB),
    "DELETE_ITEM": (10, HOUR, 400_000),
    "ITEM": (10, HOUR, 25 * MB),
    "SPLIT_AND_MERGE": (10, HOUR, 25 * MB),
    "MP_VIRTUAL_PACK_BUNDLE": (10, HOUR, 25 * MB),
    "OMNI_RICH_MEDIA": (10, HOUR, 25 * MB),
    "OMNI_MAINTENANCE": (20, HOUR, 25 * MB),
    "OMNI_DSV_ITEM": (20, HOUR, 25 * MB),
    "MP_ITEM_PRICE_UPDATE": (20, HOUR, 25 * MB),
    "PRICE_AND_PROMOTION": (10, HOUR, None),
    "PRICE": (10, HOUR, 10 * MB),
    "PROMO": (6, DAY, 10 * MB),
    "WALMART_FUNDED_INCENTIVES_ENROLLMENT": (6, DAY, None),
    "INCENTIVE_ENROLLMENT": (6, DAY, None),
    "CPT_SELLER_ELIGIBILITY": (7, DAY, 10 * MB),
    "PROGRAM_ACTIONS": (20, HOUR, 25 * MB),
    "MP_INVENTORY": (50, HOUR, MB),
    "INVENTORY": (10, HOUR, 10 * MB),
    "DSV_INVENTORY": (50, HOUR, 10 * MB),
    "MP_WFS_ITEM": (10, HOUR, 25 * MB),
    "MP_WFS_MAINTENANCE": (10, HOUR, 25 * MB),
    "OMNI_WFS": (10, HOUR, 25 * MB),
    "SKU_TEMPLATE_MAP": (10, HOUR, 10 * MB),
    "SHIPPING_OVERRIDES": (10, HOUR, 25 * MB),
    "LAGTIME": (6, DAY, 10 * MB),
    "RETURNS_OVERRIDES": (20, DAY, 400_000),
}


def feed_rules(name: str) -> list[dict[str, Any]]:
    limit, window, _ = FEED_LIMITS[name]
    rules = []
    if name in {"PRICE", "PRICE_AND_PROMOTION", "PROMO"}:
        rules.append({"group": "feeds.price_shared", "limit": 10, "window_ms": HOUR})
        if name != "PROMO":
            return rules
    rules.append({"group": "feeds." + name.lower(), "limit": limit, "window_ms": window})
    return rules


def _object(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _upload_schema(media: tuple[str, ...]) -> dict[str, Any]:
    # Combine the binary decoder with a MIME constraint. format=binary alone
    # validates base64 and filenames but cannot distinguish XML from JSON.
    return _object(
        {
            "file": {
                "allOf": [{"format": "binary"}],
                "type": "object",
                "properties": {
                    "content_type": {"type": "string", "enum": list(media)},
                    "data_base64": {"type": "string", "minLength": 4, "maxLength": 40 * MB},
                },
            }
        },
        "file",
    )


def _price_schema() -> dict[str, Any]:
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    price = {"type": "number", "minimum": 0}
    header = _object(
        {
            "businessUnit": {"type": "string", "enum": ["WALMART_US"]},
            "version": text,
            "locale": {"type": "string", "enum": ["en"]},
        },
        "businessUnit",
        "version",
        "locale",
    )
    timestamp = {"type": "string", "format": "date-time"}
    promotion = _object(
        {
            "promotionSettingAction": text,
            "promotionPlacement": text,
            "promotionType": text,
            "promotionPrice": price,
            "promotionPriceStartDateTime": timestamp,
            "promotionPriceEndDateTime": timestamp,
        },
        "promotionSettingAction",
    )
    detail = _object(
        {
            "sku": text,
            "price": price,
            "msrp": price,
            "promoid": text,
            "promotionInformation": promotion,
        },
        "sku",
        "price",
    )
    item = _object({"Promo&Discount": detail}, "Promo&Discount")
    return _object(
        {"MPItemFeedHeader": header, "MPItem": {"type": "array", "items": item, "minItems": 1}},
        "MPItemFeedHeader",
        "MPItem",
    )


def _feed(
    value: str,
    reference: str,
    scope: str,
    media: tuple[str, ...],
    *,
    inline: dict[str, Any] | None = None,
) -> Operation:
    name = value.upper()
    cap = FEED_LIMITS[name][2]
    # Exactly one file part. The encoder charges 1024 extra bytes per part.
    # For direct JSON the local 2 MB guard is not a published provider quota.
    request_bytes = cap + (1024 if media else 0) if cap is not None else 2 * MB
    return Operation(
        key="feed_submit_" + name.lower(),
        method="POST",
        path="/v3/feeds",
        fields=(
            Field("feedType", "query", required=True, enum=(value,)),
            *(
                (Field("requestType", "query", required=True, enum=("SHIPPING_CONFIG",)),)
                if value == "PROGRAM_ACTIONS"
                else ()
            ),
        ),
        family="feeds",
        permission=f"action:walmart:{scope}:write",
        source=REFERENCE + reference,
        enabled=True,
        mutating=True,
        has_body=True,
        body_required=True,
        request_content_type="multipart/form-data" if media else "application/json",
        request_schema=_upload_schema(media) if media else inline or _price_schema(),
        wire={
            "response_media": ["application/json"],
            **({"provider_basic": True} if name == "PROGRAM_ACTIONS" else {}),
            "return_write_response": True,
            **(
                transfer_limits(request_bytes, 256_000)
                if request_bytes > INLINE_BODY_MAX and name not in {"INVENTORY", "PRICE", "PROMO"}
                else {
                    "max_request_bytes": request_bytes,
                    "max_response_bytes": 256_000,
                    "large_transfer": request_bytes > INLINE_BODY_MAX,
                }
            ),
            "rate_rules": feed_rules(name),
        },
    )


def _inline_feed(value: str, reference: str, scope: str, record: str) -> Operation:
    header = record + "FeedHeader"
    item: dict[str, Any] = {"type": "object", "minProperties": 1}
    if value == "OMNI_RICH_MEDIA":
        item["required"] = ["Orderable", "Visible"]
        item["properties"] = {
            key: {"type": "object", "minProperties": 1} for key in item["required"]
        }
    schema = _object(
        {
            header: {"type": "object", "minProperties": 1},
            record: {
                "type": "array",
                "minItems": 1,
                "items": item,
            },
        },
        header,
        record,
    )
    return _feed(value, reference, scope, (), inline=schema)


def reviewed_feed_operations() -> tuple[Operation, ...]:
    """Distinct keys pin each feedType, even for identical POST paths."""
    xml = ("application/xml", "text/xml")
    return (
        _feed("CPT_SELLER_ELIGIBILITY", "pricebulkuploads", "price", xml),
        _feed("MP_INVENTORY", "post_v3-feeds", "inventory", ("application/json",)),
        _feed("inventory", "post_v3-feeds", "inventory", ("application/json", *xml)),
        _feed("PRICE_AND_PROMOTION", "post_v3-feeds-feedtype-price-and-promotion", "price", ()),
        _feed("price", "pricebulkuploads", "price", xml),
        _feed("promo", "updatebulkpromotionalprice", "price", xml),
        _inline_feed(
            "PROGRAM_ACTIONS",
            "bulkmigrateoffersforsimplifiedshippingsettings",
            "shipping",
            "ProgramAction",
        ),
        _inline_feed(
            "WALMART_FUNDED_INCENTIVES_ENROLLMENT",
            "walmartfundedincentivesenrollment",
            "incentives",
            "ProgramAction",
        ),
        _inline_feed(
            "INCENTIVE_ENROLLMENT",
            "reducedreferralfeeincentivesenrollment",
            "incentives",
            "ProgramAction",
        ),
        _inline_feed("OMNI_RICH_MEDIA", "richmediaoperation", "items", "SupplierItem"),
        _feed("RETURNS_OVERRIDES", "bulkitemoverridefeed", "returns", ("application/zip",)),
        _feed("OMNI_WFS", "convertitemforwfs", "wfs_items", ("application/json",)),
        _feed(
            "lagtime",
            "updatelagtimebulk",
            "shipping",
            (),
            inline=_object(
                {
                    "lagTimeHeader": {"type": "object", "minProperties": 1},
                    "lagTime": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"type": "object", "minProperties": 1},
                    },
                },
                "lagTimeHeader",
                "lagTime",
            ),
        ),
        _feed("MP_ITEM", "itembulkuploads", "items", ("application/json",)),
        _feed("MP_ITEM_MATCH", "itembulkuploads", "items", ("application/json",)),
        _feed("MP_MAINTENANCE", "itembulkuploads", "items", ("application/json",)),
        _feed("DELETE_ITEM", "itembulkuploads", "items_delete", ("application/json",)),
        _feed("ITEM", "itembulkuploads", "items", ("application/json",)),
        _feed("SPLIT_AND_MERGE", "itembulkuploads", "items", ("application/json",)),
        _feed("MP_VIRTUAL_PACK_BUNDLE", "itembulkuploads", "items", ("application/json",)),
        _feed("OMNI_MAINTENANCE", "itembulkuploads", "items", ("application/json",)),
        _feed("MP_ITEM_PRICE_UPDATE", "itembulkuploads", "price", ("application/json",)),
        _feed("MP_WFS_ITEM", "itembulkuploads", "items", ("application/json",)),
        _feed("MP_WFS_MAINTENANCE", "itembulkuploads", "items", ("application/json",)),
        _feed("SKU_TEMPLATE_MAP", "itembulkuploads", "shipping", ("application/json",)),
        _feed("SHIPPING_OVERRIDES", "itembulkuploads", "shipping", ("application/json",)),
    )
