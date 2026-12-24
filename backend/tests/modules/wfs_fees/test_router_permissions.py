"""WFS 费用接口的权限：看要页面权限，导入 / 调整要各自的动作权限。不需要数据库。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.db.session import get_db_session
from app.main import create_app
from app.modules.wfs_fees import router as wfs_router

READ = "page:finance:wfs-fees:view"
IMPORT = "action:finance:wfs-fees:import"
ADJUST = "action:finance:wfs-fees:adjust"
SYNC = "action:finance:wfs-fees:sync"
LINE = uuid4()
ENDPOINTS = [
    ("GET", "/api/finance/wfs-fees/fee-types"),
    ("GET", "/api/finance/wfs-fees/periods/reconciliation"),
    ("GET", "/api/finance/wfs-fees/periods"),
    ("GET", "/api/finance/wfs-fees/lines"),
    ("GET", "/api/finance/wfs-fees/summary"),
    ("GET", "/api/finance/wfs-fees/checks"),
    ("GET", "/api/finance/wfs-fees/files"),
    ("POST", "/api/finance/wfs-fees/imports"),
    ("POST", f"/api/finance/wfs-fees/lines/{LINE}/adjust"),
    ("POST", "/api/finance/wfs-fees/checks/verify"),
    ("GET", "/api/finance/wfs-fees/report-sync"),
    ("POST", "/api/finance/wfs-fees/report-sync"),
    ("GET", "/api/finance/wfs-fees/report-sync/jobs"),
]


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
def test_anonymous_gets_401(client_for, method: str, path: str) -> None:
    assert client_for(None).request(method, path).status_code == 401


@pytest.mark.parametrize(("method", "path"), ENDPOINTS)
def test_other_finance_users_get_403(client_for, method: str, path: str) -> None:
    assert client_for(user("page:finance:cash-flow:view")).request(method, path).status_code == 403


def test_view_permission_reads_but_cannot_import_or_adjust(client_for, monkeypatch) -> None:
    monkeypatch.setattr(wfs_router.reader, "list_lines", lambda *a, **k: ([], 0))
    monkeypatch.setattr(wfs_router.reader, "list_checks", lambda *a, **k: [])
    monkeypatch.setattr(wfs_router.reader, "list_periods", lambda *a, **k: [])
    client = client_for(user(READ))
    for endpoint in ("periods", "lines", "summary", "checks", "files", "periods/reconciliation"):
        assert client.get(f"/api/finance/wfs-fees/{endpoint}").status_code == 403
    monkeypatch.setattr(
        wfs_router.period_read.RbacRepository,
        "resolve_user_data_scope",
        lambda *a, **k: {"primary"} if k["scope_type"] == "source_account" else {"1"},
    )
    client = client_for(
        Principal(user_id="1", permissions=frozenset({READ, wfs_router.period_read.AMOUNTS}))
    )
    assert client.get("/api/finance/wfs-fees/fee-types").status_code == 200
    assert client.get("/api/finance/wfs-fees/lines").json()["data"]["total"] == 0
    assert client.get("/api/finance/wfs-fees/checks").status_code == 200
    assert client.get("/api/finance/wfs-fees/periods").json()["data"]["items"] == []
    assert client.post("/api/finance/wfs-fees/imports", content=b"x").status_code == 403
    assert (
        client.post(
            f"/api/finance/wfs-fees/lines/{LINE}/adjust", json={"kind": "company", "reason": "r"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/finance/wfs-fees/checks/verify",
            json={"store_id": "1", "report_key": "k", "fee_type": "t", "reason": "r"},
        ).status_code
        == 403
    )


def test_import_permission_rejects_empty_and_oversized_bodies(client_for) -> None:
    client = client_for(user(IMPORT, READ))
    assert client.post("/api/finance/wfs-fees/imports", content=b"").status_code == 422
    too_big = client.post(
        "/api/finance/wfs-fees/imports",
        content=b"x",
        headers={"content-length": str(20 * 1024 * 1024)},
    )
    assert too_big.status_code == 413
    bad_zip = client.post("/api/finance/wfs-fees/imports", content=b"PK\x03\x04broken")
    assert bad_zip.status_code == 422
    assert bad_zip.json()["error"]["code"] == "WFS_FEE_BAD_ZIP"


def test_adjust_validation(client_for) -> None:
    client = client_for(user(READ, ADJUST, "action:finance:wfs-fees:check-verify"))
    assert (
        client.post(
            f"/api/finance/wfs-fees/lines/{LINE}/adjust", json={"kind": "verified", "reason": "r"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/finance/wfs-fees/lines/{LINE}/adjust", json={"kind": "company", "reason": ""}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/finance/wfs-fees/checks/verify",
            json={"store_id": "abc", "report_key": "k", "fee_type": "t", "reason": "r"},
        ).status_code
        == 422
    )


def _sync_status(**changes):
    from app.modules.wfs_fees.schemas import WfsReportSyncStatus

    base = {
        "enabled": True,
        "stores": ["ZZ1"],
        "planned": [{"report_type": "SETTLEMENT", "count": 1}],
        "skipped_today": [],
        "running": False,
        "last_run": None,
        "active_jobs": 0,
        "failed_7d": 0,
        "not_ready": [],
    }
    return WfsReportSyncStatus.model_validate({**base, **changes})


def test_view_permission_reads_pull_status_and_records_but_cannot_pull(
    client_for, monkeypatch
) -> None:
    from app.modules.wfs_fees.schemas import WfsReportJobListData

    seen: dict[str, object] = {}

    def jobs(session, **kwargs):
        seen.update(kwargs)
        return WfsReportJobListData(items=[], total=0, page=1, page_size=50)

    monkeypatch.setattr(
        wfs_router.report_page, "sync_status", lambda session, **kwargs: _sync_status()
    )
    monkeypatch.setattr(wfs_router.report_page, "list_jobs", jobs)
    client = client_for(user(READ))
    assert client.get("/api/finance/wfs-fees/report-sync").status_code == 403
    monkeypatch.setattr(wfs_router.period_read, "allowed_stores", lambda *args: ["1"])
    assert client.get("/api/finance/wfs-fees/report-sync").json()["data"]["stores"] == ["ZZ1"]
    response = client.get(
        "/api/finance/wfs-fees/report-sync/jobs?store_code=ZZ1,ZZ2&status=failed,pii_blocked"
    )
    assert response.status_code == 200
    assert seen["store_codes"] == ["ZZ1", "ZZ2"] and seen["statuses"] == ["failed", "pii_blocked"]
    assert client.get("/api/finance/wfs-fees/report-sync/jobs?status=DROP;").status_code == 422
    assert client.get("/api/finance/wfs-fees/report-sync/jobs?page_size=101").status_code == 422
    assert client.post("/api/finance/wfs-fees/report-sync").status_code == 403


def test_sync_permission_pulls_and_business_refusals_keep_their_codes(
    client_for, monkeypatch
) -> None:
    from app.modules.wfs_fees.service import WfsFeeError

    monkeypatch.setattr(wfs_router.backfill, "full_pull_allowed", lambda *_: True)
    calls: list[str] = []

    def start(session, *, actor, request_id):
        calls.append(actor)
        return _sync_status(running=True, started=True)

    monkeypatch.setattr(wfs_router.report_page, "start_pull", start)
    client = client_for(user(READ, SYNC))
    monkeypatch.setattr(wfs_router.period_read, "allowed_stores", lambda *args: ["1"])
    assert client.post("/api/finance/wfs-fees/report-sync").status_code == 403
    assert not calls
    monkeypatch.setattr(wfs_router.period_read, "allowed_stores", lambda *args: None)
    response = client.post("/api/finance/wfs-fees/report-sync")
    assert response.status_code == 202 and response.json()["data"]["started"] is True
    assert calls == ["u1"]

    def refuse(session, *, actor, request_id):
        raise WfsFeeError("WFS_REPORT_NOTHING_TO_PULL", "现在没有要新拉的报表", 409)

    monkeypatch.setattr(wfs_router.report_page, "start_pull", refuse)
    refused = client.post("/api/finance/wfs-fees/report-sync")
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "WFS_REPORT_NOTHING_TO_PULL"
