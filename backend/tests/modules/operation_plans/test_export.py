from decimal import Decimal
from io import BytesIO
from unittest.mock import MagicMock
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.api import ApiError, api_error_handler
from app.core.auth import Principal, require_principal
from app.modules.operation_plans import router as routes
from app.modules.operation_plans.export import workbook
from app.modules.operation_plans.repository import OperationPlanRepository
from app.modules.operation_plans.schemas import (
    OperationPlanProductListData,
    OperationPlanProductQuery,
    OperationPlanProductRow,
)


def data():
    row = OperationPlanProductRow(
        plan_id=uuid4(),
        item_id="001234567890123456",
        sku="=1+2",
        msku="A",
        product_name="a&b",
        store_names=["one", "two"],
        sales_target_amount=10,
        gross_profit_target_amount=2,
        sales_actual_qty=0,
        operation_status="normal",
        plan_status="lagging",
        stock_status="normal",
    )
    return OperationPlanProductListData(items=[row] * 201, total=201, page=1, page_size=20)


def xml(content):
    with ZipFile(BytesIO(content)) as archive:
        assert archive.testzip() is None
        return archive.read("xl/worksheets/sheet1.xml").decode()


def test_export_data():
    result = data()
    result.items[0].gross_profit_target_amount = Decimal("-4")
    result.items[0].gross_profit_actual_amount = Decimal("1")
    sheet = xml(workbook(result, "2026-Q4", profit=True, margin=True))
    assert "<v>-25</v>" in sheet
    assert sheet.count("<row ") == 202
    assert "001234567890123456" in sheet and "one / two" in sheet
    assert "=1+2" in sheet and "<f>" not in sheet and "a&amp;b" in sheet
    assert "上期毛利率" in sheet and "本期销量" in sheet and "<v>0</v>" in sheet
    result.total = 200
    with pytest.raises(ApiError) as error:
        workbook(result, "2026-Q4", profit=True, margin=True)
    assert error.value.status_code == 409


def test_export_query():
    session = MagicMock()
    session.execute.return_value.scalar_one.side_effect = [False, 0]
    session.execute.return_value.mappings.return_value = []
    query = OperationPlanProductQuery(
        period_key="2026-10",
        owner_refs=["a", "b"],
        store_id="s1,s2",
        plan_statuses=["lagging", "normal"],
        stock_statuses=["risk"],
        batch_values=["1", "2"],
        page=4,
        page_size=20,
        sort_field="sales_completion_rate",
        sort_order="asc",
    )
    OperationPlanRepository(session).list_products(
        period_id=uuid4(), query=query, account_refs=frozenset({"allowed"}), export_all=True
    )
    stmt, params = session.execute.call_args.args
    assert params["limit"] is None and params["offset"] == 0
    assert params["account_refs"] == ("allowed",) and params["store_ids"] == ("s1", "s2")
    assert params["owner_refs"] == ["a", "b"] and params["batch_values"] == ("1", "2")
    assert "ANY(:plan_statuses)" in str(stmt)


def test_endpoint_permissions_and_audit(monkeypatch):
    app = FastAPI()
    app.add_exception_handler(ApiError, api_error_handler)
    app.include_router(routes.router)
    session = MagicMock()
    app.dependency_overrides[routes.get_db_session] = lambda: session
    app.dependency_overrides[routes.require_source_account_scope] = lambda: frozenset({"allowed"})
    service = MagicMock()
    service.return_value.list_products.return_value = data()
    audit = MagicMock()
    monkeypatch.setattr(routes, "OperationPlanService", service)
    monkeypatch.setattr(routes, "RbacRepository", audit)
    url = "/api/operations/plans/products/export?period_key=2026-10&owner_refs=a&owner_refs=b"
    client = TestClient(app)
    view = "page:operations:plan:view"
    export = "action:operations:plan:export"
    for key in [view, export]:
        app.dependency_overrides[require_principal] = lambda key=key: Principal(
            "1", frozenset({key})
        )
        assert client.get(url).status_code == 403
    assert not service.called
    app.dependency_overrides[require_principal] = lambda: Principal("1", frozenset({view, export}))
    response = client.get(url)
    assert response.status_code == 200 and "毛利" not in xml(response.content)
    args = service.return_value.list_products.call_args.kwargs
    assert args["export_all"] and args["query"].owner_refs == ["a", "b"]
    assert args["account_refs"] == frozenset({"allowed"})
    assert audit.return_value.append_audit_event.call_args.kwargs["after"]["rows"] == 201
    service.return_value.list_products.return_value = OperationPlanProductListData(
        items=[], total=0, page=1, page_size=20
    )
    assert client.get(url).status_code == 422
    assert audit.return_value.append_audit_event.call_args.kwargs["after"]["result"] == "failed"
