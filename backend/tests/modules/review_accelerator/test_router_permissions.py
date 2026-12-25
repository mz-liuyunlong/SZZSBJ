"""销售 → 评价加速器接口：看页面要 page:sales:review-accelerator:view，导出另要本页导出键、写审计
（Rocky 2026-12-14）。不需要数据库（服务层打桩）。"""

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
from app.modules.review_accelerator import service

BASE = "/api/sales/review-accelerator"
QUERY = "start=2026-11-01&end=2026-11-30"
VIEW = "page:sales:review-accelerator:view"
EXPORT = "action:sales:review-accelerator:export"
READS = [f"{BASE}/items?{QUERY}", f"{BASE}/summary?{QUERY}", f"{BASE}/options"]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture
def client_for(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://synthetic@db.invalid/synthetic")
    get_settings.cache_clear()

    def build(principal: Principal | None) -> TestClient:
        app = create_app()
        app.dependency_overrides[get_optional_principal] = lambda: principal
        session = MagicMock()
        session.execute.return_value.scalars.return_value = ["*"]
        session.scalar.return_value = 1
        app.dependency_overrides[get_db_session] = lambda: session
        return TestClient(app, raise_server_exceptions=False)

    yield build
    get_settings.cache_clear()


def snapshot(item_id: str = "90000001") -> service.SnapshotRow:
    row = service.SnapshotRow(
        snapshot_date=date(2026, 11, 23),
        store_id="900000000000000001",
        item_id=item_id,
        snapshot_sku="SYN-1",
        status="ENROLLED",
        enrolled_at=None,
        reviews_collected=3,
    )
    row.store_name, row.matched, row.msku = "SYN01-合成店", True, "SYN-1-U"
    row.local_sku, row.product_name, row.owner = "SYN-1", "合成品名", "合成负责人"
    row.price = Decimal("19.99")
    return row


@pytest.fixture(autouse=True)
def fake(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []

    def page_rows(session, filters, *, page, page_size):
        calls.append({"filters": filters, "page": page, "page_size": page_size})
        return 1, [snapshot()]

    def summary(session, filters):
        calls.append({"filters": filters})
        return service.Summary(
            latest_snapshot_date=date(2026, 11, 23),
            enrolled_items=5,
            week_new_reviews=7,
            month="2026-11",
            month_new_reviews=20,
            month_fee_usd=Decimal("30.00"),
        )

    monkeypatch.setattr(service, "page_rows", page_rows)
    monkeypatch.setattr(service, "summary", summary)
    monkeypatch.setattr(
        service,
        "options",
        lambda session: service.Options(
            stores=[("900000000000000001", "SYN01")], statuses=["ENROLLED"]
        ),
    )
    monkeypatch.setattr(service, "count_rows", lambda session, filters: 2)
    monkeypatch.setattr(
        service, "all_rows", lambda session, filters, *, limit: [snapshot(), snapshot("2")]
    )
    return calls


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    from app.modules.iam.rbac_repository import RbacRepository

    events: list[dict] = []
    monkeypatch.setattr(
        RbacRepository, "append_audit_event", lambda self, **kwargs: events.append(kwargs)
    )
    return events


def user(*permissions: str, user_id: str = "7") -> Principal:
    return Principal(user_id=user_id, permissions=frozenset(permissions))


@pytest.mark.parametrize("path", [*READS, f"{BASE}/items/export?{QUERY}"])
def test_anonymous_gets_401(client_for, path: str) -> None:
    assert client_for(None).get(path).status_code == 401


@pytest.mark.parametrize("path", READS)
def test_reads_need_the_view_key(client_for, path: str) -> None:
    assert client_for(user("page:sales:order-profit:view")).get(path).status_code == 403
    assert client_for(user(VIEW)).get(path).status_code == 200


def test_items_and_summary(client_for, fake) -> None:
    client = client_for(user(VIEW))
    path = f"{BASE}/items?{QUERY}&store_id=900000000000000001&owner=甲&status=ENROLLED&page_size=20"
    body = client.get(path).json()["data"]
    row = body["rows"][0]
    assert body["total"] == 1 and row["item_id"] == "90000001" and row["matched"] is True
    assert (row["msku"], row["local_sku"], row["owner"]) == ("SYN-1-U", "SYN-1", "合成负责人")
    assert Decimal(row["price_usd"]) == Decimal("19.99")
    filters = fake[0]["filters"]
    assert filters.store_ids == ["900000000000000001"] and filters.owner == "甲"
    assert filters.status == "ENROLLED" and fake[0]["page_size"] == 20
    card = client.get(f"{BASE}/summary?{QUERY}").json()["data"]
    assert card["enrolled_items"] == 5 and Decimal(card["month_fee_usd"]) == Decimal("30.00")


def test_bad_store_is_422(client_for) -> None:
    assert client_for(user(VIEW)).get(f"{BASE}/items?{QUERY}&store_id=abc").status_code == 422


def test_export_needs_view_and_export_keys(client_for) -> None:
    assert client_for(user(EXPORT)).get(f"{BASE}/items/export?{QUERY}").status_code == 403
    assert client_for(user(VIEW)).get(f"{BASE}/items/export?{QUERY}").status_code == 403


def test_export_xlsx_with_audit(client_for, audits) -> None:
    response = client_for(user(VIEW, EXPORT)).get(f"{BASE}/items/export?{QUERY}")
    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX
    assert response.headers["x-export-rows"] == "2"
    assert response.content[:2] == b"PK"
    [event] = audits
    assert event["target_key"] == "sales_review_accelerator"
    assert event["after"]["status"] == "success" and event["after"]["rows"] == 2


def test_export_over_limit_is_422_and_audited(client_for, monkeypatch, audits) -> None:
    monkeypatch.setattr(service, "count_rows", lambda session, filters: 50_001)
    response = client_for(user("*")).get(f"{BASE}/items/export?{QUERY}")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "EXPORT_TOO_LARGE"
    assert audits[0]["after"]["status"] == "failed"


def test_no_unfiltered_report_for_limited_user(client_for, monkeypatch, fake):
    from app.modules.iam.rbac_repository import RbacRepository

    monkeypatch.setattr(RbacRepository, "resolve_user_data_scope", lambda *a, **k: {"one"})
    client = client_for(user(VIEW, EXPORT))
    for path in [*READS, f"{BASE}/items/export?{QUERY}"]:
        assert client.get(path).status_code == 403
    assert not fake
