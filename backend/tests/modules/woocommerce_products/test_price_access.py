"""Price edits follow the existing authenticated Woo catalog page gate."""

from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.api import install_api_foundation
from app.core.auth import Principal, get_optional_principal
from app.modules.woocommerce_products import router as woo_router
from app.modules.woocommerce_products.price_edit import PriceEditRequest

BASE = "/api/woocommerce/products"
STORE = UUID("00000000-0000-4000-8000-000000000001")
PAYLOAD = {"price": "12.00", "expected_price": "10.00", "currency": "USD"}


@pytest.mark.parametrize(
    ("principal", "status"),
    [
        (None, 401),
        (Principal(user_id="101"), 200),
        (Principal(user_id="102", permissions=frozenset({"page:finance:cash-flow:view"})), 200),
        (Principal(user_id="103", permissions=frozenset({"*"})), 200),
    ],
)
def test_price_edit_matches_catalog_access(
    monkeypatch: pytest.MonkeyPatch, principal: Principal | None, status: int
) -> None:
    app = FastAPI()
    install_api_foundation(app)
    app.include_router(woo_router.router)
    app.dependency_overrides[get_optional_principal] = lambda: principal

    read = Mock(return_value={})
    write = Mock(return_value={"price": "12.00", "currency": "USD", "changed": True})
    monkeypatch.setattr(woo_router, "read_catalog", read)
    monkeypatch.setattr(woo_router, "update_price", write)

    with TestClient(app) as client:
        assert client.get(BASE).status_code == status
        response = client.put(f"{BASE}/{STORE}/2940/price", json=PAYLOAD)

    assert response.status_code == status
    if principal is None:
        read.assert_not_called()
        write.assert_not_called()
    else:
        read.assert_called_once()
        write.assert_called_once_with(
            STORE, 2940, PriceEditRequest.model_validate(PAYLOAD), actor=principal.user_id
        )
        assert response.json()["data"]["price"] == "12.00"
