"""HTTP-level tests for GET /pages and GET /metrics (no database access needed)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.main import create_app
from app.modules.notification_rules import metric_registry

BASE = "/api/business-rules/notification-rules"
DIRECTORY = "page:settings:business-config:view"
SOURCE = "page:pmc:purchase-board:view"


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://synthetic@db.invalid/synthetic")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client(principal: Principal | None) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_optional_principal] = lambda: principal
    return TestClient(app, raise_server_exceptions=False)


def test_directory_permission_matrix() -> None:
    none = _client(Principal("u0", frozenset()))
    assert none.get(f"{BASE}/pages").status_code == 403
    assert none.get(f"{BASE}/metrics?page_key=pmc_purchase_board").status_code == 403

    fees = _client(Principal("u3", frozenset({"page:settings:fee-rules:view", SOURCE})))
    assert fees.get(f"{BASE}/pages").status_code == 403
    assert fees.get(f"{BASE}/metrics?page_key=pmc_purchase_board").status_code == 403
    directory_only = _client(Principal("u1", frozenset({DIRECTORY})))
    assert directory_only.get(f"{BASE}/pages").status_code == 200
    assert directory_only.get(f"{BASE}/pages").json()["data"] == []
    metrics = directory_only.get(f"{BASE}/metrics?page_key=pmc_purchase_board")
    assert metrics.status_code == 200
    assert metrics.json()["data"] == []

    both = _client(Principal("u2", frozenset({DIRECTORY, SOURCE})))
    pages = both.get(f"{BASE}/pages").json()["data"]
    assert pages == [
        {
            "page_key": "pmc_purchase_board",
            "label": "采购看板",
            "permission_key": SOURCE,
            "metrics_count": 1,
        }
    ]
    data = both.get(f"{BASE}/metrics?page_key=pmc_purchase_board").json()["data"]
    assert len(data) == 1
    assert data[0]["metric_key"] == "pmc_purchase_board.overdue_purchase_order"
    assert data[0]["event_key"] == "metric_alert"
    assert data[0]["business_timezone"] == "UTC"
    assert data[0]["freshness_max_minutes"] is None
    assert data[0]["scope_fields"] == {
        "store": "store_id",
        "sku": "sku",
        "owner": "owner_uid",
        "item_id": "item_id",
    }
    assert [field["key"] for field in data[0]["condition_fields"]] == [
        "overdue_days",
        "stage_code",
        "wfs_not_ready",
    ]
    assert "hard_admission_fields" not in data[0]

    superadmin = _client(Principal("u3", frozenset({"*"})))
    assert len(superadmin.get(f"{BASE}/pages").json()["data"]) == 1
    assert len(superadmin.get(f"{BASE}/metrics?page_key=pmc_purchase_board").json()["data"]) == 1


def test_unknown_page_and_include_unapproved_do_not_leak() -> None:
    client = _client(Principal("u2", frozenset({DIRECTORY, SOURCE})))
    assert client.get(f"{BASE}/metrics?page_key=unknown").json()["data"] == []
    response = client.get(f"{BASE}/metrics?page_key=pmc_purchase_board&include_unapproved=1")
    assert [item["metric_key"] for item in response.json()["data"]] == [
        "pmc_purchase_board.overdue_purchase_order"
    ]


def test_zero_approved_catalog_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metric_registry, "_APPROVED_METRICS", ())
    client = _client(Principal("u3", frozenset({"*"})))
    assert client.get(f"{BASE}/pages").json()["data"] == []
    assert client.get(f"{BASE}/metrics?page_key=pmc_purchase_board").json()["data"] == []


def test_fields_do_not_add_metric_alert_and_openapi_lists_catalog_routes() -> None:
    app = create_app()
    schema = app.openapi()
    paths = schema["paths"]
    assert f"{BASE}/pages" in paths
    assert f"{BASE}/metrics" in paths
    middle = _client(Principal("u3", frozenset({"*"})))
    fields = middle.get(f"{BASE}/fields").json()["data"]
    assert "metric_alert" not in fields
    assert "overdue_days" in fields["purchase_alert"]
