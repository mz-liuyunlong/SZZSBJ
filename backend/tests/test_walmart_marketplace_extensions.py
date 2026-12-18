"""Offline contract tests: never request credentials or make network calls."""

from copy import deepcopy
from typing import Any

import pytest

from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    Operation,
    contract_dict,
    operation_from_contract,
)
from app.integrations.walmart.marketplace_extensions import marketplace_extensions
from app.integrations.walmart.public_catalog import reviewed_public_operations
from app.integrations.walmart.public_feed_catalog import FEED_LIMITS, reviewed_feed_operations

REGISTRY = ContractRegistry(reviewed_public_operations())
ADDITIONS = marketplace_extensions() + reviewed_feed_operations()


@pytest.mark.parametrize("operation", ADDITIONS, ids=[op.key for op in ADDITIONS])
def test_contract(operation: Operation) -> None:
    assert operation_from_contract(contract_dict(operation)) == operation
    assert operation.permission and operation.family
    assert operation.wire and operation.wire["rate_rules"]
    if operation.method != "GET":
        with pytest.raises(ContractError, match="WRITE_NOT_AUTHORIZED"):
            REGISTRY.prepare(operation.key)
    with pytest.raises(ContractError, match="PARAM_NOT_ALLOWED"):
        REGISTRY.prepare(operation.key, params={"unregisteredField": "x"}, allow_writes=True)


def test_feed_types() -> None:
    names = {op.fields[0].enum[0].upper() for op in reviewed_feed_operations()}
    assert names == set(FEED_LIMITS) - {"OMNI_DSV_ITEM", "DSV_INVENTORY"}
    params = {"feedType": "MP_ITEM"}
    body = {
        "file": {
            "filename": "items.json",
            "content_type": "application/json",
            "data_base64": "e30=",
        }
    }
    REGISTRY.prepare("feed_submit_mp_item", params=params, body=body, allow_writes=True)
    with pytest.raises(ContractError):
        REGISTRY.prepare("feed_submit_delete_item", params=params, body=body, allow_writes=True)


def test_report_versions() -> None:
    for name, version, key in [
        ("ITEM", "v6", "report_item_versions"),
        ("ITEM_PERFORMANCE", "v2", "report_item_performance_versions"),
        ("DELIVERY_DEFECT", "v1", "report_additional_v1"),
    ]:
        params = {"reportType": name, "reportVersion": version}
        REGISTRY.prepare(key, params=params, body={}, allow_writes=True)
        params["reportVersion"] = "v7"
        with pytest.raises(ContractError):
            REGISTRY.prepare(key, params=params, body={}, allow_writes=True)


def test_shared_budget() -> None:
    first = REGISTRY.get("catalog_search").wire
    second = REGISTRY.get("item_associations").wire
    assert first and second and first["rate_rules"] == second["rate_rules"]


def test_order_path_and_body() -> None:
    params = {"purchaseOrderId": "12345"}
    assert REGISTRY.prepare("order_acknowledge", params=params, allow_writes=True).path.endswith(
        "/12345/acknowledge"
    )
    for body in (None, {}, {"orderShipment": {}}, {"unknown": 1}):
        with pytest.raises(ContractError):
            REGISTRY.prepare("order_ship", params=params, body=body, allow_writes=True)
    with pytest.raises(ContractError):
        REGISTRY.prepare(
            "order_cancel",
            params={"purchaseOrderId": "../x"},
            body={"orderCancellation": {"orderLines": [{}]}},
            allow_writes=True,
        )


def _order_lines(name, **line):
    return {name: {"orderLines": {"orderLine": [{"lineNumber": "1", **line}]}}}


def _status_lines(name, status, **details):
    return _order_lines(
        name,
        orderLineStatuses={
            "orderLineStatus": [
                {
                    "status": status,
                    "statusQuantity": {"unitOfMeasurement": "EA", "amount": "1"},
                    **details,
                }
            ]
        },
    )


WRITE_BODIES = {
    "order_ship": _status_lines(
        "orderShipment",
        "Shipped",
        trackingInfo={
            "shipDateTime": 1760000000000,
            "carrierName": {"carrier": "UPS"},
            "methodCode": "Standard",
            "trackingNumber": "sample-tracking",
        },
    ),
    "order_cancel": _status_lines(
        "orderCancellation", "Cancelled", cancellationReason="SELLER_CANCEL_OUT_OF_STOCK"
    ),
    "order_refund": _order_lines(
        "orderRefund",
        isFullRefund=False,
        refunds={
            "refund": [
                {
                    "refundCharges": {
                        "refundCharge": [
                            {
                                "refundReason": "DamagedItem",
                                "charge": {
                                    "chargeType": "PRODUCT",
                                    "chargeName": "ItemPrice",
                                    "chargeAmount": {"currency": "USD", "amount": -3.50},
                                },
                            }
                        ]
                    }
                }
            ]
        },
    ),
    "return_refund": {
        "customerOrderId": "sample",
        "refundLines": [
            {"returnOrderLineNumber": 1, "quantity": {"unitOfMeasure": "EA", "measurementValue": 1}}
        ],
    },
    "inventory_multinode_update": {
        "inventories": {"nodes": [{"shipNode": "123", "inputQty": {"unit": "EACH", "amount": 0}}]}
    },
}


@pytest.mark.parametrize("op", marketplace_extensions(), ids=lambda op: op.key)
def test_offline_request_encoding(op: Operation) -> None:
    """Exercise transport encoding without asserting business payload acceptance."""
    values: dict[str, Any] = {
        "string": "example",
        "number": 1,
        "integer": 1,
        "boolean": True,
        "object": {"example": 1},
        "array": ["example"],
    }
    params = {
        f.name: f.enum[0] if f.enum else (f.schema or {}).get("enum", [values[f.kind]])[0]
        for f in op.fields
    }
    body = None
    if op.key in WRITE_BODIES:
        body = WRITE_BODIES[op.key]
    elif op.request_schema is not None:

        def example(schema: dict[str, Any]) -> Any:
            if "enum" in schema:
                return schema["enum"][0]
            if schema.get("format") == "date":
                return "2026-12-10"
            if schema.get("format") == "date-time":
                return "2026-12-10T12:00:00Z"
            if schema["type"] == "array" and "items" in schema:
                return [example(schema["items"])]
            if schema["type"] == "object" and "properties" in schema:
                return {k: example(v) for k, v in schema["properties"].items()}
            return values[schema["type"]]

        body = {
            k: example(v) for k, v in op.request_schema["properties"].items() if k != "rowFilters"
        }
    if op.key == "assortment_reject":
        body = {
            "recommendationType": "ITEM",
            "itemRecommendationUniqueIds": ["one"],
            "rejectionCodes": ["ITEM_DISCONTINUED"],
        }
    elif op.key == "sem_campaign_recommendations":
        body = {
            "page": {"offset": 0, "limit": 10},
            "filters": [{"field": "campaignIds", "values": ["123"]}],
        }
    elif op.key == "schedule_create":
        body = {"frequency": "DAILY", "repeatsEvery": 1, "hour": 0}
    elif op.key == "schedule_update":
        body = {"hour": 23}
    elif op.key == "report_item_performance_versions":
        body = {}
    result = REGISTRY.prepare(op.key, params=params, body=body, allow_writes=True)
    assert "{" not in result.path
    assert result.method == op.method


@pytest.mark.parametrize(
    "key",
    [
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
    ],
)
def test_wfs_version(key: str) -> None:
    op = REGISTRY.get(key)
    params = {
        f.name: f.enum[0] if f.enum else "X"
        for f in op.fields
        if f.required and f.name != "WM_GLOBAL_VERSION"
    }
    body = {"payload": {"id": "X"}} if op.has_body else None
    if key == "wfs_quantity_recommendations":
        body = {"listOfSkus": ["example"]}
    for invalid in ({}, {"WM_GLOBAL_VERSION": "3.0"}):
        with pytest.raises(ContractError):
            REGISTRY.prepare(key, params={**params, **invalid}, body=body, allow_writes=True)
    request = REGISTRY.prepare(
        key, params={**params, "WM_GLOBAL_VERSION": "3.1"}, body=body, allow_writes=True
    )
    assert request.headers["wm_global_version"] == "3.1"


def test_performance_window() -> None:
    key = "report_item_performance_versions"
    params = {"reportType": "ITEM_PERFORMANCE", "reportVersion": "v3"}
    body = {
        "dataStartTime": "2024-01-01T00:00:00Z",
        "dataEndTime": "2025-12-31T00:00:00Z",
        "dateGranularity": "DAILY",
    }
    for granularity in ("DAILY", "WEEKLY", "MONTHLY", "QUARTERLY"):
        REGISTRY.prepare(
            key, params=params, body={**body, "dateGranularity": granularity}, allow_writes=True
        )
    for invalid in [{k: v for k, v in body.items() if k != missing} for missing in body] + [
        {**body, "dateGranularity": "bad"},
        {**body, "dataEndTime": "2023-01-01T00:00:00Z"},
        {**body, "dataEndTime": "2025-12-31T00:00:01Z"},
    ]:
        with pytest.raises(ContractError):
            REGISTRY.prepare(key, params=params, body=invalid, allow_writes=True)
    with pytest.raises(ContractError):
        REGISTRY.prepare(
            key, params={**params, "reportVersion": "v2"}, body=body, allow_writes=True
        )


@pytest.mark.parametrize(
    ("freq", "extras"),
    [
        ("HOURLY", {}),
        ("DAILY", {"hour": 0}),
        ("WEEKLY", {"hour": 23, "dayOfWeek": 6}),
        ("MONTHLY", {"hour": 8, "dayOfMonth": 31}),
        ("YEARLY", {"hour": 12, "dayOfMonth": 1, "monthOfYear": 12}),
    ],
)
def test_schedule(freq: str, extras: dict[str, int]) -> None:
    params = {"reportType": "ITEM", "reportVersion": "v1"}
    body = {"frequency": freq, "repeatsEvery": 1, **extras}
    REGISTRY.prepare("schedule_create", params=params, body=body, allow_writes=True)
    for field in body:
        with pytest.raises(ContractError):
            REGISTRY.prepare(
                "schedule_create",
                params=params,
                body={k: v for k, v in body.items() if k != field},
                allow_writes=True,
            )
    for field, value in {
        "repeatsEvery": 0,
        "dayOfMonth": 32,
        "dayOfWeek": 7,
        "hour": 24,
        "monthOfYear": 13,
    }.items():
        with pytest.raises(ContractError):
            REGISTRY.prepare(
                "schedule_update",
                params={"scheduleId": "x"},
                body={field: value},
                allow_writes=True,
            )


def test_us_wfs_orders_use_standard_list_bucket() -> None:
    from app.integrations.walmart.provider_rate_catalog import RATE_PROFILES

    req = REGISTRY.prepare(
        "orders_wfs_list",
        params={"shipNodeType": "WFSFulfilled", "limit": 200, "nextCursor": "page-2"},
    )
    method, path, rules = RATE_PROFILES["orders_list"]
    assert (req.method, req.path) == (method, path) == ("GET", "/v3/orders")
    assert req.query["nextCursor"] == "page-2"
    assert req.wire and req.wire["rate_rules"] == list(rules)
    for params in (
        {},
        {"shipNodeType": "SellerFulfilled"},
        {"shipNodeType": "WFSFulfilled", "limit": 201},
    ):
        with pytest.raises(ContractError):
            REGISTRY.prepare("orders_wfs_list", params=params)


def test_required_fields_and_paging() -> None:
    REGISTRY.prepare("pricing_insights", body={"pageNumber": 0}, allow_writes=True)
    REGISTRY.prepare("sem_campaign_recommendations", allow_writes=True)
    params = {
        "WM_GLOBAL_VERSION": "3.1",
        "shipmentId": "one",
        "modeType": "Parcel",
        "limit": 50,
        "offset": 50000,
    }
    REGISTRY.prepare("wfs_tracking", params=params)
    for extra in ({"limit": 51}, {"offset": 50001}, {"modeType": "Ocean"}):
        with pytest.raises(ContractError):
            REGISTRY.prepare("wfs_tracking", params={**params, **extra})
    del params["modeType"]
    with pytest.raises(ContractError):
        REGISTRY.prepare("wfs_tracking", params=params)
    for key, body in [
        ("pricing_insights", {"filter": [{}]}),
        ("pricing_insights", {"pageNumber": -1}),
        ("review_items_update", {"items": [{"id": "1"}], "status": "INVALID"}),
        ("review_items_update", {"items": [{"id": "1"}]}),
        (
            "sem_campaign_recommendations",
            {"filters": [{"field": "campaignIds", "values": ["1"]}] * 2},
        ),
        (
            "sem_campaign_recommendations",
            {"filters": [{"field": "recommendationType", "values": ["1"]}]},
        ),
        ("sem_campaign_recommendations", {"page": {"offset": 0}}),
    ]:
        with pytest.raises(ContractError):
            REGISTRY.prepare(key, body=body, allow_writes=True)


def test_rejection_requires_one_selector_and_explanation() -> None:
    common = {"recommendationType": "ITEM", "rejectionCodes": ["OTHER_REASON"]}
    selection = {"itemRecommendationUniqueIds": ["one"]}
    valid = {**common, **selection, "customRejectionMessage": "unavailable"}
    REGISTRY.prepare("assortment_reject", body=valid, allow_writes=True)
    for body in (
        common,
        {**common, **selection},
        {**valid, "filterCriteria": {"brand": "one"}},
        {**valid, "itemRecommendationUniqueIds": ["one"] * 101},
    ):
        with pytest.raises(ContractError):
            REGISTRY.prepare("assortment_reject", body=body, allow_writes=True)


def test_identity_bound_to_store_and_request(monkeypatch) -> None:
    import json

    from app.integrations.walmart import public_wire

    env = "SZZSBJ_WALMART_MARKETPLACE_IDENTITIES"
    store = "HK2614"
    data = {
        "wm_partner_id": "sample-seller",
        "wm.tenant_id": "sample-tenant",
        "loggedinuser": "sample-user",
        "partnerId": "sample-id",
        "wm_audit.origin_source": "sample-origin",
    }
    monkeypatch.delenv(env, raising=False)
    empty = ContractRegistry(marketplace_extensions())
    monkeypatch.setenv(env, json.dumps({store: data}))
    reg = ContractRegistry(marketplace_extensions())
    for key in (
        "tax_forms",
        "tax_form_download",
        "wfs_unpublished",
        "mcs_channel_get",
        "mcs_channel_update",
    ):
        op = reg.get(key)
        params = {
            f.name: f.enum[0] if f.enum else data.get(f.name, data.get(f.name.lower(), "one"))
            for f in op.fields
            if f.required
        }
        req = reg.prepare(
            key,
            params=params,
            body={"payload": {"id": "1"}} if op.has_body else None,
            allow_writes=True,
        )
        profile = req.wire
        assert profile and "sample-" not in json.dumps(contract_dict(op))
        public_wire.validate_store_headers(profile, req.headers, store, req.query)
        for invalid, who, headers, query in [
            (empty.get(key).wire, store, req.headers, req.query),
            (profile, "CN2502", req.headers, req.query),
            (profile, store, {}, req.query),
            (profile, store, req.headers, {**req.query, "partnerId": "other"}),
        ]:
            with pytest.raises(public_wire.WireRejected, match="STORE_MISMATCH"):
                public_wire.validate_store_headers(invalid, headers, who, query)
    for bad in ('{"wrong":{}}', '{"HK2614":{},"HK2614":{}}', '{"HK2614":{"unknown":"value"}}'):
        monkeypatch.setenv(env, bad)
        with pytest.raises(ContractError, match="IDENTITIES_INVALID"):
            marketplace_extensions()


def test_us_reference_review_covers_each_new_operation_once() -> None:
    import csv
    from pathlib import Path

    original_feeds = {"inventory", "MP_INVENTORY", "price", "promo", "PRICE_AND_PROMOTION"}
    keys = {op.key for op in marketplace_extensions()} | {
        op.key for op in reviewed_feed_operations() if op.fields[0].enum[0] not in original_feeds
    }
    with (
        Path(__file__)
        .with_name("marketplace_extensions_review.csv")
        .open(encoding="utf-8") as stream
    ):
        rows = list(csv.DictReader(stream))
    assert len(rows) == len(keys) == 109
    assert {row["操作"] for row in rows} == keys
    for row in rows:
        op = REGISTRY.get(row["操作"])
        assert (op.method, op.path, op.source) == (row["方法"], row["美国站路径"], row["官方参考"])
        assert op.wire
        required = [f.name for f in op.fields if f.required]
        if op.wire.get("provider_basic"):
            required.append("Authorization")
        assert (" ".join(required) or "-") == row["额外必传参数及请求头"]
        assert (" ".join((op.request_schema or {}).get("required", [])) or "-") == row[
            "请求体必填字段"
        ]
        assert (op.request_content_type if op.has_body else "-") == row["发送格式"].split()[0]
        assert "|".join(op.wire["response_media"]) == row["响应"]
        if row["Feed类型"] != "-":
            assert op.fields[0].enum == (row["Feed类型"],)
        rule = op.wire["rate_rules"][0]
        unit = {60000: "min", 3600000: "hour", 86400000: "day"}[rule["window_ms"]]
        assert f"{rule['limit']}/{unit}" == row["本地上限"]


@pytest.mark.parametrize("key", WRITE_BODIES)
def test_write_targets_and_roundtrip(key):
    params = {REGISTRY.get(key).fields[0].name: "123"}
    body = deepcopy(WRITE_BODIES[key])
    with pytest.raises(ContractError, match="WRITE_NOT_AUTHORIZED"):
        REGISTRY.prepare(key, params=params, body=body)
    request = REGISTRY.prepare(key, params=params, body=body, allow_writes=True)
    reader = ContractRegistry((operation_from_contract(request.contract),))
    assert reader.prepare(key, params=params, body=body, allow_writes=True).body == body
    if key == "return_refund":
        lines = body["refundLines"]
    elif key == "inventory_multinode_update":
        lines = body["inventories"]["nodes"]
    else:
        lines = next(iter(body.values()))["orderLines"]["orderLine"]
    lines.append(deepcopy(lines[0]))
    with pytest.raises(ContractError, match="DUPLICATE_WRITE_TARGET"):
        reader.prepare(key, params=params, body=body, allow_writes=True)
    for invalid in ([], [0], [{}], [{"example": True}]):
        lines[:] = invalid
        with pytest.raises(ContractError):
            REGISTRY.prepare(key, params=params, body=body, allow_writes=True)


@pytest.mark.parametrize(
    ("key", "path", "invalid"),
    [
        (
            "order_ship",
            "orderShipment.orderLines.orderLine.0.orderLineStatuses.orderLineStatus.0.trackingInfo.trackingNumber",
            "  ",
        ),
        (
            "order_ship",
            "orderShipment.orderLines.orderLine.0.orderLineStatuses.orderLineStatus.0.trackingInfo.shipDateTime",
            True,
        ),
        (
            "order_cancel",
            "orderCancellation.orderLines.orderLine.0.orderLineStatuses.orderLineStatus.0.statusQuantity.amount",
            "0",
        ),
        (
            "order_cancel",
            "orderCancellation.orderLines.orderLine.0.orderLineStatuses.orderLineStatus.0.cancellationReason",
            "UNKNOWN",
        ),
        (
            "order_cancel",
            "orderCancellation.orderLines.orderLine.0.orderLineStatuses.orderLineStatus.0.status",
            "Shipped",
        ),
        (
            "order_refund",
            "orderRefund.orderLines.orderLine.0.refunds.refund.0.refundCharges.refundCharge.0.charge.chargeAmount.amount",
            3,
        ),
        (
            "order_refund",
            "orderRefund.orderLines.orderLine.0.refunds.refund.0.refundCharges.refundCharge.0.charge.chargeAmount.currency",
            "CNY",
        ),
        ("order_refund", "orderRefund.purchaseOrderId", "999"),
        ("order_refund", "orderRefund.orderLines.orderLine.0.refunds.refund", []),
        ("return_refund", "returnOrderId", "999"),
        ("return_refund", "refundLines.0.quantity.measurementValue", 0),
        ("return_refund", "refundLines.0.quantity.measurementValue", True),
        ("inventory_multinode_update", "inventories.nodes.0.shipNode", ""),
        ("inventory_multinode_update", "inventories.nodes.0.inputQty.amount", -1),
        ("inventory_multinode_update", "inventories.nodes.0.inputQty.amount", 2.5),
        ("inventory_multinode_update", "inventories.nodes.0.inputQty.unit", "BAD"),
        ("inventory_multinode_update", "inventories.nodes.0.inventoryAvailableDate", "2026-02-30"),
    ],
)
def test_invalid_write_fields(key, path, invalid):
    params = {REGISTRY.get(key).fields[0].name: "123"}
    body = deepcopy(WRITE_BODIES[key])
    *parents, name = path.split(".")
    target = body
    for part in parents:
        target = target[int(part) if part.isdecimal() else part]
    target[name] = invalid
    with pytest.raises(ContractError):
        REGISTRY.prepare(key, params=params, body=body, allow_writes=True)
