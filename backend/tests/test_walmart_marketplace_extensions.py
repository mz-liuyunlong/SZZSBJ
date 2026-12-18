"""Offline contract tests: never request credentials or make network calls."""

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
    params = {f.name: f.enum[0] if f.enum else values[f.kind] for f in op.fields}
    body = None
    if op.request_schema is not None:
        body = {
            k: values[v["type"]]
            for k, v in op.request_schema["properties"].items()
            if k != "rowFilters"
        }
    if op.key == "schedule_create":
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
    params = {f.name: "X" for f in op.fields if f.required and f.location != "header"}
    body = {"payload": {"id": "X"}} if op.has_body else None
    for invalid in ({}, {"WM_GLOBAL_VERSION": "3.0"}):
        with pytest.raises(ContractError):
            REGISTRY.prepare(key, params={**params, **invalid}, body=body, allow_writes=True)
    request = REGISTRY.prepare(
        key, params={**params, "WM_GLOBAL_VERSION": "3.1"}, body=body, allow_writes=True
    )
    assert request.headers == {"wm_global_version": "3.1"}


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
