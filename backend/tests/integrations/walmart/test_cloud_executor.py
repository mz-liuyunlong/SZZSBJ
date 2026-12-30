"""Cloud executor tests: independent authorization, no external I/O."""

from __future__ import annotations

from typing import Any

import pytest

from app.integrations.walmart.cloud_executor import WalmartCloudExecutor


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[object] = []

    def execute(self, *, store_code: str, request: object) -> tuple[int, Any]:
        self.calls.append((store_code, request))
        return 200, {"data": [{"sku": "synthetic"}]}


def event(*, store: str = "HK2615", operation: str = "listItems") -> dict[str, Any]:
    write = operation == "updateItem"
    return {
        "version": 1,
        "operation": "marketplace_call",
        "store_code": store,
        "api_key": operation,
        "method": "POST" if write else "GET",
        "path": "/v3/items",
        "query": {},
        "body": {"sku": "synthetic"} if write else None,
        "approval_ref": "owner-review" if write else None,
    }


@pytest.mark.parametrize("store", ["CN2502", "HK2614", "HK2701"])
@pytest.mark.parametrize("version", [1, 2, 4])
@pytest.mark.parametrize("operation", ["listItems", "updateItem"])
def test_unsigned_transport_never_runs(version, store, operation):
    transport = FakeTransport()
    executor = WalmartCloudExecutor(store_allowlist=frozenset({store}), transport=transport)
    reply = executor.handle(dict(event(store=store, operation=operation), version=version))
    assert reply["status"] == "WALMART_CLOUD_POLICY_REQUIRED"
    assert transport.calls == []
