"""结算利润接口的权限与错误码（不需要数据库）。

看要页面权限；手动重算要 recalc 权限和 Idempotency-Key。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.db.session import get_db_session
from app.main import create_app
from app.modules.settlement_profit.store_month import router as sp_router
from app.modules.settlement_profit.store_month import service
from app.modules.settlement_profit.store_month.schemas import (
    RecalcData,
    ReconcileData,
    SummaryData,
)

READ = "page:finance:settlement-profit:view"
RECALC = "action:finance:settlement-profit:recalc"
ENDPOINTS = [
    ("GET", "/api/finance/settlement-profit/summary?bill_month=2026-10-01"),
    ("GET", "/api/finance/settlement-profit/reconcile?bill_month=2026-10-01"),
    ("POST", "/api/finance/settlement-profit/recalc"),
]
BODY = {"store_id": "990000000000000001", "bill_month": "2026-10-01"}


@pytest.fixture
def client_for(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://synthetic@db.invalid/synthetic")
    get_settings.cache_clear()

    def build(principal: Principal | None) -> TestClient:
        app = create_app()
        app.dependency_overrides[get_optional_principal] = lambda: principal
        app.dependency_overrides[get_db_session] = lambda: MagicMock()
        return TestClient(app, raise_server_exceptions=False)

    yield build
    get_settings.cache_clear()


def user(*permissions: str) -> Principal:
    return Principal(user_id="u1", permissions=frozenset(permissions))


@pytest.mark.parametrize(("method", "path"), ENDPOINTS)
def test_anonymous_401_and_other_finance_users_403(client_for, method, path):
    assert client_for(None).request(method, path, json=BODY).status_code == 401
    other = client_for(user("page:finance:order-review:view"))
    assert (
        other.request(method, path, json=BODY, headers={"Idempotency-Key": "k"}).status_code == 403
    )


def test_view_permission_reads_but_cannot_recalc(client_for, monkeypatch):
    seen = {}

    def fake_summary(session, **kwargs):
        seen.update(kwargs)
        return SummaryData(
            items=[], total=0, page=1, page_size=100, store_columns=[], totals={}, months=[]
        )

    monkeypatch.setattr(sp_router.service, "summary", fake_summary)
    monkeypatch.setattr(
        sp_router.service, "reconcile", lambda session, **kw: ReconcileData(items=[])
    )
    client = client_for(user(READ))
    ok = client.get(
        "/api/finance/settlement-profit/summary?bill_month=2026-10-01&store_id=1,2&q=SYN"
    )
    assert ok.status_code == 200 and seen["store_ids"] == ["1", "2"] and seen["q"] == "SYN"
    assert (
        client.get("/api/finance/settlement-profit/reconcile?bill_month=2026-10-01").status_code
        == 200
    )
    assert (
        client.get(
            "/api/finance/settlement-profit/summary?bill_month=2026-10-01&store_id=x;"
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/finance/settlement-profit/recalc", json=BODY, headers={"Idempotency-Key": "k"}
        ).status_code
        == 403
    )


def test_recalc_needs_idempotency_key_and_maps_busy_and_timeout(client_for, monkeypatch):
    client = client_for(user(READ, RECALC))
    assert client.post("/api/finance/settlement-profit/recalc", json=BODY).status_code == 422
    assert (
        client.post(
            "/api/finance/settlement-profit/recalc",
            json={**BODY, "bill_month": "2026-10-02"},
            headers={"Idempotency-Key": "k"},
        ).status_code
        == 422
    )

    def done(session, payload, *, actor, request_id):
        return RecalcData(
            store_id=payload.store_id,
            bill_month=payload.bill_month,
            status="calculated",
            items_written=1,
            items_unchanged=0,
            items_deleted=0,
            store_items_written=0,
            reconcile=[],
            warnings=[],
            elapsed_ms=5,
        )

    monkeypatch.setattr(sp_router.service, "recalc", done)
    response = client.post(
        "/api/finance/settlement-profit/recalc", json=BODY, headers={"Idempotency-Key": "k"}
    )
    assert response.status_code == 200 and response.json()["data"]["status"] == "calculated"
    for status, code in ((409, service.ERR_BUSY), (503, service.ERR_TIMEOUT)):

        def fail(session, payload, *, actor, request_id, status=status, code=code):
            raise service.StoreMonthError(status, code, "x")

        monkeypatch.setattr(sp_router.service, "recalc", fail)
        refused = client.post(
            "/api/finance/settlement-profit/recalc", json=BODY, headers={"Idempotency-Key": "k"}
        )
        assert refused.status_code == status and refused.json()["error"]["code"] == code


def test_recalc_rolls_back_and_says_busy_when_the_lock_is_taken(monkeypatch):
    from app.modules.settlement_profit.store_month.calc import StoreMonthBusy

    session = MagicMock()
    session.get_bind.return_value.dialect.name = "sqlite"

    def busy(*args, **kwargs):
        raise StoreMonthBusy("x")

    monkeypatch.setattr(service, "recalc_store_month", busy)
    with pytest.raises(service.StoreMonthError) as error:
        service.recalc(
            session,
            service.RecalcRequest(store_id="1", bill_month=date(2026, 10, 1)),
            actor="u",
            request_id="r",
        )
    assert error.value.code == service.ERR_BUSY and session.rollback.called
