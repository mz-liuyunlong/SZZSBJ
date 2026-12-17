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
        ("ITEM_PERFORMANCE", "v3", "report_item_performance_versions"),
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
    result = REGISTRY.prepare(op.key, params=params, body=body, allow_writes=True)
    assert "{" not in result.path
    assert result.method == op.method
