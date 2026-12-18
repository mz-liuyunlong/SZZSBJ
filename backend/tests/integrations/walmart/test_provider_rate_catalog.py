"""Exact per-operation rate profile coverage for packaged Walmart contracts."""

from __future__ import annotations

from typing import Any

import pytest

from app.integrations.walmart.contracts import PreparedRequest
from app.integrations.walmart.provider_rate_catalog import (
    RATE_PROFILES,
    selected_rules_for_request,
)
from app.integrations.walmart.request_budget import SharedRequestBudget
from app.integrations.walmart.unified_api import reviewed_registry


class FakeRedis:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def eval(self, *args: Any) -> int:
        self.calls.append(args)
        return 1


def _request(key: str, query: dict[str, Any], *, path: str | None = None) -> PreparedRequest:
    method, template, _rules = RATE_PROFILES[key]
    return PreparedRequest(
        key=key,
        method=method,
        path=path or template,
        query=query,
        body=None,
        is_write=method != "GET",
        contract={"key": key, "method": method, "path": template},
    )


def test_profiles_exactly_match_packaged_contracts() -> None:
    registry = reviewed_registry()
    assert len(RATE_PROFILES) == 75
    assert set(RATE_PROFILES) == {k for k in registry.keys() if registry.get(k).wire is None}
    for key, (method, path, rules) in RATE_PROFILES.items():
        operation = registry.get(key)
        assert (operation.method, operation.path) == (method, path)
        assert rules
        for rule in rules:
            query = {"sample": "value"} if rule.get("query_present") is True else {}
            request = _request(key, query)
            assert selected_rules_for_request(request)


def test_item_list_uses_query_sensitive_default_limits() -> None:
    no_query = selected_rules_for_request(_request("items_list", {}))
    with_query = selected_rules_for_request(_request("items_list", {"limit": 20}))
    assert [(rule["limit"], rule["window_ms"]) for rule in no_query or ()] == [(300, 60_000)]
    assert [(rule["limit"], rule["window_ms"]) for rule in with_query or ()] == [(60, 60_000)]


def test_feed_status_operations_share_one_store_bucket() -> None:
    redis = FakeRedis()
    budget = SharedRequestBudget(redis, limit=100, window_ms=60_000)
    budget.claim_operation("HK2615", _request("feed_status_list", {}))
    budget.claim_operation(
        "HK2615",
        _request("feed_item_status", {}, path="/v3/feeds/feed-1"),
    )
    assert len(redis.calls) == 2
    assert redis.calls[0][2] == redis.calls[1][2]
    assert redis.calls[0][3:] == (5000, 60_000)


def test_known_profile_fails_closed_for_contract_drift() -> None:
    request = _request("report_download", {})
    request = PreparedRequest(
        key=request.key,
        method=request.method,
        path=request.path,
        query=request.query,
        body=request.body,
        is_write=request.is_write,
        contract={"key": request.key, "method": "GET", "path": "/v3/other"},
    )
    with pytest.raises(Exception, match="WALMART_RATE_RULE_INVALID"):
        selected_rules_for_request(request)


def test_sem_item_recommendation_aliases_share_one_store_bucket() -> None:
    reg = reviewed_registry()
    rules = [
        selected_rules_for_request(reg.prepare(key, params={"limit": 100}))
        for key in ("sem_items_recommendations", "sem_item_recommendations")
    ]
    assert (
        rules[0]
        == rules[1]
        == [{"group": "provider_sem_items_recommendations", "limit": 10, "window_ms": 60000}]
    )
