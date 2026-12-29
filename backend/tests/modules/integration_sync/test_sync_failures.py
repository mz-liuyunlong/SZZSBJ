from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.integration_sync.models import IntegrationSyncRun
from app.modules.integration_sync.patrol_prompt import PATROL_PROMPT

PATH = "/api/integrations/sync-failures"
WINDOW = {"from_at": "2026-12-28T00:00:00Z", "to_at": "2026-12-29T00:00:00Z"}
NOW = datetime(2026, 12, 28, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def app():
    return create_app()


@pytest.fixture()
def patrol(app):
    db = MagicMock(spec=Session)
    principal = Principal(
        user_id="synthetic", permissions=frozenset({"page:data-center:task-center:view"})
    )
    app.dependency_overrides[get_optional_principal] = lambda: principal
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"permitted"})
    app.dependency_overrides[get_db_session] = lambda: db
    yield TestClient(app), db
    app.dependency_overrides.clear()


def test_readonly_scoped_projection_and_categories(patrol):
    client, db = patrol
    db.scalar.return_value = 9
    db.scalars.return_value.all.return_value = [
        IntegrationSyncRun(
            id=UUID(int=i),
            provider="lingxing",
            interface_key="productList",
            status="succeeded" if i == 3 else "failed",
            work_items_failed=1,
            work_items_succeeded=int(i == 4),
            error_code=code,
            error_message="private-detail",
            source_account_ref="permitted",
            finished_at=None if i == 1 else NOW,
            created_at=NOW,
            retry_of_run_id=UUID(int=1) if i == 2 else None,
        )
        for i, code in enumerate(["untrusted-code", "SYNC_EXECUTION_TIMEOUT", None, None], start=1)
    ]
    response = client.get(PATH, params={**WINDOW, "page": 2, "page_size": 4})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] and body["request_id"]
    assert body["meta"]["total"] == 9 and body["meta"]["page"] == 2
    rows = body["data"]["items"]
    assert [r["category"] for r in rows] == ["failed", "timeout", "partial", "partial"]
    assert rows[0]["time_source"] == "created_at"
    assert rows[1]["retry_of_run_id"] == rows[0]["run_id"]
    for private in ("private-detail", "untrusted-code", "permitted", "error_message"):
        assert private not in response.text
    for call in (db.scalar, db.scalars):
        compiled = call.call_args.args[0].compile(dialect=postgresql.dialect())
        sql = str(compiled)
        assert "source_account_ref IN" in sql and ["permitted"] in compiled.params.values()
        assert "error_message" not in sql and "requested_by" not in sql
        assert "coalesce(" in sql and " >= " in sql and " < " in sql
        assert "work_items_failed >" in sql and "status =" in sql
    assert "ORDER BY" in sql and "LIMIT" in sql and "OFFSET" in sql
    db.commit.assert_not_called()
    db.flush.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        {"from_at": "2026-12-28T00:00:00"},
        {"from_at": WINDOW["to_at"]},
        {"to_at": "2026-12-29T00:00:01Z"},
        {"page_size": 101},
        {"page": 0},
        {"source_account_ref": "other"},
    ],
)
def test_rejects_unbounded_or_invalid_queries(patrol, bad):
    client, db = patrol
    assert client.get(PATH, params={**WINDOW, **bad}).status_code == 422
    db.scalars.assert_not_called()


def test_permission_and_scope(app, patrol):
    client, db = patrol
    del app.dependency_overrides[require_source_account_scope]
    assert client.get(PATH, params=WINDOW).status_code == 403
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"permitted"})
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="synthetic", permissions=frozenset({"other"})
    )
    assert client.get(PATH, params=WINDOW).status_code == 403
    app.dependency_overrides[get_optional_principal] = lambda: None
    assert client.get(PATH, params=WINDOW).status_code == 401
    # Resolving the authorized account universe may read configs, never run records.
    db.scalar.assert_not_called()
    for call in db.scalars.call_args_list:
        assert "gov_integration_sync_runs" not in str(call.args[0])


def test_openapi_and_empty_result(app, patrol):
    client, db = patrol
    route = app.openapi()["paths"][PATH]
    assert set(route) == {"get"}
    assert PATROL_PROMPT in route["get"]["description"]
    db.scalar.return_value = 0
    db.scalars.return_value.all.return_value = []
    body = client.get(PATH, params=WINDOW).json()
    assert body["data"] == {"items": []} and body["meta"]["total"] == 0
