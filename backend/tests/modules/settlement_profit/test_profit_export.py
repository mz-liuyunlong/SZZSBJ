from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.api import ApiError, install_api_foundation
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.modules.settlement_profit.store_month import export
from app.modules.settlement_profit.store_month.router import (
    EXPORT_PERMISSION,
    READ_PERMISSION,
    router,
)

PATH = "/api/finance/settlement-profit"
BODY = {"bill_month": "2026-11-01", "currency": "USD", "columns": [*export.FIXED, "margin"]}


def test_export_and_view_permissions():
    api = FastAPI()
    install_api_foundation(api)
    api.include_router(router)
    api.dependency_overrides[get_db_session] = lambda: None
    client = TestClient(api)
    api.dependency_overrides[get_optional_principal] = lambda: actor
    for permission in (READ_PERMISSION, EXPORT_PERMISSION):
        actor = Principal("1", frozenset({permission}))
        assert client.post(PATH + "/export", json=BODY).status_code == 403
        if permission == EXPORT_PERMISSION:
            assert client.get(PATH + "/table-views").status_code == 403
    assert PATH + "/export" in api.openapi()["paths"]


def test_scope_and_selection(monkeypatch):
    assert set(export.TITLES) == export.SORT_KEYS
    for change in [
        {"page": 1},
        {"columns": ["store", "sku", "item"]},
        {"columns": [*export.FIXED, "bad"]},
        {"sort_key": "sales"},
    ]:
        with pytest.raises(ValidationError):
            export.ProfitExportRequest.model_validate({**BODY, **change})
    scopes = {"finance_store": {"3", "4"}, "source_account": {"primary"}}
    monkeypatch.setattr(
        export.RbacRepository,
        "resolve_business_scope",
        lambda self, actor, scope_type: scopes[scope_type],
    )
    actor = Principal("1")
    assert export.scoped_stores(None, actor, None) == ["3", "4"]
    assert export.scoped_stores(None, actor, "4,3") == ["4", "3"]
    with pytest.raises(ApiError):
        export.scoped_stores(None, actor, "3,2")
    scopes["source_account"] = set()
    with pytest.raises(ApiError):
        export.scoped_stores(None, actor, None)


@pytest.mark.parametrize(
    ("total", "pending", "code"),
    [(0, [], "EMPTY"), (50001, [], "LIMIT"), (1, [], "PENDING"), (0, ["x"], "PENDING")],
)
def test_no_partial_file(monkeypatch, total, pending, code):
    def summary(session, **kw):
        assert kw["export_all"] and kw["period"] == "2026-11-01/2026-11-14"
        assert kw["bill_month"] == date(2026, 11, 1) and kw["hide_zero"]
        return SimpleNamespace(
            total=total, items=[], period_pending=pending, store_profit_pending=None
        )

    monkeypatch.setattr(export.service, "summary", summary)
    payload = export.ProfitExportRequest.model_validate({**BODY, "period": "2026-11-01/2026-11-14"})
    with pytest.raises(export.service.StoreMonthError) as err:
        export.workbook(None, payload, None)
    assert err.value.code == "PROFIT_EXPORT_" + code


def test_download_attachment_and_safe_text(monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    api = FastAPI()
    install_api_foundation(api)
    api.include_router(router)
    api.dependency_overrides[get_db_session] = lambda: SimpleNamespace(execute=lambda _: None)
    api.dependency_overrides[get_optional_principal] = lambda: Principal(
        "123", frozenset({"*"}), True
    )
    row = SimpleNamespace(
        store_name="测试",
        item_id="00001234",
        sku="=1+2",
        profit_margin="0.1225",
        sales_revenue_usd="100",
    )
    result = SimpleNamespace(total=1, items=[row], period_pending=[], store_profit_pending=None)
    monkeypatch.setattr(export.service, "summary", lambda *args, **kwargs: result)
    response = TestClient(api).post(PATH + "/export", json=BODY)
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert "2026-11_USD" in response.headers["content-disposition"]
    with ZipFile(BytesIO(response.content)) as archive:
        xml = archive.read("xl/worksheets/sheet1.xml")
    assert b"=1+2" in xml and b"<f>" not in xml
    assert b' s="3"><v>0.1225</v>' in xml
