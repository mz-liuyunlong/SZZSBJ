"""Offline validation of US shared-only extension contracts."""

import pytest

from app.integrations.walmart.cloud_contracts import READ_FAMILIES, WRITE_FAMILIES
from app.integrations.walmart.contracts import ContractError, ContractRegistry
from app.integrations.walmart.public_catalog import reviewed_public_operations
from app.integrations.walmart.public_wire import selected_rules
from app.integrations.walmart.unified_api import reviewed_registry


@pytest.fixture
def registry():
    return ContractRegistry(reviewed_public_operations())


def test_extensions_are_unique_and_not_packaged():
    operations = reviewed_public_operations()
    packaged = {key for factory, _family in READ_FAMILIES for key in factory().keys()} | {
        key for _factory, _family, keys, _permission in WRITE_FAMILIES for key in keys
    }
    keys = {op.key for op in operations}
    assert len(keys) == len(operations)
    assert not keys & packaged
    reads = [op for op in operations if not op.is_write]
    assert len({(op.method, op.path) for op in reads}) == len(reads)
    writes = [op for op in operations if op.is_write]
    assert all(op.method != "GET" for op in writes)
    writes = [op for op in writes if op.path == "/v3/feeds"]
    assert all(op.method == "POST" for op in writes)
    assert len({op.fields[0].enum for op in writes}) == len(writes) == 26


@pytest.mark.parametrize(
    "operation",
    [op for op in reviewed_public_operations() if not op.is_write],
    ids=lambda op: op.key,
)
def test_reviewed_operation_prepares_and_binds_quota(registry, operation):
    params = {
        field.name: field.enum[0]
        if field.enum
        else ("01-2026" if field.name == "monthYear" else "test-id")
        for field in operation.fields
        if field.required
    }
    request = registry.prepare(operation.key, params=params)
    assert request.method == "GET"
    assert not request.is_write
    assert request.body is None
    assert operation.source.startswith("https://developer.walmart.com/us-marketplace/reference/")
    assert operation.permission == f"action:walmart:{operation.family}:read"
    assert (
        selected_rules(request.wire, request.query)[0]["group"]
        == operation.wire["rate_rules"][0]["group"]
    )
    assert request.contract["wire"] == operation.wire


def test_item_status_count_and_taxonomy_share_provider_quota() -> None:
    unified = reviewed_registry()
    taxonomy = unified.prepare("items_taxonomy")
    count = unified.prepare("items_count_by_status", params={"status": "ALL"})
    taxonomy_rule = selected_rules(taxonomy.wire, taxonomy.query)[0]
    count_rule = selected_rules(count.wire, count.query)[0]
    assert (
        taxonomy_rule
        == count_rule
        == {
            "group": "items_taxonomy",
            "limit": 200,
            "window_ms": 60_000,
        }
    )


def test_parameter_shapes_and_unsafe_input(registry):
    request = registry.prepare(
        "items_gtin_exemption_status", params={"limit": 1000, "exemptionStatus": "APPROVED"}
    )
    assert request.query == {"limit": 1000, "exemptionStatus": "APPROVED"}
    promo = registry.prepare("promotional_prices_get", params={"sku": "ABC-1"})
    assert promo.path.endswith("ABC-1")
    assert registry.prepare("items_assets_list", params={"linkedGtins": ["001", "002"]}).query == {
        "linkedGtins": ["001", "002"]
    }
    with pytest.raises(ContractError):
        registry.prepare("items_gtin_exemption_status", params={"limit": 1001})
    with pytest.raises(ContractError):
        registry.prepare("promotional_prices_get", params={"sku": "../escape"})
    with pytest.raises(ContractError):
        registry.prepare("api_platform_status", params={"url": "https://example.com"})
    with pytest.raises(ContractError):
        registry.prepare("api_platform_status", body={})


def test_required_queries_and_hourly_rates(registry):
    with pytest.raises(ContractError):
        registry.prepare("assortment_recommendation_variants")
    request = registry.prepare(
        "assortment_recommendation_variants", params={"primaryVariantItemId": "123"}
    )
    assert selected_rules(request.wire, request.query)[0]["window_ms"] == 3_600_000
    with pytest.raises(ContractError):
        registry.prepare("mcs_fulfillment_orders_status", params={"limit": 51})
    with pytest.raises(ContractError):
        registry.prepare("mcs_return_orders_status", params={"offset": -1})
