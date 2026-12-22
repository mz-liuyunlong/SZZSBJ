import inspect
import logging
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.schemas import (
    InterfaceListData,
    RawRequestMetadataListData,
    RawRequestMetadataRead,
    RequestKind,
)
from app.modules.integration_sync.service import IntegrationSyncService
from app.modules.integration_sync.tasks import TaskDispatchError, execute_sync_run, scheduler_tick
from app.modules.products.dependencies import get_product_scope_provider
from app.modules.sku_detail.models import (
    LingxingSkuIdentity,
    LingxingSkuProductInfoCurrent,
    LingxingSkuProductInfoSnapshot,
    SkuBaseProfileCurrent,
)
from app.modules.sku_detail.repository import SkuDetailRepository

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SKU_ID = UUID("00000000-0000-0000-0000-000000000001")
ALL_PERMISSIONS = frozenset(
    {
        "page:data-center:task-center:view",
        "action:data-center:task-center:configure",
        "action:data-center:task-center:execute",
        "page:products:product-management:view",
        "action:products:product-management:view-sync-history",
        "action:products:product-management:view-raw-lineage",
        "field:products:product-management:purchase-cost",
        "action:products:product-management:view-operation-logs",
    }
)


def _app(*permissions: str, scope: bool = True) -> FastAPI:
    app = create_app()
    principal = Principal(
        user_id="synthetic-user",
        permissions=frozenset(permissions) if permissions else ALL_PERMISSIONS,
    )
    app.dependency_overrides[get_optional_principal] = lambda: principal
    if scope:
        app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"default"})
    app.dependency_overrides[get_product_scope_provider] = lambda: (
        lambda _principal, _resource: True
    )
    app.dependency_overrides[get_db_session] = lambda: MagicMock(spec=Session)
    return app


def test_openapi_has_exact_approved_routes() -> None:
    paths = set(create_app().openapi()["paths"])
    expected = {
        "/api/integrations/interfaces",
        "/api/integrations/sync-configs",
        "/api/integrations/sync-configs/{config_id}",
        "/api/integrations/sync-configs/{config_id}/run",
        "/api/integrations/sync-runs/{run_id}/retry",
        "/api/integrations/sync-configs/{config_id}/backfill",
        "/api/integrations/sync-runs",
        "/api/integrations/sync-runs/{run_id}",
        "/api/integrations/sync-runs/{run_id}/work-items",
        "/api/integrations/sync-runs/{run_id}/raw-request-refs",
        "/api/products/skus",
        "/api/products/skus/{sku_id}/detail",
        "/api/products/skus/{sku_id}/sync-history",
        "/api/products/skus/{sku_id}/raw-lineage",
        "/api/products/skus/{sku_id}/platform-listings",
        "/api/products/skus/{sku_id}/cost-history",
        "/api/products/skus/{sku_id}/operation-logs",
    }
    assert expected <= paths
    assert not any(path.startswith("/api/v1/integrations") for path in paths)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/integrations/interfaces", None),
        ("GET", "/api/integrations/sync-configs", None),
        ("PATCH", f"/api/integrations/sync-configs/{SKU_ID}", {"is_enabled": False}),
        ("POST", f"/api/integrations/sync-configs/{SKU_ID}/run", {"reason": "test"}),
        ("POST", f"/api/integrations/sync-runs/{SKU_ID}/retry", {"reason": "test"}),
        (
            "POST",
            f"/api/integrations/sync-configs/{SKU_ID}/backfill",
            {
                "reason": "test",
                "window_start": "2026-01-01T00:00:00Z",
                "window_end": "2026-01-02T00:00:00Z",
            },
        ),
        ("GET", "/api/integrations/sync-runs", None),
        ("GET", f"/api/integrations/sync-runs/{SKU_ID}", None),
        ("GET", f"/api/integrations/sync-runs/{SKU_ID}/work-items", None),
        ("GET", f"/api/integrations/sync-runs/{SKU_ID}/raw-request-refs", None),
        ("GET", "/api/products/skus", None),
        ("GET", f"/api/products/skus/{SKU_ID}/detail", None),
        ("GET", f"/api/products/skus/{SKU_ID}/sync-history", None),
        ("GET", f"/api/products/skus/{SKU_ID}/raw-lineage", None),
        ("GET", f"/api/products/skus/{SKU_ID}/platform-listings", None),
        ("GET", f"/api/products/skus/{SKU_ID}/cost-history", None),
        ("GET", f"/api/products/skus/{SKU_ID}/operation-logs", None),
    ],
)
def test_every_route_fails_without_required_permission(
    method: str, path: str, body: object
) -> None:
    response = TestClient(_app("unrelated:permission")).request(method, path, json=body)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_account_scoped_route_fails_closed_without_scope_provider() -> None:
    response = TestClient(_app(scope=False)).get("/api/integrations/sync-configs")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "DATA_SCOPE_DENIED"


def test_interface_catalog_is_global_but_still_permission_protected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        IntegrationSyncService,
        "list_interfaces",
        lambda self, query: (InterfaceListData(items=[]), 0),
    )
    response = TestClient(_app("page:data-center:task-center:view", scope=False)).get(
        "/api/integrations/interfaces"
    )
    assert response.status_code == 200
    assert response.json()["meta"]["source"] == "new_system_postgresql"


def test_raw_metadata_response_excludes_payload_and_archive_uri(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = RawRequestMetadataRead(
        id=SKU_ID,
        run_id=SKU_ID,
        work_item_id=SKU_ID,
        raw_blob_id=SKU_ID,
        request_kind=RequestKind.OFFSET_PAGE,
        attempt_no=1,
        request_safe_params={"offset": 0, "length": 1},
        http_status=200,
        provider_code="200",
        is_success=True,
        response_count=1,
        response_hash="0" * 64,
        payload_bytes=10,
        storage_mode="database",
        archive_present=False,
        requested_at=NOW,
        received_at=NOW,
    )
    monkeypatch.setattr(
        IntegrationSyncService,
        "list_raw_request_refs",
        lambda self, run_id, page, page_size, account_refs: (
            RawRequestMetadataListData(items=[item]),
            1,
        ),
    )
    response = TestClient(_app()).get(f"/api/integrations/sync-runs/{SKU_ID}/raw-request-refs")
    assert response.status_code == 200
    assert "payload_json" not in response.text
    assert "archive_uri" not in response.text
    assert response.json()["meta"]["freshness_at"] == "2026-01-01T00:00:00Z"


def test_detail_and_history_apply_separate_cost_permissions(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app.audit.sku_detail")

    values = {
        "source_observed_at": NOW,
        "purchase_cost_cny": Decimal("1.0000"),
        "purchase_cost_currency_code": "CNY",
        "customs_declared_unit_price": Decimal("2.0000"),
        "customs_declared_currency": "USD",
        "us_first_leg_cost": Decimal("3.0000"),
        "us_first_leg_currency": "USD",
    }
    identity = LingxingSkuIdentity(
        id=SKU_ID,
        provider="lingxing",
        source_account_ref="default",
        lingxing_sku_id="fixture",
        mapping_status="unmapped",
        is_active=True,
        first_seen_at=NOW,
        last_seen_at=NOW,
    )
    current = LingxingSkuProductInfoCurrent(source_snapshot_id=SKU_ID, **values)
    snapshot = LingxingSkuProductInfoSnapshot(id=SKU_ID, source_run_id=SKU_ID, **values)
    profile = SkuBaseProfileCurrent(
        unit_first_leg_cost=Decimal("4.0000"),
        unit_first_leg_currency="USD",
        has_customs_info=True,
        has_package_info=False,
        has_logistics_info=True,
        missing_fields_json=[],
        data_quality_score=Decimal("80"),
        calculated_at=NOW,
    )
    monkeypatch.setattr(
        SkuDetailRepository,
        "get_projection",
        lambda _, sku_id, accounts: (
            (identity, current, profile) if sku_id == SKU_ID and "default" in accounts else None
        ),
    )
    monkeypatch.setattr(SkuDetailRepository, "list_images", lambda *_: [])
    monkeypatch.setattr(SkuDetailRepository, "list_tags", lambda *_: [])
    monkeypatch.setattr(SkuDetailRepository, "list_cost_history", lambda *_, **kw: ([snapshot], 1))

    base = f"/api/products/skus/{SKU_ID}"
    for keys, purchase, logistics in (
        ((), False, False),
        (("products:cost:read",), False, False),
        (("field:products:product-management:purchase-cost",), True, False),
        (("field:products:product-management:logistics-cost",), False, True),
        (("*",), True, True),
    ):
        client = TestClient(_app("page:products:product-management:view", *keys))
        result = client.get(f"{base}/detail")
        assert result.status_code == 200
        detail = result.json()["data"]
        history = client.get(f"{base}/cost-history")
        assert detail["profile"]["unit_first_leg_cost"] == ("4.0000" if logistics else None)
        if not (purchase or logistics):
            assert detail["costs"] is None
            assert history.status_code == 403
            continue
        assert history.status_code == 200
        for costs in (detail["costs"], history.json()["data"]["items"][0]):
            assert costs["purchase_cost_cny"] == ("1.0000" if purchase else None)
            assert costs["customs_declared_unit_price"] == ("2.0000" if purchase else None)
            assert costs["us_first_leg_cost"] == ("3.0000" if logistics else None)
            assert costs["us_first_leg_currency"] == ("USD" if logistics else None)
        assert client.get(f"/api/products/skus/{UUID(int=2)}/cost-history").status_code == 404

    assert "access_type=detail" in caplog.text
    assert "access_type=history" in caplog.text
    assert "1.0000" not in caplog.text


def test_celery_task_contract_accepts_only_run_id_and_no_payload() -> None:
    assert list(inspect.signature(execute_sync_run.run).parameters) == ["run_id"]
    assert list(inspect.signature(scheduler_tick.run).parameters) == []
    source = inspect.getsource(execute_sync_run.run)
    assert "payload" not in source
    assert "token" not in source.casefold()


def test_trigger_dispatch_failure_returns_safe_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.integration_sync.schemas import RunStatus, SyncRunCreated, TriggerType

    def queued_run(self, config_id, payload, **kwargs) -> SyncRunCreated:
        assert kwargs["require_wfs_selection"] is True
        return SyncRunCreated(
            run_id=SKU_ID,
            trigger_type=TriggerType.MANUAL,
            status=RunStatus.QUEUED,
        )

    monkeypatch.setattr(IntegrationSyncService, "create_manual_run", queued_run)

    def unavailable(run_id: UUID) -> None:
        del run_id
        raise TaskDispatchError("safe")

    monkeypatch.setattr(
        "app.modules.integration_sync.router.dispatch_sync_run",
        unavailable,
    )
    response = TestClient(_app("action:data-center:task-center:execute")).post(
        f"/api/integrations/sync-configs/{SKU_ID}/run",
        json={"reason": "synthetic"},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "TASK_DISPATCH_UNAVAILABLE"
    assert "safe" not in response.text


def test_sync_config_list_does_not_receive_run_only_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def scoped_configs(self: IntegrationSyncRepository, **kwargs: object) -> tuple[list, int]:
        captured.update(kwargs)
        return [], 0

    monkeypatch.setattr(IntegrationSyncRepository, "list_configs", scoped_configs)
    response = TestClient(_app()).get("/api/integrations/sync-configs")
    assert response.status_code == 200
    assert response.json()["data"]["items"] == []
    assert captured["account_refs"] == frozenset({"default"})
    assert "include_product_detail" not in captured
    assert "source_account_ref" not in captured


def test_sync_run_list_forwards_account_scope_and_product_detail_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def scoped_runs(self: IntegrationSyncRepository, **kwargs: object) -> tuple[list, int]:
        captured.update(kwargs)
        return [], 0

    monkeypatch.setattr(IntegrationSyncRepository, "list_runs", scoped_runs)
    response = TestClient(_app()).get(
        "/api/integrations/sync-runs",
        params={
            "source_account_ref": "default",
            "include_product_detail": "true",
            "interface_key": "productList",
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["items"] == []
    assert captured["account_refs"] == frozenset({"default"})
    assert captured["source_account_ref"] == "default"
    assert captured["include_product_detail"] is True
    assert captured["interface_key"] == "productList"
