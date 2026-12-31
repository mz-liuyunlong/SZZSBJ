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
    StoreOption,
    StoresData,
    SummaryData,
)

READ = "page:finance:settlement-profit:view"
RECALC = "action:finance:settlement-profit:recalc"
ENDPOINTS = [
    ("GET", "/api/finance/settlement-profit/summary?bill_month=2026-10-01"),
    ("GET", "/api/finance/settlement-profit/reconcile?bill_month=2026-10-01"),
    ("GET", "/api/finance/settlement-profit/stores?bill_month=2026-10-01"),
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
    monkeypatch.setattr(
        sp_router.service,
        "stores",
        lambda session, **kw: StoresData(
            items=[StoreOption(store_id="1", store_name=None, has_periods=False)]
        ),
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
    # 重算弹窗的店铺选项：看的权限就能读（#442 终审 P1-01）
    stores = client.get("/api/finance/settlement-profit/stores?bill_month=2026-10-01")
    assert stores.status_code == 200
    assert stores.json()["data"]["items"] == [
        {"store_id": "1", "store_name": None, "has_periods": False, "periods": []}
    ]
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

    seen_keys = []

    def done(session, payload, *, actor, request_id, idempotency_key):
        seen_keys.append(idempotency_key)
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
    assert seen_keys == ["k"] and response.json()["data"]["replayed"] is False
    for status, code in (
        (409, service.ERR_BUSY),
        (503, service.ERR_TIMEOUT),
        (409, service.ERR_IDEMPOTENCY),
    ):

        def fail(session, payload, *, actor, request_id, idempotency_key, status=status, code=code):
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
    session.scalars.return_value.one_or_none.return_value = None  # 这个请求编号没用过

    def busy(*args, **kwargs):
        raise StoreMonthBusy("x")

    monkeypatch.setattr(service, "recalc_store_month", busy)
    with pytest.raises(service.StoreMonthError) as error:
        service.recalc(
            session,
            service.RecalcRequest(store_id="1", bill_month=date(2026, 10, 1)),
            actor="u",
            request_id="r",
            idempotency_key="k",
        )
    assert error.value.code == service.ERR_BUSY and session.rollback.called


def test_summary_compression_and_batch_limit(client_for, monkeypatch):
    def summary(session, **kwargs):
        return SummaryData(
            items=[],
            total=0,
            page=1,
            page_size=kwargs["page_size"],
            store_columns=[],
            totals={"synthetic": "0" * 5000},
            months=[],
        )

    monkeypatch.setattr(sp_router.service, "summary", summary)
    client = client_for(user(READ))
    path = "/api/finance/settlement-profit/summary?bill_month=2026-11-01&page_size="
    compressed = client.get(path + "2000", headers={"Accept-Encoding": "br, gzip"})
    plain = client.get(path + "2000", headers={"Accept-Encoding": "gzip;q=0, identity"})
    assert compressed.status_code == plain.status_code == 200
    assert compressed.headers["content-encoding"] == "gzip"
    assert "no-store" in compressed.headers["cache-control"]
    assert "content-encoding" not in plain.headers
    assert compressed.json()["data"] == plain.json()["data"]
    assert compressed.json()["data"]["page_size"] == 2000
    assert int(compressed.headers["content-length"]) < len(plain.content)
    assert client.get(path + "2001").status_code == 422


def test_paged_summary_contract(client_for, monkeypatch):
    seen = {}

    def summary(session, **kwargs):
        seen.update(kwargs)
        return SummaryData(
            items=[], total=0, page=1, page_size=100, store_columns=[], totals={}, months=[]
        )

    monkeypatch.setattr(sp_router.service, "summary", summary)
    path = "/api/finance/settlement-profit/summary?bill_month=2026-11-01&currency=CNY"
    client = client_for(user(READ))
    assert client.get(path).status_code == 422
    path += "&platform_view=true"
    assert client.get(path + "&sort_key=other&sort_order=ascend").status_code == 422
    assert client.get(path + "&sort_key=quantity").status_code == 422
    assert client.get(path + "&sort_key=quantity&sort_order=descend").status_code == 200
    assert seen["presentation"].descending
    assert client.get(path + "&detail=" + "a" * 64).status_code == 409
    assert client_for(user()).get(path + "&detail=" + "a" * 64).status_code == 403


def test_sample_store_scope_and_both_actions(client_for, monkeypatch):
    from app.modules.iam.rbac_repository import RbacRepository

    url = "/api/finance/settlement-profit/sample-fees"
    payload = dict(**BODY, version=0, currency_code="CNY", amount="20")
    headers = {"Idempotency-Key": "test"}
    adjust = sp_router.ADJUST_PERMISSION
    for perms in ((READ,), (READ, RECALC), (READ, adjust)):
        assert client_for(user(*perms)).post(url, json=payload, headers=headers).status_code == 403
    client = client_for(user(READ, RECALC, adjust))
    monkeypatch.setattr(
        RbacRepository,
        "resolve_business_scope",
        lambda self, p, scope_type: {"primary"} if scope_type == "source_account" else {"999"},
    )
    assert client.get(url, params=BODY).status_code == 403
    assert client.post(url, json=payload, headers=headers).status_code == 403
    assert client.post(url, json={**payload, "amount": "-1"}, headers=headers).status_code == 422
    monkeypatch.setattr(RbacRepository, "resolve_business_scope", lambda self, p, scope_type: {"*"})
    ledger = sp_router.sample_fees.Ledger(**BODY, history=[], status="empty", locked=False)
    monkeypatch.setattr(sp_router.sample_fees, "ledger", lambda *args: ledger)
    monkeypatch.setattr(sp_router.sample_fees, "change", lambda *args: ledger)
    assert client.get(url, params=BODY).json()["data"]["status"] == "empty"
    assert client.post(url, json=payload, headers=headers).status_code == 200
