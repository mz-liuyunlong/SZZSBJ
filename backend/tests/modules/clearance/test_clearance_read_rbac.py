"""Clearance page access is independent from Listing and approval workbench access."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.clearance import service
from app.modules.integration_sync.dependencies import require_source_account_scope


@pytest.mark.parametrize(
    ("permissions", "expected"),
    [
        ((), 403),
        (("page:products:listing-management:view",), 403),
        (("page:data-center:approval-workspace:view",), 403),
        (("page:products:clearance-center:view",), 200),
        (("*",), 200),
    ],
)
def test_clearance_list_requires_its_page_grant(monkeypatch, permissions, expected):
    app = create_app()
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="26", permissions=frozenset(permissions)
    )
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"account-a"})
    search = MagicMock(return_value={"items": [], "total": 0})
    monkeypatch.setattr(service, "search_listings", search)

    response = TestClient(app).get("/api/clearance/listings")

    assert response.status_code == expected
    if expected == 200:
        assert search.call_args.args[1] == frozenset({"account-a"})
    else:
        search.assert_not_called()
