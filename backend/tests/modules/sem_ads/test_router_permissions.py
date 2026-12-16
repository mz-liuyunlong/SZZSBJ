"""SEM 页面接口：暂时只给超管（Rocky 2026-12-01）。

导出每页单独一个动作键、写审计（Rocky 2026-12-14）。不需要数据库（服务层打桩）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.db.session import get_db_session
from app.main import create_app
from app.modules.sem_ads import service

BASE = "/api/ads/sem"
QUERY = "granularity=day&start=2026-11-01&end=2026-11-30"
ENDPOINTS = [
    f"{BASE}/billing?{QUERY}",
    f"{BASE}/campaigns?{QUERY}",
    f"{BASE}/freshness",
    f"{BASE}/stores",
    f"{BASE}/campaigns/export?{QUERY}",
    f"{BASE}/billing/export?{QUERY}",
]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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


@pytest.fixture(autouse=True)
def fake(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []

    def billing(session, **kwargs):
        calls.append(kwargs)
        row = service.BillingSummaryRow(
            period=date(2026, 11, 1),
            store_id="900000000000000001",
            store_name="SYN01-合成店",
            bill_charge=Decimal("-3.00"),
            bill_refund=Decimal("1.00"),
            api_charge=Decimal("-3.00"),
            api_refund=Decimal("0.50"),
        )
        return service.BillingSummary(rows=[row], totals=row, fx_missing_months=[])

    def item_row(item_id: str = "90000001") -> service.CampaignItemRow:
        row = service.CampaignItemRow(
            period=date(2026, 11, 1),
            store_id="900000000000000001",
            campaign_id="9001",
            item_id=item_id,
            campaign_name="syn-campaign",
            report_sku="SYN-SKU-1",
        )
        row.metrics.add(10, 1, Decimal("2.00"), Decimal("6.00"))
        return row

    def campaigns(session, **kwargs):
        calls.append(kwargs)
        row = item_row()
        row.matched, row.msku, row.local_sku = True, "SYN-SKU-1", "LOC-1"
        row.product_name, row.owner = "合成品名", "合成负责人"
        return service.CampaignPage(
            rows=[row], total=1, totals=row.metrics, fx_missing_months=["2026-11"]
        )

    def campaign_rows(session, **kwargs):
        calls.append(kwargs)
        rows = [item_row(), item_row("90000002")]
        return rows, rows[0].metrics, []

    def attach_details(session, rows):
        for row in rows:
            row.store_name = "SYN01-合成店"
            row.msku = row.report_sku

    def freshness(session):
        return service.Freshness(None, None, None)

    monkeypatch.setattr(service, "billing_summary", billing)
    monkeypatch.setattr(service, "campaign_page", campaigns)
    monkeypatch.setattr(service, "campaign_rows", campaign_rows)
    monkeypatch.setattr(service, "attach_details", attach_details)
    monkeypatch.setattr(service, "freshness", freshness)
    stores = [service.SemStore("900000000000000001", "SYN01"), service.SemStore("9", None)]
    monkeypatch.setattr(service, "sem_stores", lambda session: stores)
    return calls


def user(*permissions: str, user_id: str = "7") -> Principal:
    return Principal(user_id=user_id, permissions=frozenset(permissions))


@pytest.mark.parametrize("path", ENDPOINTS)
def test_anonymous_gets_401(client_for, path: str) -> None:
    assert client_for(None).get(path).status_code == 401


@pytest.mark.parametrize("path", ENDPOINTS)
def test_non_super_admin_gets_403_even_with_finance_permissions(client_for, path: str) -> None:
    other = user("page:finance:settlement-reconciliation:view", "page:finance:cash-flow:view")
    assert client_for(other).get(path).status_code == 403


def test_super_admin_reads_billing_with_diffs(client_for, fake) -> None:
    body = client_for(user("*")).get(f"{BASE}/billing?{QUERY}&currency=CNY").json()["data"]
    row = body["rows"][0]
    assert body["currency"] == "CNY"
    assert Decimal(row["bill_net"]) == Decimal("-2.00")
    assert Decimal(row["charge_diff"]) == 0
    assert Decimal(row["refund_diff"]) == Decimal("0.50")
    assert fake[0]["currency"] == "CNY" and fake[0]["store_ids"] is None


def test_super_admin_reads_campaign_item_rows(client_for, fake) -> None:
    client = client_for(user("*"))
    path = f"{BASE}/campaigns?{QUERY}&store_id=900000000000000001&owner=x&page_size=20"
    body = client.get(path).json()["data"]
    assert body["fx_missing_months"] == ["2026-11"]
    row = body["rows"][0]
    assert Decimal(row["metrics"]["roas"]) == Decimal("3.0000")
    assert Decimal(row["metrics"]["ctr"]) == Decimal("0.1000")
    assert "items" not in row
    assert (row["item_id"], row["matched"], row["msku"], row["local_sku"]) == (
        "90000001",
        True,
        "SYN-SKU-1",
        "LOC-1",
    )
    assert (row["product_name"], row["owner"]) == ("合成品名", "合成负责人")
    assert fake[0]["store_ids"] == ["900000000000000001"]
    assert fake[0]["owner"] == "x" and fake[0]["page_size"] == 20


@pytest.mark.parametrize(
    "query",
    [
        "granularity=hour&start=2026-11-01&end=2026-11-30",
        "granularity=day&start=2026-11-01&end=2026-11-30&currency=EUR",
        "granularity=day&start=2026-11-01&end=2026-11-30&store_id=abc",
    ],
)
def test_bad_parameters_are_422(client_for, query: str) -> None:
    assert client_for(user("*")).get(f"{BASE}/billing?{query}").status_code == 422


def test_super_admin_lists_sem_stores(client_for, fake) -> None:
    items = client_for(user("*")).get(f"{BASE}/stores").json()["data"]["items"]
    assert items == [
        {"store_id": "900000000000000001", "store_name": "SYN01"},
        {"store_id": "9", "store_name": None},
    ]


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    from app.modules.iam.rbac_repository import RbacRepository

    events: list[dict] = []
    monkeypatch.setattr(
        RbacRepository, "append_audit_event", lambda self, **kwargs: events.append(kwargs)
    )
    return events


def test_super_admin_exports_campaigns_xlsx_with_audit(client_for, fake, audits) -> None:
    response = client_for(user("*")).get(
        f"{BASE}/campaigns/export?{QUERY}&owner=x&store_id=900000000000000001"
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX
    assert response.headers["x-export-rows"] == "2"
    assert "sem-campaigns-" in response.headers["content-disposition"]
    assert response.content[:2] == b"PK"
    assert fake[0]["owner"] == "x" and "page" not in fake[0]
    [event] = audits
    assert event["event_type"] == "finance_export" and event["actor_user_id"] == 7
    assert event["target_key"] == "ads_sem_campaigns"
    assert event["after"]["status"] == "success" and event["after"]["rows"] == 2


def test_super_admin_exports_billing_xlsx(client_for, fake, audits) -> None:
    response = client_for(user("*")).get(f"{BASE}/billing/export?{QUERY}&currency=CNY")
    assert response.status_code == 200 and response.headers["x-export-rows"] == "1"
    assert audits[0]["target_key"] == "ads_sem_billing"


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("campaigns/export", "action:ads:sem-campaigns:export"),
        ("billing/export", "action:ads:sem-billing:export"),
    ],
)
def test_export_needs_page_access_and_its_own_export_key(client_for, path, key) -> None:
    """有导出键但看不了页面（不是超管）→ 403；另一页的导出键不算。"""
    assert client_for(user(key)).get(f"{BASE}/{path}?{QUERY}").status_code == 403
    other = (
        "action:ads:sem-billing:export"
        if key.endswith("campaigns:export")
        else "action:ads:sem-campaigns:export"
    )
    assert client_for(user(other)).get(f"{BASE}/{path}?{QUERY}").status_code == 403


def test_export_over_limit_is_422_and_audited_as_failed(client_for, monkeypatch, audits) -> None:
    from app.modules.sem_ads import export

    monkeypatch.setattr(export, "EXPORT_MAX_ROWS", 1)
    response = client_for(user("*")).get(f"{BASE}/campaigns/export?{QUERY}")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "EXPORT_TOO_LARGE"
    assert audits[0]["after"]["status"] == "failed"
    assert audits[0]["after"]["error"] == "EXPORT_TOO_LARGE"


def test_export_needs_a_real_account(client_for, fake, audits) -> None:
    response = client_for(user("*", user_id="preview")).get(f"{BASE}/billing/export?{QUERY}")
    assert response.status_code == 403 and audits == []
