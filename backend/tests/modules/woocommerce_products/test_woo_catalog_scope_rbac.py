"""Synthetic scope tests for WooCommerce catalog, links and export paths.

No database or external WooCommerce calls. FastAPI dependencies are overridden
and SQL is compiled/captured in memory.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.main import create_app
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.woocommerce_products import permissions, router
from app.modules.woocommerce_products.permissions import (
    CATALOG_VIEW,
    WooScope,
    resolve_woo_scope,
)
from app.modules.woocommerce_products.service import ListingLookup, read_listing_links

STORE = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
LISTING_VIEW = "page:products:listing-management:view"
PERFORMANCE_VIEW = "page:products:new-product-analysis:view"
TASK_CENTER_VIEW = "page:data-center:task-center:view"


def user(*permissions: str) -> Principal:
    return Principal(user_id="26", permissions=frozenset(permissions))


@pytest.fixture
def scoped_client_for(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://synthetic@db.invalid/synthetic")
    get_settings.cache_clear()

    def build(principal: Principal | None, scope: WooScope) -> TestClient:
        app = create_app()
        app.dependency_overrides[get_optional_principal] = lambda: principal
        app.dependency_overrides[resolve_woo_scope] = lambda: scope
        return TestClient(app)

    yield build
    get_settings.cache_clear()


STORE_UUID = UUID(STORE)
_DEFAULT_STORES = (STORE_UUID,)
_DEFAULT_ACCOUNTS = ("walmart:a", f"woo:{STORE}")


def _scope(stores=_DEFAULT_STORES, accounts=_DEFAULT_ACCOUNTS) -> WooScope:
    return WooScope(frozenset(stores), frozenset(accounts))


def test_resolve_woo_scope_accepts_only_valid_woo_store_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accounts = frozenset({f"woo:{STORE}", "walmart:acct", "woo:not-a-uuid", "woo:"})
    monkeypatch.setattr(
        permissions, "require_source_account_scope", lambda *args, **kwargs: accounts
    )
    scope = resolve_woo_scope(user(CATALOG_VIEW), None, None)
    assert scope.stores == frozenset({UUID(STORE)})
    assert scope.accounts == accounts


def test_resolve_woo_scope_wildcard_is_unrestricted() -> None:
    scope = resolve_woo_scope(user("*"), None, None)
    assert scope.stores is None and scope.accounts is None


def test_revoking_last_source_account_scope_denies_woo_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = MagicMock(spec=Session)
    monkeypatch.setattr(
        IntegrationSyncRepository,
        "list_configured_source_account_refs",
        lambda _repository: frozenset({f"woo:{STORE}"}),
    )
    monkeypatch.setattr(RbacRepository, "resolve_user_data_scope", lambda _repo, **kw: set())
    with pytest.raises(ApiError) as exc_info:
        resolve_woo_scope(user(CATALOG_VIEW), None, session)
    assert exc_info.value.status_code == 403


def test_woo_scope_denies_out_of_scope_and_empty_scope() -> None:
    scoped = _scope()
    scoped.require_store(UUID(STORE))
    with pytest.raises(ApiError) as exc_info:
        scoped.require_store(UUID(OTHER))
    assert exc_info.value.status_code == 403
    with pytest.raises(ApiError):
        WooScope(frozenset(), frozenset()).require_store(UUID(STORE))
    WooScope(None, None).require_store(UUID(OTHER))


def test_description_requires_catalog_page_and_store_scope(
    scoped_client_for: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    read = MagicMock(return_value={"points": [], "shortDescription": "", "longDescription": ""})
    monkeypatch.setattr(router, "read_product_description", read)
    path = f"/api/woocommerce/products/description/{STORE}/1"
    ok = scoped_client_for(user(CATALOG_VIEW), _scope()).get(path)
    assert ok.status_code == 200 and read.call_count == 1
    assert (
        scoped_client_for(user(CATALOG_VIEW), _scope())
        .get(f"/api/woocommerce/products/description/{OTHER}/1")
        .status_code
        == 403
    )
    assert scoped_client_for(user(), _scope()).get(path).status_code == 403
    assert (
        scoped_client_for(user(CATALOG_VIEW), WooScope(frozenset(), frozenset()))
        .get(path)
        .status_code
        == 403
    )
    assert read.call_count == 1


def test_listing_links_filters_identities_and_store_scope(
    scoped_client_for: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake(payload: ListingLookup, *, visible_store_ids):
        seen["accounts"] = [item.source_account_ref for item in payload.identities]
        seen["stores"] = visible_store_ids
        return []

    monkeypatch.setattr(router, "read_listing_links", fake)
    body = {
        "identities": [
            {"source_account_ref": "walmart:a", "store_id": "1", "item_id": "2"},
            {"source_account_ref": "walmart:b", "store_id": "1", "item_id": "2"},
            {"source_account_ref": f"woo:{STORE}", "store_id": "1", "item_id": "2"},
        ]
    }
    client = scoped_client_for(user(LISTING_VIEW), _scope())
    assert client.post("/api/woocommerce/products/listing-links", json=body).status_code == 200
    assert seen["accounts"] == ["walmart:a", f"woo:{STORE}"]
    assert seen["stores"] == frozenset({UUID(STORE)})
    assert (
        scoped_client_for(user(CATALOG_VIEW), _scope())
        .post("/api/woocommerce/products/listing-links", json=body)
        .status_code
        == 403
    )


def test_sync_stores_requires_task_center_page_and_uses_store_scope(
    scoped_client_for: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake(visible_store_ids=None):
        seen["stores"] = visible_store_ids
        return []

    monkeypatch.setattr(router, "read_sync_stores", fake)
    assert (
        scoped_client_for(user(CATALOG_VIEW), _scope())
        .get("/api/woocommerce/products/sync-stores")
        .status_code
        == 403
    )
    assert (
        scoped_client_for(user(TASK_CENTER_VIEW), _scope())
        .get("/api/woocommerce/products/sync-stores")
        .status_code
        == 200
    )
    assert seen["stores"] == frozenset({UUID(STORE)})


def test_rules_and_publish_records_are_super_admin_only(
    scoped_client_for: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.woocommerce_products import auto_publish_repository

    monkeypatch.setattr(router, "read_rules", lambda: {"rules": {}})
    monkeypatch.setattr(
        auto_publish_repository, "read_records", lambda page, page_size: {"total": 0, "items": []}
    )
    client = scoped_client_for(user(CATALOG_VIEW), _scope())
    assert client.get("/api/woocommerce/products/rules").status_code == 403
    assert client.get("/api/woocommerce/products/publish-records").status_code == 403
    super_client = scoped_client_for(user("*"), WooScope(None, None))
    assert super_client.get("/api/woocommerce/products/rules").status_code == 200
    assert super_client.get("/api/woocommerce/products/publish-records").status_code == 200


def test_read_listing_links_returns_nothing_for_empty_store_scope() -> None:
    assert read_listing_links(ListingLookup(identities=[]), visible_store_ids=frozenset()) == []


def test_new_products_export_passes_woo_store_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.product_report_exports import export_router

    captured: dict[str, object] = {}

    def fake_download(report, request, payload, db, principal, accounts, fetch):
        captured["fetch"] = fetch
        return "ok"

    def fake_rows(report, db, source, accounts, query, selected, *, woo_store_ids=frozenset()):
        captured["woo_store_ids"] = woo_store_ids
        return []

    monkeypatch.setattr(export_router, "download", fake_download)
    monkeypatch.setattr(export_router, "new_product_rows", fake_rows)

    def call(scope: WooScope):
        result = export_router.new_products(
            report="performance",
            request=None,
            payload=None,
            db=None,
            source=None,
            principal=user(LISTING_VIEW),
            accounts=frozenset({"walmart:a"}),
            woo_scope=scope,
        )
        assert result == "ok"
        captured["fetch"](None, set())
        return captured["woo_store_ids"]

    assert call(_scope()) == frozenset({UUID(STORE)})
    assert call(WooScope(None, None)) is None


class _CaptureSession:
    def __init__(self, statements: list[str] | None = None) -> None:
        self.statements = statements if statements is not None else []

    def execute(self, statement, params=None):
        self.statements.append(
            str(
                statement.compile(
                    dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
                )
            )
        )
        return []


def test_lookup_listing_links_sql_filters_visible_store() -> None:
    from app.modules.woocommerce_products.service import ListingIdentity, lookup_listing_links

    session = _CaptureSession()
    identity = ListingIdentity(source_account_ref="walmart:a", store_id="1", item_id="2")
    visible = frozenset({UUID(STORE)})
    assert lookup_listing_links(session, [identity], visible_store_ids=visible) == []
    assert len(session.statements) == 1
    sql = session.statements[0]
    assert "sys_woocommerce_stores.id IN" in sql
    assert STORE in sql


def test_read_catalog_counts_and_facets_are_store_scoped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.woocommerce_products import service

    store_id = UUID(STORE)
    now = datetime(2026, 12, 18, tzinfo=UTC)
    row = {
        "id": "1",
        "store_id": store_id,
        "woo_product_id": 1,
        "name": "Sample",
        "sku": "",
        "brands": [],
        "image_urls": [],
        "short_description": "",
        "description": "",
        "manage_stock": False,
        "stock_status": "instock",
        "stock_quantity": None,
        "price": Decimal("1.00"),
        "currency_code": "USD",
        "source_created_at": now,
        "published_at": None,
        "publish_status": "publish",
        "permalink": "",
        "last_synced_at": now,
        "store_name": "Store A",
    }

    class _Result:
        def __init__(self, rows=None, scalar=None):
            self._rows = rows if rows is not None else []
            self._scalar = scalar

        def all(self):
            return self._rows

        def mappings(self):
            return self

        def scalar_one(self):
            return self._scalar

        def __iter__(self):
            return iter(self._rows)

    class _FakeSession:
        def __init__(self):
            self.statements = []
            self._queue = iter(
                [
                    _Result(rows=[("publish", 1)]),
                    _Result(scalar=1),
                    _Result(rows=[row]),
                    _Result(rows=[]),
                    _Result(rows=[SimpleNamespace(id=store_id, name="Store A")]),
                ]
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, params=None):
            self.statements.append(statement)
            if "SET TRANSACTION" in str(statement):
                return _Result()
            return next(self._queue)

        def scalars(self, statement):
            self.statements.append(statement)
            return []

    fake = _FakeSession()
    monkeypatch.setattr(service, "get_session_factory", lambda: lambda: fake)
    data = service.read_catalog(page=1, page_size=50, visible_store_ids=frozenset({store_id}))
    assert data["total"] == 1 and data["items"][0]["storeId"] == STORE
    sql = [
        str(s.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for s in fake.statements
        if "SET TRANSACTION" not in str(s)
    ]
    joined = "\n".join(sql)
    assert "store_id IN" in joined
    assert joined.count("store_id IN") >= 3
    assert STORE in joined
