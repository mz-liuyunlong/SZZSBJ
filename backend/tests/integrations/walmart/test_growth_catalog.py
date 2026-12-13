"""Review Accelerator item list: the one reviewed read-semantic POST (empty body only)."""

from __future__ import annotations

import pytest

from app.integrations.walmart.contract_signing import READ_SEMANTIC_NON_GET_KEYS, risk_for
from app.integrations.walmart.contracts import ContractError
from app.integrations.walmart.growth_catalog import (
    REVIEW_ACCELERATOR_ITEMS_KEY,
    REVIEW_ACCELERATOR_ITEMS_PATH,
    growth_read_registry,
)
from app.integrations.walmart.unified_api import load_unified_registry, reviewed_registry

KEY = REVIEW_ACCELERATOR_ITEMS_KEY


def test_growth_registry_operations_are_read_posts_disabled_by_default() -> None:
    registry = growth_read_registry()
    # 2026-11-24 second batch added three more read-semantic POST queries to the family
    assert set(registry.keys()) == {
        KEY,
        "review_accelerator_categories",
        "assortment_recommendations",
        "assortment_categorization_counts",
    }
    assert all(not registry.get(key).enabled for key in registry.keys())
    assert all(
        registry.get(key).method == "POST" and not registry.get(key).is_write
        for key in registry.keys()
    )
    operation = registry.get(KEY)
    assert (operation.method, operation.path) == ("POST", REVIEW_ACCELERATOR_ITEMS_PATH)
    assert operation.enabled is False and operation.is_write is False
    with pytest.raises(ContractError, match="WALMART_OPERATION_NOT_APPROVED"):
        registry.prepare(KEY, body={})
    with pytest.raises(ContractError, match="WALMART_APPROVED_OPERATION_UNKNOWN"):
        growth_read_registry(approved_keys=frozenset({"review_accelerator_enroll"}))


def test_items_accepts_only_scroll_id_and_one_status_date_range_filter() -> None:
    """2026-12-12「放开」：请求体只许 filter.itemStatus + filter.dateRange，别的都拒。"""
    registry = growth_read_registry(approved_keys=frozenset({KEY}))
    body = {"filter": {"itemStatus": "ENROLLED", "dateRange": "7DAYS"}}
    request = registry.prepare(KEY, params={"scrollId": "*"}, body=body)
    assert (request.method, request.path) == ("POST", REVIEW_ACCELERATOR_ITEMS_PATH)
    assert dict(request.query) == {"scrollId": "*"} and request.body == body
    assert request.is_write is False
    for status in ("COMPLETE", "ELIGIBLE", "ENROLLED_FAV"):
        other = {"filter": {"itemStatus": status, "dateRange": "30DAYS"}}
        registry.prepare(KEY, params={"scrollId": "*"}, body=other)
    # 空对象不再接受（沃尔玛本来就拒：filter must not be null）
    with pytest.raises(ContractError, match="WALMART_BODY_REQUIRED_FIELD"):
        registry.prepare(KEY, params={"scrollId": "*"}, body={})
    # 多一个键（顶层或 filter 里）都拒
    with pytest.raises(ContractError, match="WALMART_BODY_FIELD_NOT_ALLOWED"):
        registry.prepare(KEY, params={"scrollId": "*"}, body={**body, "status": "ENROLLED"})
    with pytest.raises(ContractError, match="WALMART_BODY_FIELD_NOT_ALLOWED"):
        registry.prepare(
            KEY,
            params={"scrollId": "*"},
            body={"filter": {"itemStatus": "ENROLLED", "dateRange": "7DAYS", "sku": "x"}},
        )
    # 缺一个键、枚举外的值都拒
    with pytest.raises(ContractError, match="WALMART_BODY_REQUIRED_FIELD"):
        registry.prepare(KEY, params={"scrollId": "*"}, body={"filter": {"itemStatus": "ENROLLED"}})
    with pytest.raises(ContractError, match="WALMART_FIELD_INVALID"):
        bad_status = {"filter": {"itemStatus": "OPTED_OUT", "dateRange": "7DAYS"}}
        registry.prepare(KEY, params={"scrollId": "*"}, body=bad_status)
    with pytest.raises(ContractError, match="WALMART_FIELD_INVALID"):
        bad_range = {"filter": {"itemStatus": "ENROLLED", "dateRange": "90DAYS"}}
        registry.prepare(KEY, params={"scrollId": "*"}, body=bad_range)
    with pytest.raises(ContractError):
        registry.prepare(KEY, params={"scrollId": "*"}, body=None)
    with pytest.raises(ContractError):
        registry.prepare(KEY, params={"scrollId": "*"}, body=[])
    with pytest.raises(ContractError, match="WALMART_PARAM_NOT_ALLOWED"):
        registry.prepare(KEY, params={"scrollId": "*", "limit": 10}, body=body)


def test_risk_is_read_on_both_sides_and_registered_in_reviewed_registry() -> None:
    assert KEY in READ_SEMANTIC_NON_GET_KEYS  # full set is checked in test_second_batch_catalogs
    assert risk_for("POST", KEY) == "read"
    assert risk_for("POST", "wfs_inbound_preview") == "write"
    assert risk_for("PUT", KEY) == "write"  # the exception is for POST only (审核 P3-1)
    assert risk_for("DELETE", KEY) == "write"
    operation = reviewed_registry().get(KEY)
    assert operation.family == "growth" and operation.permission == "action:walmart:growth:read"
    assert operation.risk == "read"
    unified = load_unified_registry(frozenset({KEY}))
    assert unified.get(KEY).enabled is True and unified.get(KEY).is_write is False
