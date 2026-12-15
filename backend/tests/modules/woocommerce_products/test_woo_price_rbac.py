"""Authorization regression: no production DB, credentials or remote Woo calls."""

from collections.abc import Callable, Iterator
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.main import create_app
from app.modules.iam.permission_catalog_v2 import PERMISSION_KEYS
from app.modules.woocommerce_products import price_permissions, router

KEY = price_permissions.PRICE_EDIT_PERMISSION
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
        return TestClient(app)

    yield build
    get_settings.cache_clear()


@pytest.fixture
def grant(monkeypatch):
    repo = MagicMock()
    monkeypatch.setattr(price_permissions, "get_session_factory", lambda: MagicMock())
    monkeypatch.setattr(price_permissions, "RbacRepository", lambda session: repo)
    return repo.resolve_user_data_scope


def user(*permissions: str) -> Principal:
    return Principal(user_id="26", permissions=frozenset(permissions))


def test_price_action_is_registered():
    assert KEY in PERMISSION_KEYS


@pytest.mark.parametrize(
    ("principal", "stores", "status"),
    [
        (None, {STORE}, 401),
        (user("page:products:product-management:view"), {STORE}, 403),
        (user(KEY), set(), 403),
        (user(KEY), {OTHER}, 403),
        (user(KEY), {STORE}, 200),
        (user(KEY), {"*"}, 200),
        (user("*"), set(), 200),
    ],
)
def test_price_gate(client_for, grant, monkeypatch, principal, stores, status):
    grant.return_value = stores
    update = MagicMock(return_value={"price": "31.99", "currency": "USD", "changed": True})
    monkeypatch.setattr(router, "update_price", update)
    result = client_for(principal).put(f"/api/woocommerce/products/{STORE}/1197/price", json=BODY)
    assert result.status_code == status
    if status == 200:
        assert update.call_count == 1
        assert update.call_args.kwargs["actor"] == "26"
    else:
        update.assert_not_called()


def test_catalog_keeps_existing_reads_and_only_marks_authorized_rows(
    client_for, grant, monkeypatch
):
    grant.return_value = {STORE}
    monkeypatch.setattr(
        router,
        "read_catalog",
        lambda **kw: {
            "items": [{"storeId": STORE}, {"storeId": OTHER}],
            "total": 2,
        },
    )
    assert client_for(user()).get("/api/woocommerce/products").json()["data"]["items"] == [
        {"storeId": STORE, "canEditPrice": False},
        {"storeId": OTHER, "canEditPrice": False},
    ]
    assert client_for(user(KEY)).get("/api/woocommerce/products").json()["data"]["items"] == [
        {"storeId": STORE, "canEditPrice": True},
        {"storeId": OTHER, "canEditPrice": False},
    ]
    grant.assert_called_once_with(user_id=26, scope_type="store")


def test_price_grant_does_not_unlock_rules_or_publish_records(
    client_for, grant, monkeypatch
):
    grant.return_value = {STORE}
    save = MagicMock()
    monkeypatch.setattr(router, "save_rules", save)
    client = client_for(user(KEY))
    assert client.put("/api/woocommerce/products/rules", json={}).status_code == 403
    assert client.get("/api/woocommerce/products/publish-records").status_code == 403
    save.assert_not_called()
