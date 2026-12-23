"""Each new-product view requires its own grant, even with a valid account scope."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.new_products import tracking_read
from app.modules.new_products.permissions import PERFORMANCE_VIEW, TRACKING_VIEW
from app.modules.new_products.read_source import (
    get_new_product_read_session,
    require_new_product_scope,
)
from app.modules.new_products.service import NewProductService


@pytest.mark.parametrize(
    ("grants", "statuses"),
    [
        ((), (403, 403)),
        ((PERFORMANCE_VIEW,), (200, 403)),
        ((TRACKING_VIEW,), (403, 200)),
        (("*",), (200, 200)),
    ],
)
def test_reads_require_the_matching_page(monkeypatch, grants, statuses):
    from app.modules.new_products import evaluation_workflow, remark_service

    app = create_app()
    principal = Principal(user_id="26", permissions=frozenset(grants))
    app.dependency_overrides[get_optional_principal] = lambda: principal
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    app.dependency_overrides[get_new_product_read_session] = lambda: MagicMock()
    app.dependency_overrides[require_new_product_scope] = lambda: frozenset({"account-a"})
    monkeypatch.setattr(NewProductService, "list", lambda *_: {"items": []})
    monkeypatch.setattr(evaluation_workflow, "decorate_page", lambda _db, data: data)
    monkeypatch.setattr(remark_service, "attach_page", lambda _db, data, _scope: data)
    monkeypatch.setattr(tracking_read, "detail_list", lambda *_args, **_kwargs: {"items": []})
    client = TestClient(app)

    for path, expected in zip(("listings", "tracking/listings"), statuses, strict=True):
        assert client.get(f"/api/new-products/{path}").status_code == expected
