"""Offline pagination tests, with no credentials, network, or database."""

from __future__ import annotations

from typing import Any

import pytest

from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.contracts import ContractRegistry
from app.integrations.walmart.pagination import PageContract, PaginationRejected, collect_read_pages


class FakeClient:
    def __init__(self, bodies: list[dict[str, Any]]) -> None:
        self.bodies = iter(bodies)
        self.calls: list[dict[str, Any]] = []
        self.registry = ContractRegistry.from_openapi(
            {
                "openapi": "3.0.3",
                "paths": {
                    "/v3/items": {
                        "get": {
                            "operationId": "listItems",
                            "parameters": [
                                {"name": "limit", "in": "query", "schema": {"type": "integer"}},
                                {"name": "offset", "in": "query", "schema": {"type": "integer"}},
                                {"name": "nextCursor", "in": "query", "schema": {"type": "string"}},
                            ],
                        }
                    }
                },
            },
            approved_keys=frozenset({"listItems"}),
        )

    def call(self, store_code: str, operation: str, **kwargs: Any) -> WalmartResult:
        self.calls.append(kwargs["params"])
        return WalmartResult(status_code=200, data=next(self.bodies))


def contract(mode: str = "offset") -> PageContract:
    return PageContract(
        operation="listItems",
        items_path=("items",),
        mode=mode,
        total_path=("total",),
        next_cursor_path=("nextCursor",),
    )


def test_complete_offset_pages() -> None:
    client = FakeClient(
        [
            {"items": [{"id": 1}, {"id": 2}], "total": 3},
            {"items": [{"id": 3}], "total": 3},
        ]
    )
    rows = collect_read_pages(client, store_code="HK2615", contract=contract(), page_size=2)
    assert len(rows) == 3
    assert [call["offset"] for call in client.calls] == [0, 2]


def test_incomplete_offset_rejected() -> None:
    client = FakeClient(
        [
            {"items": [{"id": 1}], "total": 3},
            {"items": [], "total": 3},
        ]
    )
    with pytest.raises(PaginationRejected, match="WALMART_PAGE_LIMIT_REACHED"):
        collect_read_pages(
            client, store_code="HK2615", contract=contract(), page_size=2, max_pages=1
        )


def test_cursor_loop_rejected() -> None:
    client = FakeClient(
        [
            {"items": [{"id": 1}], "total": 3, "nextCursor": "one"},
            {"items": [{"id": 2}], "total": 3, "nextCursor": "one"},
        ]
    )
    with pytest.raises(PaginationRejected, match="WALMART_PAGE_CURSOR_LOOP"):
        collect_read_pages(client, store_code="HK2615", contract=contract("cursor"), page_size=2)


def test_page_item_limit_and_shape_rejected() -> None:
    client = FakeClient([{"items": [{"id": 1}, {"id": 2}], "total": 3}])
    with pytest.raises(PaginationRejected, match="WALMART_PAGE_ITEM_LIMIT_EXCEEDED"):
        collect_read_pages(
            client, store_code="HK2615", contract=contract(), page_size=2, max_items=1
        )
    wrong = FakeClient([{"items": {"invalid": 1}, "total": 1}])
    with pytest.raises(PaginationRejected, match="WALMART_PAGE_SHAPE_CHANGED"):
        collect_read_pages(wrong, store_code="HK2615", contract=contract(), page_size=2)


def test_retry_failed_page_without_restarting_successful_page(monkeypatch):
    from app.integrations.walmart import pagination

    class RetryClient(FakeClient):
        def call(self, store_code, operation, **kwargs):
            self.calls.append(dict(kwargs["params"]))
            number = len(self.calls)
            if number == 2:
                return WalmartResult(status_code=503, data=None)
            return WalmartResult(
                status_code=200,
                data={"items": [{"id": 1 if number == 1 else 2}], "total": 2},
            )

    delays = []
    monkeypatch.setattr(pagination.time, "sleep", delays.append)
    client = RetryClient([])
    rows = collect_read_pages(
        client, store_code="HK2615", contract=contract(), page_size=1, retry_attempts=3
    )
    assert rows == ({"id": 1}, {"id": 2})
    assert [call["offset"] for call in client.calls] == [0, 1, 1]
    assert delays == [2]


def test_page_429_not_retried(monkeypatch):
    from app.integrations.walmart import pagination

    class Limited(FakeClient):
        def call(self, store_code, operation, **kwargs):
            self.calls.append(kwargs["params"])
            return WalmartResult(status_code=429, data=None)

    monkeypatch.setattr(pagination.time, "sleep", lambda _: pytest.fail("unexpected retry"))
    client = Limited([])
    with pytest.raises(PaginationRejected, match="WALMART_PAGE_RATE_LIMITED"):
        collect_read_pages(client, store_code="HK2615", contract=contract(), retry_attempts=3)
    assert len(client.calls) == 1


def test_changed_total_and_duplicate_identity_fail_closed():
    from dataclasses import replace

    samples = [
        (
            [{"items": [{"id": 1}], "total": 2}, {"items": [{"id": 2}], "total": 3}],
            "WALMART_PAGE_TOTAL_CHANGED",
        ),
        (
            [{"items": [{"id": 1}], "total": 2}, {"items": [{"id": 1}], "total": 2}],
            "WALMART_PAGE_DUPLICATE_IDENTITY",
        ),
    ]
    for bodies, code in samples:
        with pytest.raises(PaginationRejected, match=code):
            collect_read_pages(
                FakeClient(bodies),
                store_code="HK2615",
                page_size=1,
                contract=replace(contract(), identity_path=("id",), strict_snapshot=True),
            )


def test_inventory_one_use_cursor_failure_restarts_not_replays(monkeypatch):
    from app.integrations.walmart import pagination
    from app.integrations.walmart.operations_catalog import operations_read_registry

    class Client:
        registry = operations_read_registry(approved_keys=frozenset({"inventories_list"}))

        def __init__(self):
            self.calls = []

        def call(self, store_code, operation, **kwargs):
            self.calls.append(dict(kwargs["params"]))
            if len(self.calls) == 1:
                return WalmartResult(200, {"items": [{"id": 1}], "nextCursor": "one"})
            return WalmartResult(503, None)

    client = Client()
    monkeypatch.setattr(pagination.time, "sleep", lambda _: pytest.fail("cursor replay"))
    with pytest.raises(PaginationRejected, match="WALMART_PAGE_REQUEST_FAILED"):
        collect_read_pages(
            client,
            store_code="HK2615",
            contract=PageContract(
                "inventories_list", ("items",), "cursor", next_cursor_path=("nextCursor",)
            ),
            retry_attempts=3,
        )
    assert client.calls == [{"limit": 50}, {"limit": 50, "nextCursor": "one"}]
