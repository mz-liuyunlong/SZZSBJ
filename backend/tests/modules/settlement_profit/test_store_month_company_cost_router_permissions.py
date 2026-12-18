"""SP-3a 公司级费用接口的权限与错误码（不需要数据库）。

看：页面权限；手动重算：重算权限 + Idempotency-Key。只按角色授予的权限键判断，
管理员角色带 `*` 自然全有（不写死管理员）。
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
from app.modules.settlement_profit.store_month import company_cost_service
from app.modules.settlement_profit.store_month.schemas import (
    CompanyCostMonthData,
    CompanyCostRecalcData,
)
from app.modules.settlement_profit.store_month.service import StoreMonthError

READ = "page:finance:settlement-profit:view"
RECALC = "action:finance:settlement-profit:recalc"
GET = "/api/finance/settlement-profit/company-cost?bill_month=2026-10-01"
POST = "/api/finance/settlement-profit/company-cost/recalc"
BODY = {"bill_month": "2026-10-01"}
KEY = {"Idempotency-Key": "k"}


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


def empty_month(bill_month: date) -> CompanyCostMonthData:
    return CompanyCostMonthData(
        bill_month=bill_month,
        calculated=False,
        status=None,
        total_cny=None,
        g_cny=None,
        f_cny=None,
        fixed_cny=None,
        owner_count=0,
        remainder_cny=None,
        groups=[],
        provisional_reasons=[],
        gaps=[],
        journal_not_final=0,
        journal_cny_missing=0,
        calculated_at=None,
    )


@pytest.fixture
def fakes(monkeypatch):
    monkeypatch.setattr(company_cost_service, "month_data", lambda session, m: empty_month(m))

    def recalc(session, payload, *, actor, request_id, idempotency_key):
        return CompanyCostRecalcData(
            bill_month=payload.bill_month,
            status="calculated",
            rows_written=3,
            rows_unchanged=0,
            stores_skipped=[],
            month=empty_month(payload.bill_month),
            elapsed_ms=1,
        )

    monkeypatch.setattr(company_cost_service, "recalc", recalc)


def test_anonymous_401_and_other_finance_users_403(client_for, fakes):
    assert client_for(None).get(GET).status_code == 401
    assert client_for(None).post(POST, json=BODY, headers=KEY).status_code == 401
    other = client_for(user("page:finance:order-review:view"))
    assert other.get(GET).status_code == 403
    assert other.post(POST, json=BODY, headers=KEY).status_code == 403


def test_view_permission_reads_but_cannot_recalc(client_for, fakes):
    client = client_for(user(READ))
    got = client.get(GET)
    assert got.status_code == 200 and got.json()["data"]["calculated"] is False
    assert client.get(GET.replace("2026-10-01", "2026-10-02")).status_code == 422
    assert client.post(POST, json=BODY, headers=KEY).status_code == 403


def test_recalc_permission_and_idempotency_key(client_for, fakes):
    client = client_for(user(READ, RECALC))
    assert client.post(POST, json=BODY).status_code == 422
    assert client.post(POST, json={"bill_month": "2026-10-02"}, headers=KEY).status_code == 422
    ok = client.post(POST, json=BODY, headers=KEY)
    assert ok.status_code == 200 and ok.json()["data"]["rows_written"] == 3


def test_a_role_with_all_permissions_can_do_both(client_for, fakes):
    # 管理员角色带 *：靠权限键通配，不靠角色名
    client = client_for(user("*"))
    assert client.get(GET).status_code == 200
    assert client.post(POST, json=BODY, headers=KEY).status_code == 200


def test_busy_maps_to_409(client_for, monkeypatch):
    def busy(*args, **kwargs):
        raise StoreMonthError(409, "COMPANY_COST_RECALC_BUSY", "这个月的公司级费用正在重算")

    monkeypatch.setattr(company_cost_service, "recalc", busy)
    reply = client_for(user(READ, RECALC)).post(POST, json=BODY, headers=KEY)
    assert reply.status_code == 409 and reply.json()["error"]["code"] == "COMPANY_COST_RECALC_BUSY"
