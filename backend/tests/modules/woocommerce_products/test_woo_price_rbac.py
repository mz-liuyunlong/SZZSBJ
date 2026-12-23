"""Manual price permission regression; no production DB or external Woo calls."""

from collections.abc import Callable, Iterator
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.main import create_app
from app.modules.iam.permission_catalog_v2 import PERMISSION_KEYS
from app.modules.woocommerce_products import router
from app.modules.woocommerce_products.permissions import CATALOG_VIEW, WooScope, resolve_woo_scope

KEY = "action:products:product-management:recalculate-pricing"
STORE = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
BODY = {"price": "31.99", "expected_price": "53.98", "currency": "USD"}


@pytest.fixture
def client_for(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://synthetic@db.invalid/synthetic")
    get_settings.cache_clear()

    def build(principal: Principal | None) -> TestClient:
        app = create_app()
        app.dependency_overrides[get_optional_principal] = lambda: principal
        app.dependency_overrides[resolve_woo_scope] = lambda: (
            WooScope(None, None)
            if principal and "*" in principal.permissions
            else WooScope(frozenset({UUID(STORE)}), frozenset({f"woo:{STORE}"}))
        )
        return TestClient(app)

    yield build
    get_settings.cache_clear()


def user(*permissions: str) -> Principal:
    return Principal(user_id="26", permissions=frozenset(permissions))


def test_price_reuses_existing_action():
    assert router.PRICE_EDIT_PERMISSION == KEY
    assert KEY in PERMISSION_KEYS


@pytest.mark.parametrize(
    ("principal", "status"),
    [
        (None, 401),
        (user(), 403),
        (user("page:products:product-management:view"), 403),
        (user("action:products:product-management:update-pricing-rules"), 403),
        (user(KEY), 403),
        (user(CATALOG_VIEW, KEY), 200),
        (user("*"), 200),
    ],
)
def test_price_gate(client_for, monkeypatch, principal, status):
    update = MagicMock(return_value={"price": "31.99", "currency": "USD", "changed": True})
    monkeypatch.setattr(router, "update_price", update)
    result = client_for(principal).put(f"/api/woocommerce/products/{STORE}/1197/price", json=BODY)
    assert result.status_code == status
    if status == 200:
        assert update.call_count == 1
        assert update.call_args.kwargs["actor"] == "26"
    else:
        update.assert_not_called()


@pytest.mark.parametrize(
    ("principal", "allowed"),
    [(user(CATALOG_VIEW), False), (user(CATALOG_VIEW, KEY), True), (user("*"), True)],
)
def test_catalog_reports_only_permitted_price_capability(
    client_for, monkeypatch, principal, allowed
):
    monkeypatch.setattr(
        router,
        "read_catalog",
        lambda **kw: {
            "items": [
                {"storeId": store}
                for store in (STORE, OTHER)
                if kw["visible_store_ids"] is None or UUID(store) in kw["visible_store_ids"]
            ]
        },
    )
    expected = [{"storeId": STORE, "canEditPrice": allowed}]
    if "*" in principal.permissions:
        expected.append({"storeId": OTHER, "canEditPrice": allowed})
    assert (
        client_for(principal).get("/api/woocommerce/products").json()["data"]["items"] == expected
    )


def test_price_grant_does_not_unlock_rules_or_publish_records(client_for, monkeypatch):
    save = MagicMock()
    monkeypatch.setattr(router, "save_rules", save)
    client = client_for(user(KEY))
    assert client.put("/api/woocommerce/products/rules", json={}).status_code == 403
    assert client.get("/api/woocommerce/products/publish-records").status_code == 403
    save.assert_not_called()


def test_rejects_catalog_without_page_grant_and_price_outside_store(client_for, monkeypatch):
    read = MagicMock()
    update = MagicMock()
    monkeypatch.setattr(router, "read_catalog", read)
    monkeypatch.setattr(router, "update_price", update)
    assert client_for(user(KEY)).get("/api/woocommerce/products").status_code == 403
    assert (
        client_for(user(CATALOG_VIEW, KEY))
        .put(f"/api/woocommerce/products/{OTHER}/1197/price", json=BODY)
        .status_code
        == 403
    )
    read.assert_not_called()
    update.assert_not_called()
