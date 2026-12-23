"""The approval workspace must never assume every viewer is a product reviewer."""

from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.approvals import router
from app.modules.approvals.schemas import ApprovalListData
from app.modules.integration_sync.dependencies import require_source_account_scope


@pytest.mark.parametrize("can_review", [False, True])
def test_workbench_list_detail_and_summary_use_current_review_grant(monkeypatch, can_review):
    keys = {"page:data-center:approval-workspace:view"}
    if can_review:
        keys.add("action:products:new-product-analysis:review")
    app = create_app()
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="26", permissions=frozenset(keys)
    )
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"account-a"})
    service = MagicMock()
    service.list_requests.return_value = (ApprovalListData(items=[]), 0)
    service.summary.return_value = {
        "pending": 0,
        "approved": 0,
        "high_risk": 0,
        "info_required": 0,
        "legacy_unverified": 0,
    }
    monkeypatch.setattr(router, "ApprovalService", lambda _: service)
    service.detail.side_effect = ApiError(code="NOT_FOUND", status_code=404)
    client = TestClient(app)

    assert client.get("/api/approvals").status_code == 200
    assert client.get("/api/approvals/summary").status_code == 200
    approval = UUID(int=1)
    assert client.get(f"/api/approvals/{approval}").status_code == 404
    for call in (
        service.list_requests.call_args,
        service.summary.call_args,
        service.detail.call_args,
    ):
        assert call.kwargs["np_may_review"] is can_review


@pytest.mark.parametrize("granted", [False, True])
def test_purchase_decision_uses_its_own_review_grant(monkeypatch, granted):
    from app.modules.new_products import replenishment
    from app.modules.new_products.service import NewProductService

    keys = {"page:data-center:approval-workspace:view"}
    if granted:
        keys.add("action:products:new-product-analysis:review")
    app = create_app()
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="26", permissions=frozenset(keys)
    )
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"account-a"})
    decide = MagicMock(return_value={})
    monkeypatch.setattr(replenishment, "find", lambda *_: None)
    monkeypatch.setattr(NewProductService, "decide_purchase", decide)
    approval = UUID(int=1)
    response = TestClient(app).post(
        f"/api/approvals/new-products/purchases/{approval}/decision",
        json={"decision": "rejected", "note": "Synthetic rejection", "expected_version": 1},
    )
    assert response.status_code == (200 if granted else 403)
    if granted:
        assert decide.call_args.args[0] == frozenset({"account-a"})
    else:
        decide.assert_not_called()
