from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.data_pages.schemas import (
    OrderProfitItemRead,
    OrderProfitListData,
    OrderProfitTrendData,
    OrderProfitTrendPointRead,
)
from app.modules.data_pages.service import OrderProfitService
from app.modules.integration_sync.dependencies import require_source_account_scope

ALL_PERMISSIONS = frozenset(
    {
        "page:sales:order-profit:view",
        "field:sales:order-profit:gross-profit",
        "field:sales:order-profit:profit-margin",
    }
)
NOW = datetime(2026, 9, 17, 8, 0, tzinfo=UTC)


def _app(*permissions: str) -> FastAPI:
    application = create_app()
    application.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="synthetic-user",
        permissions=frozenset(permissions) if permissions else ALL_PERMISSIONS,
    )
    application.dependency_overrides[require_source_account_scope] = lambda: frozenset(
        {"synthetic-account"}
    )
    application.dependency_overrides[get_db_session] = lambda: MagicMock(spec=Session)
    return application


def _assert_envelope(response: Any, status: int = 200) -> dict[str, Any]:
    assert response.status_code == status
    body: dict[str, Any] = response.json()
    assert set(body) == {"success", "data", "error", "meta", "request_id"}
    assert response.headers["X-Request-ID"] == body["request_id"]
    return body


def _order_profit_item() -> OrderProfitItemRead:
    return OrderProfitItemRead(
        id="00000000-0000-0000-0000-000000000101",
        business_date_la=date(2026, 9, 16),
        business_timezone="America/Los_Angeles",
        local_sku="sku-1",
        item_ids=["item-1"],
        store_ids=["store-1"],
        store_count=1,
        item_count=1,
        sales_qty=Decimal("3"),
        order_count=Decimal("2"),
        sales_amount=Decimal("39.99"),
        sales_currency_code="USD",
        return_qty=Decimal("1"),
        refund_amount=Decimal("0"),
        refund_loss_amount=Decimal("0"),
        ad_spend_amount=Decimal("5.25"),
        commission_fee_amount=Decimal("6.00"),
        wfs_fee_total_amount=Decimal("10.50"),
        purchase_cost_total_usd=Decimal("4.00"),
        first_leg_cost_total_usd=Decimal("0.55"),
        storage_fee_total_amount=Decimal("0.06"),
        gross_profit_amount=Decimal("13.63"),
        gross_profit_currency_code="USD",
        gross_margin=Decimal("0.340000"),
        roi=Decimal("2.590000"),
        cost_status="complete",
        missing_cost_codes=[],
        calc_version="synthetic-v1",
        calculated_at=NOW,
    )


def test_openapi_contains_order_profit_route() -> None:
    paths = create_app().openapi()["paths"]
    assert "/api/sales/order-profit" in paths


def test_order_profit_route_fails_closed_for_auth_permission_and_scope() -> None:
    assert TestClient(create_app()).get("/api/sales/order-profit").status_code == 401

    denied = TestClient(_app("unrelated:permission")).get("/api/sales/order-profit")
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"

    application = create_app()
    application.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="synthetic-user",
        permissions=ALL_PERMISSIONS,
    )
    application.dependency_overrides[get_db_session] = lambda: MagicMock(spec=Session)
    response = TestClient(application).get("/api/sales/order-profit")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "DATA_SCOPE_DENIED"


def test_order_profit_route_returns_envelope_and_meta(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}

    def list_order_profit(
        self: OrderProfitService,
        query: Any,
        account_refs: frozenset[str],
    ) -> tuple[OrderProfitListData, int, datetime]:
        captured["query"] = query
        captured["account_refs"] = account_refs
        return OrderProfitListData(items=[_order_profit_item()]), 1, NOW

    monkeypatch.setattr(OrderProfitService, "list_order_profit", list_order_profit)

    response = TestClient(_app()).get(
        "/api/sales/order-profit",
        params={
            "start_date": "2026-09-16",
            "end_date": "2026-09-16",
            "search_field": "sku",
            "keyword": "sku-1",
            "page": 2,
            "page_size": 50,
        },
    )

    body = _assert_envelope(response)
    assert captured["account_refs"] == frozenset({"synthetic-account"})
    assert captured["query"].page == 2
    assert captured["query"].page_size == 50
    assert body["data"]["items"][0]["local_sku"] == "sku-1"
    assert body["data"]["items"][0]["sales_amount"] == "39.99"
    assert body["data"]["items"][0]["return_qty"] == "1.00"
    assert body["data"]["items"][0]["refund_loss_amount"] == "0.00"
    assert body["meta"]["source_objects"] == ["mart_order_profit_sku_day"]
    assert body["meta"]["total"] == 1


def test_order_profit_fields_are_redacted_without_canonical_field_permissions(
    monkeypatch: Any,
) -> None:
    item = _order_profit_item().model_copy(update={"average_profit_per_order": Decimal("6.815")})
    monkeypatch.setattr(
        OrderProfitService,
        "list_order_profit",
        lambda _self, **_kwargs: (OrderProfitListData(items=[item]), 1, NOW),
    )

    body = _assert_envelope(
        TestClient(_app("page:sales:order-profit:view")).get("/api/sales/order-profit")
    )

    row = body["data"]["items"][0]
    restricted_fields = {
        "refund_amount",
        "ad_spend_amount",
        "sem_ad_spend_amount",
        "total_ad_spend_amount",
        "ad_ratio",
        "wfs_fee_unit_amount",
        "wfs_fee_total_amount",
        "commission_fee_amount",
        "purchase_cost_unit_cny",
        "purchase_cost_total_usd",
        "first_leg_cost_unit_cny",
        "first_leg_cost_total_usd",
        "storage_fee_unit_amount",
        "storage_fee_total_amount",
        "gross_profit_amount",
        "gross_profit_currency_code",
        "total_cost_amount",
        "average_profit_per_order",
        "gross_margin",
        "roi",
    }
    assert all(row[field] is None for field in restricted_fields)
    summary = body["data"]["summary"]
    assert all(
        summary[field] is None
        for field in (
            "order_profit_amount",
            "refund_amount",
            "refund_loss_amount",
            "ad_spend_amount",
            "sem_ad_spend_amount",
            "total_ad_spend_amount",
            "ad_ratio",
        )
    )
    assert summary["return_qty"] == "0.00"


def test_order_profit_trend_and_export_apply_field_permissions(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        OrderProfitService,
        "order_profit_trend",
        lambda _self, **_kwargs: OrderProfitTrendData(
            items=[
                OrderProfitTrendPointRead(
                    date=date(2026, 9, 16),
                    return_qty=Decimal("2"),
                    refund_amount=Decimal("7"),
                    refund_loss_amount=Decimal("5"),
                    order_profit_amount=Decimal("10"),
                    order_profit_currency_code="USD",
                    profit_margin=Decimal("0.25"),
                    ad_spend_amount=Decimal("4"),
                    sem_ad_spend_amount=Decimal("1"),
                    total_ad_spend_amount=Decimal("5"),
                    ad_ratio=Decimal("0.125"),
                )
            ]
        ),
    )
    captured: dict[str, str | None] = {}

    def export_csv(_service: Any, **kwargs: Any) -> tuple[str, str]:
        captured["columns"] = kwargs["columns"]
        return "商品ID\n", "safe.csv"

    monkeypatch.setattr("app.modules.data_pages.router.export_order_profit_csv", export_csv)
    application = _app(
        "page:sales:order-profit:view",
        "action:sales:order-profit:export",
    )
    client = TestClient(application)

    trend = _assert_envelope(client.get("/api/sales/order-profit/trend"))
    point = trend["data"]["items"][0]
    assert all(
        point[field] is None
        for field in (
            "order_profit_amount",
            "profit_margin",
            "refund_amount",
            "refund_loss_amount",
            "ad_spend_amount",
            "sem_ad_spend_amount",
            "total_ad_spend_amount",
            "ad_ratio",
        )
    )
    assert point["return_qty"] == "2.00"

    with_gross_profit = _assert_envelope(
        TestClient(
            _app("page:sales:order-profit:view", "field:sales:order-profit:gross-profit")
        ).get("/api/sales/order-profit/trend")
    )["data"]["items"][0]
    assert with_gross_profit["refund_amount"] == "7.00"
    assert with_gross_profit["total_ad_spend_amount"] == "5.00"
    assert with_gross_profit["profit_margin"] is None

    response = client.get(
        "/api/sales/order-profit/export",
        params={
            "columns": (
                "refund_amount,total_ad_spend,ad_spend,sem_ad_spend,wfs_fee_total,"
                "commission,purchase_cost_total,first_leg_cost_total,storage_fee_total,"
                "total_cost,order_profit,avg_profit_per_order,gross_margin,roi"
            )
        },
    )
    assert response.status_code == 200
    assert captured["columns"] == ""


@pytest.mark.parametrize("columns", ["unknown_column", "sales_amount,unknown_column", " , "])
def test_order_profit_export_rejects_invalid_column_selection(
    monkeypatch: Any,
    columns: str,
) -> None:
    export_csv = MagicMock(return_value=("统计日期\n", "safe.csv"))
    monkeypatch.setattr("app.modules.data_pages.router.export_order_profit_csv", export_csv)

    response = TestClient(
        _app(
            "page:sales:order-profit:view",
            "action:sales:order-profit:export",
        )
    ).get("/api/sales/order-profit/export", params={"columns": columns})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    export_csv.assert_not_called()
