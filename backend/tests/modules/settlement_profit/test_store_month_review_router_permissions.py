"""结算利润 SP-2 接口的权限与错误码（不需要数据库，方案用例 18）。

看：页面权限；指定商品 / 备注 / 撤销：adjust；初审：review1；终审：review2；
写接口都要 Idempotency-Key。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date, datetime
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.db.session import get_db_session
from app.main import create_app
from app.modules.settlement_profit.store_month import review
from app.modules.settlement_profit.store_month import router as sp_router
from app.modules.settlement_profit.store_month.review_schemas import (
    AdjustmentResult,
    AdjustmentRow,
    AdjustmentsData,
    ReviewItemResult,
    ReviewResultData,
    StoreItemsData,
)
from app.modules.settlement_profit.store_month.service import StoreMonthError

BASE = "/api/finance/settlement-profit"
READ = "page:finance:settlement-profit:view"
ADJUST = "action:finance:settlement-profit:adjust"
REVIEW1 = "action:finance:settlement-profit:review1"
REVIEW2 = "action:finance:settlement-profit:review2"
ID = str(uuid4())
REVIEW_BODY = {"items": [{"id": ID, "expected_version": 1}], "stage": "first", "decision": "pass"}
ADJUST_BODY = {
    "store_item_id": ID,
    "kind": "assign_item",
    "target_item_id": "111",
    "reason": "按运营说的商品",
    "expected_version": 1,
}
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


def _row() -> AdjustmentRow:
    return AdjustmentRow(
        id=uuid4(),
        store_id="1",
        bill_month=date(2026, 10, 1),
        period_key="p",
        line_key="l",
        kind="assign_item",
        target_item_id="111",
        action=None,
        note=None,
        reason="r",
        status="active",
        review_status="pending_first",
        version=1,
        actor_id="u1",
        created_at=datetime(2026, 12, 15),
        revoked_by=None,
        revoked_at=None,
        revoke_reason=None,
        last_action=None,
    )


@pytest.fixture
def fake_service(monkeypatch):
    seen: dict[str, object] = {}

    def fake_review(session, target, payload, **kw):
        seen["review"] = (target, payload.stage, kw["actor_role"], kw["idempotency_key"])
        return ReviewResultData(
            items=[
                ReviewItemResult(
                    id=payload.ids[0], ok=True, review_status="first_passed", version=2
                )
            ],
            succeeded=1,
            failed=0,
        )

    def fake_create(session, payload, **kw):
        seen["create"] = (payload.kind, kw["idempotency_key"])
        return AdjustmentResult(adjustment=_row(), store_item_version=2, recalc_status="calculated")

    def fake_revoke(session, adjustment_id, payload, **kw):
        seen["revoke"] = (str(adjustment_id), payload.reason)
        return AdjustmentResult(adjustment=_row(), store_item_version=3, recalc_status="calculated")

    monkeypatch.setattr(sp_router.review, "review", fake_review)
    monkeypatch.setattr(sp_router.review, "create_adjustment", fake_create)
    monkeypatch.setattr(sp_router.review, "revoke_adjustment", fake_revoke)
    monkeypatch.setattr(
        sp_router.review,
        "list_store_items",
        lambda session, **kw: StoreItemsData(items=[], total=0, page=1, page_size=100),
    )
    monkeypatch.setattr(
        sp_router.review, "list_adjustments", lambda session, **kw: AdjustmentsData(items=[])
    )
    return seen


ENDPOINTS = [
    ("GET", f"{BASE}/store-items?bill_month=2026-10-01", None),
    ("GET", f"{BASE}/adjustments?bill_month=2026-10-01", None),
    ("POST", f"{BASE}/store-items/review", REVIEW_BODY),
    ("POST", f"{BASE}/adjustments/review", REVIEW_BODY),
    ("POST", f"{BASE}/adjustments", ADJUST_BODY),
    ("POST", f"{BASE}/adjustments/{ID}/revoke", {"reason": "x", "expected_version": 1}),
]


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_anonymous_401_and_other_finance_users_403(client_for, fake_service, method, path, body):
    assert client_for(None).request(method, path, json=body, headers=KEY).status_code == 401
    other = client_for(user("page:finance:order-review:view"))
    assert other.request(method, path, json=body, headers=KEY).status_code == 403


def test_view_reads_but_cannot_review_or_adjust(client_for, fake_service):
    client = client_for(user(READ))
    assert (
        client.get(f"{BASE}/store-items?bill_month=2026-10-01&kind=discount_back").status_code
        == 200
    )
    assert client.get(f"{BASE}/adjustments?bill_month=2026-10-01").status_code == 200
    assert client.get(f"{BASE}/store-items?bill_month=2026-10-01&kind=X;").status_code == 422
    assert (
        client.post(f"{BASE}/store-items/review", json=REVIEW_BODY, headers=KEY).status_code == 403
    )
    assert client.post(f"{BASE}/adjustments", json=ADJUST_BODY, headers=KEY).status_code == 403


def test_review1_only_first_stage_review2_only_final(client_for, fake_service):
    first = client_for(user(READ, REVIEW1))
    ok = first.post(f"{BASE}/store-items/review", json=REVIEW_BODY, headers=KEY)
    assert ok.status_code == 200 and fake_service["review"] == ("store_item", "first", REVIEW1, "k")
    final_body = {**REVIEW_BODY, "stage": "final"}
    assert first.post(f"{BASE}/store-items/review", json=final_body, headers=KEY).status_code == 403
    final = client_for(user(READ, REVIEW2))
    assert final.post(f"{BASE}/adjustments/review", json=final_body, headers=KEY).status_code == 200
    assert fake_service["review"][0:3] == ("adjustment", "final", REVIEW2)
    assert (
        final.post(f"{BASE}/adjustments/review", json=REVIEW_BODY, headers=KEY).status_code == 403
    )


def test_adjust_creates_and_revokes_and_needs_idempotency_key(client_for, fake_service):
    client = client_for(user(READ, ADJUST))
    assert client.post(f"{BASE}/adjustments", json=ADJUST_BODY).status_code == 422
    made = client.post(f"{BASE}/adjustments", json=ADJUST_BODY, headers=KEY)
    assert made.status_code == 200 and fake_service["create"] == ("assign_item", "k")
    bad = client.post(f"{BASE}/adjustments", json={**ADJUST_BODY, "action": "other"}, headers=KEY)
    assert bad.status_code == 422
    revoke = f"{BASE}/adjustments/{ID}/revoke"
    assert client.post(revoke, json={"reason": "x", "expected_version": 1}).status_code == 422
    done = client.post(revoke, json={"reason": "指错了", "expected_version": 1}, headers=KEY)
    assert done.status_code == 200 and fake_service["revoke"] == (ID, "指错了")


def test_service_errors_map_to_their_codes(client_for, monkeypatch):
    for status, code in (
        (409, review.ERR_STALE_VERSION),
        (409, review.ERR_ADJUSTMENT_EXISTS),
        (422, review.ERR_TARGET_UNKNOWN),
        (409, review.ERR_MONTH_CLOSED),
    ):

        def fail(session, payload, *, status=status, code=code, **kw):
            raise StoreMonthError(status, code, "x")

        monkeypatch.setattr(sp_router.review, "create_adjustment", fail)
        response = client_for(user(READ, ADJUST)).post(
            f"{BASE}/adjustments", json=ADJUST_BODY, headers=KEY
        )
        assert response.status_code == status and response.json()["error"]["code"] == code


def test_review_body_needs_versions_and_refuses_duplicate_rows(client_for, fake_service):
    """终审 P1：审核请求逐行带版本。

    旧的 ids 写法、同一行出现两次、版本 < 1 都是 422 VALIDATION_ERROR。"""
    client = client_for(user(READ, REVIEW1))
    url = f"{BASE}/store-items/review"
    bad_bodies = [
        {"ids": [ID], "stage": "first", "decision": "pass"},
        {**REVIEW_BODY, "items": [{"id": ID}]},
        {**REVIEW_BODY, "items": [{"id": ID, "expected_version": 0}]},
        {
            **REVIEW_BODY,
            "items": [{"id": ID, "expected_version": 1}, {"id": ID, "expected_version": 2}],
        },
    ]
    for body in bad_bodies:
        response = client.post(url, json=body, headers=KEY)
        assert response.status_code == 422, body
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "review" not in fake_service
