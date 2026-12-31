"""Offline tests of store mapping, approval and bounded pagination."""

import json

import pytest

from app.core.api import ApiError
from app.integrations.walmart.client import WalmartResult
from app.modules.walmart_scf import paging, unified


class Gateway:
    def __init__(self, payloads=None):
        self.calls = []
        self.payloads = list(payloads or [{"inventory": []}])

    def call(self, store_code, operation, *, params=None, actor=None):
        self.calls.append((store_code, operation, params))
        return WalmartResult(200, self.payloads.pop(0))


def setup(monkeypatch):
    monkeypatch.setenv("SZZSBJ_WALMART_AUTO_APPROVAL_STORES", "HK0002,HK0003")
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_READ_ENABLED", "1")
    monkeypatch.setenv(
        "SZZSBJ_WALMART_SCF_STORE_ID_MAP",
        json.dumps({"store-a": "HK0003", "store-b": "HK0002"}),
    )
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_APPROVED_READ_KEYS", "wfs_inventory")


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("SZZSBJ_WALMART_SCF_READ_ENABLED", raising=False)
    with pytest.raises(ApiError, match="WALMART_SCF_READ_DISABLED"):
        unified.approved_read(
            source_account_ref="account-a",
            store_id="store-a",
            verified_store_scope=frozenset({"store-a"}),
            verified_source_account_scope=frozenset({"account-a"}),
            operation="wfs_inventory",
        )


def test_account_mapping_and_scope(monkeypatch):
    setup(monkeypatch)
    client = Gateway()
    unified.approved_read(
        source_account_ref="account-a",
        store_id="store-a",
        verified_store_scope=frozenset({"store-a"}),
        verified_source_account_scope=frozenset({"account-a"}),
        operation="wfs_inventory",
        params={"limit": 1},
        gateway=client,
        actor=unified.Actor.system(
            "test",
            operations=frozenset({"wfs_inventory"}),
            store_codes=frozenset({"HK0003", "HK0002"}),
        ),
    )
    assert client.calls == [("HK0003", "wfs_inventory", {"limit": 1})]
    with pytest.raises(ApiError, match="DATA_SCOPE_DENIED"):
        unified.approved_read(
            source_account_ref="account-b",
            store_id="store-b",
            verified_store_scope=frozenset({"store-b"}),
            verified_source_account_scope=frozenset({"account-a"}),
            operation="wfs_inventory",
            gateway=client,
            actor=unified.Actor.system(
                "test",
                operations=frozenset({"wfs_inventory"}),
                store_codes=frozenset({"HK0003", "HK0002"}),
            ),
        )
    assert len(client.calls) == 1


def test_operation_denied(monkeypatch):
    setup(monkeypatch)
    client = Gateway()
    with pytest.raises(ApiError, match="WALMART_OPERATION_NOT_APPROVED"):
        unified.approved_read(
            source_account_ref="account-a",
            store_id="store-a",
            verified_store_scope=frozenset({"store-a"}),
            verified_source_account_scope=frozenset({"account-a"}),
            operation="orders_list",
            gateway=client,
            actor=unified.Actor.system(
                "test",
                operations=frozenset({"wfs_inventory"}),
                store_codes=frozenset({"HK0003", "HK0002"}),
            ),
        )
    assert not client.calls


def test_secret_response_blocked(monkeypatch):
    setup(monkeypatch)
    client = Gateway([{"client_secret": "dummy"}])
    with pytest.raises(ApiError, match="WALMART_SCF_READ_UNAVAILABLE"):
        unified.approved_read(
            source_account_ref="account-a",
            store_id="store-a",
            verified_store_scope=frozenset({"store-a"}),
            verified_source_account_scope=frozenset({"account-a"}),
            operation="wfs_inventory",
            gateway=client,
            actor=unified.Actor.system(
                "test",
                operations=frozenset({"wfs_inventory"}),
                store_codes=frozenset({"HK0003", "HK0002"}),
            ),
        )


def test_offset_paging(monkeypatch):
    setup(monkeypatch)
    client = Gateway([{"inventory": [{"id": "1"}, {"id": "2"}]}, {"inventory": [{"id": "3"}]}])
    records = paging.collect_offset_pages(
        source_account_ref="account-a",
        store_id="store-a",
        verified_store_scope=frozenset({"store-a"}),
        verified_source_account_scope=frozenset({"account-a"}),
        operation="wfs_inventory",
        items_path=("inventory",),
        page_size=2,
        gateway=client,
        actor=unified.Actor.system(
            "test",
            operations=frozenset({"wfs_inventory"}),
            store_codes=frozenset({"HK0003", "HK0002"}),
        ),
    )
    assert len(records) == 3
    assert [x[2] for x in client.calls] == [
        {"limit": 2, "offset": 0},
        {"limit": 2, "offset": 2},
    ]


def test_no_partial_pages(monkeypatch):
    setup(monkeypatch)
    client = Gateway([{"inventory": [{"id": "1"}, {"id": "2"}]}])
    with pytest.raises(ApiError, match="WALMART_PAGE_LIMIT_REACHED"):
        paging.collect_offset_pages(
            source_account_ref="account-a",
            store_id="store-a",
            verified_store_scope=frozenset({"store-a"}),
            verified_source_account_scope=frozenset({"account-a"}),
            operation="wfs_inventory",
            items_path=("inventory",),
            page_size=2,
            max_pages=1,
            gateway=client,
            actor=unified.Actor.system(
                "test",
                operations=frozenset({"wfs_inventory"}),
                store_codes=frozenset({"HK0003", "HK0002"}),
            ),
        )


def test_cursor_paging(monkeypatch):
    setup(monkeypatch)
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_APPROVED_READ_KEYS", "orders_list")
    client = Gateway(
        [
            {"rows": [{"id": "1"}], "next": "cursor-1"},
            {"rows": [{"id": "2"}], "next": None},
        ]
    )
    rows = paging.collect_cursor_pages(
        source_account_ref="account-a",
        store_id="store-a",
        verified_store_scope=frozenset({"store-a"}),
        verified_source_account_scope=frozenset({"account-a"}),
        operation="orders_list",
        items_path=("rows",),
        cursor_path=("next",),
        cursor_field="nextCursor",
        params={"createdStartDate": "2026-10-01"},
        page_size=2,
        gateway=client,
        actor=unified.Actor.system(
            "test",
            operations=frozenset({"wfs_inventory"}),
            store_codes=frozenset({"HK0003", "HK0002"}),
        ),
    )
    assert len(rows) == 2
    assert client.calls[1][2]["nextCursor"] == "cursor-1"


def test_cursor_loop_fails_closed(monkeypatch):
    setup(monkeypatch)
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_APPROVED_READ_KEYS", "orders_list")
    client = Gateway(
        [
            {"rows": [{"id": "1"}], "next": "same"},
            {"rows": [{"id": "2"}], "next": "same"},
        ]
    )
    with pytest.raises(ApiError, match="WALMART_PAGE_CURSOR_INVALID"):
        paging.collect_cursor_pages(
            source_account_ref="account-a",
            store_id="store-a",
            verified_store_scope=frozenset({"store-a"}),
            verified_source_account_scope=frozenset({"account-a"}),
            operation="orders_list",
            items_path=("rows",),
            cursor_path=("next",),
            cursor_field="nextCursor",
            params={"createdStartDate": "2026-10-01"},
            gateway=client,
            actor=unified.Actor.system(
                "test",
                operations=frozenset({"wfs_inventory"}),
                store_codes=frozenset({"HK0003", "HK0002"}),
            ),
        )


def test_protected_read_uses_verified_actor_without_legacy_fallback(monkeypatch):
    from app.db import session as db_session
    from app.integrations.walmart.gateway import Actor
    from app.modules.walmart_scf import persistence

    setup(monkeypatch)
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.setattr(db_session, "get_session_factory", lambda: object())
    calls = []

    class ProtectedGateway:
        def call(self, store_code, operation, *, params, actor):
            calls.append((store_code, operation, params, actor))
            return WalmartResult(200, {"inventory": []})

    monkeypatch.setattr(persistence, "build_production_gateway", lambda factory: ProtectedGateway())
    kwargs = {
        "source_account_ref": "account-a",
        "store_id": "store-a",
        "verified_store_scope": frozenset({"store-a"}),
        "verified_source_account_scope": frozenset({"account-a"}),
        "operation": "wfs_inventory",
        "params": {"limit": 1},
    }
    with pytest.raises(ApiError, match="WALMART_SCF_READ_UNAVAILABLE"):
        unified.approved_read(**kwargs)
    assert not calls
    actor = Actor.system("inventory-test", operations={"wfs_inventory"}, store_codes={"HK0003"})
    result = unified.approved_read(**kwargs, actor=actor)
    assert result.ok
    assert calls == [("HK0003", "wfs_inventory", {"limit": 1}, actor)]


def test_protected_reviewed_post_requires_grant_and_valid_body(monkeypatch):
    from app.db import session as db_session
    from app.integrations.walmart.gateway import Actor
    from app.modules.walmart_scf import persistence

    setup(monkeypatch)
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_APPROVED_READ_KEYS", "review_accelerator_items")
    monkeypatch.setattr(db_session, "get_session_factory", lambda: object())
    calls = []

    class ProtectedGateway:
        def call(self, store_code, operation, **kwargs):
            calls.append((store_code, operation, kwargs))
            return WalmartResult(200, {"items": []})

    monkeypatch.setattr(persistence, "build_production_gateway", lambda factory: ProtectedGateway())
    operation = "review_accelerator_items"
    actor = Actor.system("review-read-test", operations={operation}, store_codes={"HK0003"})
    kwargs = {
        "source_account_ref": "account-a",
        "store_id": "store-a",
        "verified_store_scope": frozenset({"store-a"}),
        "verified_source_account_scope": frozenset({"account-a"}),
        "operation": operation,
        "params": {"scrollId": "*"},
        "body": {"filter": {"itemStatus": "ENROLLED", "dateRange": "7DAYS"}},
        "actor": actor,
    }
    with pytest.raises(ApiError):
        unified.approved_read(**kwargs)
    grant = {"approval_ref": "review-job:1", "idempotency_key": "review-job:1:page:1"}
    with pytest.raises(ApiError):
        unified.approved_read(**{**kwargs, "body": {"invalid": True}}, **grant)
    assert not calls
    result = unified.approved_read(**kwargs, **grant)
    assert result.ok
    assert calls == [
        (
            "HK0003",
            operation,
            {"params": kwargs["params"], "body": kwargs["body"], "actor": actor, **grant},
        )
    ]
