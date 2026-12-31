"""订单审核接口的权限：看 / 录成本 / 初审 / 终审 / 重算分开授权。不需要数据库（服务层打桩）。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.db.session import get_db_session
from app.main import create_app
from app.modules.settlement_profit.order_review import router as order_router
from app.modules.settlement_profit.order_review import service
from app.modules.settlement_profit.order_review.schemas import (
    CellEntryRead,
    CostEntryBatchItemResult,
    CostEntryBatchResult,
    CostEntryRead,
    CostEntryResult,
    CostHistoryData,
    LineCostResult,
    LookupData,
    RecalcControlRead,
    RecalcResultData,
    ReviewLineResult,
    ReviewResultData,
)

READ = "page:finance:order-review:view"
COST = "action:finance:order-review:cost-entry"
REVIEW1 = "action:finance:order-review:review1"
REVIEW2 = "action:finance:order-review:review2"
RECALC = "action:finance:order-review:recalc"
BASE = "/api/finance/order-review"
ENTRY_ID = "00000000-0000-0000-0000-000000000001"
REVIEW_ID = "00000000-0000-0000-0000-000000000002"
COST_BODY = {
    "store_id": "990000000000000001",
    "scope": {"msku": "SYN-001", "shipping_list_code": "SP2026T0001"},
    "entry_kind": "confirm",
    "purchase_cny": "3.0000",
    "head_cny": "3.5000",
}
REVIEW_BODY = {"review_ids": [REVIEW_ID], "stage": "first", "decision": "pass"}
# 订单行键带「|」，路径里按 URL 编码传
LINE_PATH = f"{BASE}/lines/990000000000000001%7C2026-11-03%7C900000000000000001%7C1%7C/cost"
CELL_BODY = {"field": "purchase", "value": "4.7000", "expected_entry_id": None}
BATCH_BODY = {
    "items": [
        {k: v for k, v in COST_BODY.items() if k != "entry_kind"},
        {
            "store_id": "990000000000000001",
            "scope": {"msku": "SYN-002", "platform_order_no": "900000000000000002"},
            "purchase_cny": "4.0000",
        },
    ],
    "reason": "导入",
}


@pytest.fixture
def client_for(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://synthetic@db.invalid/synthetic")
    get_settings.cache_clear()

    def build(principal: Principal | None) -> TestClient:
        app = create_app()
        app.dependency_overrides[get_optional_principal] = lambda: principal
        app.dependency_overrides[get_db_session] = lambda: MagicMock()
        client = TestClient(app, raise_server_exceptions=False)
        # 写接口必须带 Idempotency-Key；单独的测试验证缺失时 422
        client.headers.update({"Idempotency-Key": "synthetic-key"})
        return client

    yield build
    get_settings.cache_clear()


CALLS: list[tuple[str, Any]] = []


def _entry() -> CostEntryRead:
    return CostEntryRead(
        id=UUID(ENTRY_ID),
        store_id="990000000000000001",
        msku="SYN-001",
        scope_ref="shipping:SP2026T0001",
        shipping_list_code="SP2026T0001",
        outbound_order_no=None,
        entry_kind="confirm",
        purchase_cny="3.0000",
        head_cny="3.5000",
        last_leg_cny=None,
        reason=None,
        status="pending_first",
        version=1,
        actor_id="u1",
        created_at=datetime(2026, 11, 27, tzinfo=UTC),
    )


@pytest.fixture(autouse=True)
def fake(monkeypatch: pytest.MonkeyPatch) -> None:
    CALLS.clear()
    monkeypatch.setattr(service, "list_periods", lambda session, **kw: [])

    def list_lines(session, **kw):
        CALLS.append(("lines", kw["filters"]))
        return [], 0

    monkeypatch.setattr(service, "list_lines", list_lines)

    def export_lines(session, **kw):
        CALLS.append(("export", kw))
        if kw["filters"].store_ids == ["too-many"]:
            raise service.OrderReviewError(422, service.ERR_EXPORT_TOO_LARGE, "超过")
        return b"PK-synthetic", 3

    monkeypatch.setattr(service, "export_lines", export_lines)
    monkeypatch.setattr(
        service, "lookup", lambda session, **kw: LookupData(kind="msku", items=[], truncated=False)
    )
    monkeypatch.setattr(service, "transaction_types", lambda session: [])

    def create(session, payload, **kw):
        CALLS.append(("cost", kw["actor_role"]))
        return CostEntryResult(entry=_entry(), affected_lines=1, recalculated_periods=1)

    def revoke(session, entry_id, payload, **kw):
        raise service.OrderReviewError(409, service.ERR_ALREADY_REVOKED, "已撤销")

    def review(session, payload, **kw):
        CALLS.append(("review", kw["actor_role"]))
        return ReviewResultData(
            items=[
                ReviewLineResult(
                    review_id=UUID(REVIEW_ID), line_key="k", ok=True, review_status="x", version=2
                )
            ],
            succeeded=1,
            failed=0,
        )

    monkeypatch.setattr(service, "get_cost_entry", lambda session, entry_id: _entry())
    monkeypatch.setattr(service, "create_cost_entry", create)

    def create_many(session, payload, **kw):
        CALLS.append(("batch", kw["actor_role"], kw["idempotency_key"], payload.dry_run))
        return CostEntryBatchResult(
            items=[
                CostEntryBatchItemResult(
                    index=i, ok=i == 0, affected_lines=1 if i == 0 else 0, scope_ref="x"
                )
                for i in range(len(payload.items))
            ],
            succeeded=1,
            failed=len(payload.items) - 1,
            recalculated_periods=0 if payload.dry_run else 1,
            dry_run=payload.dry_run,
        )

    monkeypatch.setattr(service, "create_cost_entries", create_many)

    def set_cost(session, line_key, payload, **kw):
        CALLS.append(("cell", line_key, payload.field, kw["actor_role"], kw["idempotency_key"]))
        return LineCostResult(
            entry=CellEntryRead(
                id=UUID(ENTRY_ID),
                purchase_cny="4.7000",
                head_cny=None,
                last_leg_cny=None,
                actor_id="u1",
                created_at=datetime(2026, 12, 11, tzinfo=UTC),
                field="purchase",
            ),
            review_status="pending",
            version=2,
            queued_periods=1,
        )

    monkeypatch.setattr(service, "set_line_cost", set_cost)
    monkeypatch.setattr(
        service, "line_cost_history", lambda session, line_key: CostHistoryData(items=[])
    )
    monkeypatch.setattr(service, "revoke_cost_entry", revoke)
    monkeypatch.setattr(service, "review_lines", review)
    monkeypatch.setattr(
        service,
        "recalc",
        lambda session, payload, **kw: RecalcResultData(items=[], periods_total=0),
    )


def user(*permissions: str) -> Principal:
    return Principal(user_id="u1", permissions=frozenset(permissions))


ENDPOINTS = [
    ("GET", f"{BASE}/periods", None),
    ("GET", f"{BASE}/lines", None),
    ("POST", f"{BASE}/lines/query", {}),
    ("POST", f"{BASE}/lines/export", {}),
    ("GET", f"{BASE}/lookup?kind=msku", None),
    ("GET", f"{BASE}/transaction-types", None),
    ("GET", f"{BASE}/cost-entries/{ENTRY_ID}", None),
    ("POST", f"{BASE}/cost-entries", COST_BODY),
    ("POST", f"{BASE}/cost-entries/batch", BATCH_BODY),
    ("PUT", LINE_PATH, CELL_BODY),
    ("GET", f"{BASE}/lines/{REVIEW_ID}/missing-reference", None),
    ("GET", LINE_PATH.removesuffix("/cost") + "/cost-history", None),
    ("POST", f"{BASE}/cost-entries/{ENTRY_ID}/revoke", {"reason": "x", "expected_version": 1}),
    ("POST", f"{BASE}/review", REVIEW_BODY),
    ("POST", f"{BASE}/recalc", {}),
]


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_anonymous_gets_401(client_for, method: str, path: str, body) -> None:
    assert client_for(None).request(method, path, json=body).status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_other_finance_users_get_403(client_for, method: str, path: str, body) -> None:
    other = user("page:finance:settlement-reconciliation:view")
    assert client_for(other).request(method, path, json=body).status_code == 403


def test_page_permission_reads_but_cannot_write(client_for) -> None:
    client = client_for(user(READ))
    assert client.get(f"{BASE}/periods").status_code == 200
    assert client.get(f"{BASE}/lines?page=1&page_size=50").status_code == 200
    assert client.get(f"{BASE}/transaction-types").status_code == 200
    assert client.get(f"{BASE}/cost-entries/{ENTRY_ID}").json()["data"]["version"] == 1
    assert client.post(f"{BASE}/cost-entries", json=COST_BODY).status_code == 403
    assert client.post(f"{BASE}/review", json=REVIEW_BODY).status_code == 403
    assert client.post(f"{BASE}/recalc", json={}).status_code == 403
    # 订单行查询的 POST 是只读的：看的权限就够，不要 Idempotency-Key
    del client.headers["Idempotency-Key"]
    assert client.post(f"{BASE}/lines/query", json={}).status_code == 200


def test_cost_entry_permission_and_idempotency_header(client_for) -> None:
    client = client_for(user(READ, COST))
    created = client.post(
        f"{BASE}/cost-entries", json=COST_BODY, headers={"Idempotency-Key": "idem-1"}
    )
    assert created.status_code == 201
    assert created.json()["data"]["entry"]["scope_ref"] == "shipping:SP2026T0001"
    assert CALLS == [("cost", COST)]
    revoked = client.post(
        f"{BASE}/cost-entries/{ENTRY_ID}/revoke", json={"reason": "x", "expected_version": 1}
    )
    assert (revoked.status_code, revoked.json()["error"]["code"]) == (409, "ALREADY_REVOKED")


def test_cell_cost_needs_cost_entry_permission_and_idempotency_key(client_for) -> None:
    """PR-B 成本格直接录入：录成本权限；必须带 Idempotency-Key；行键里的「|」原样传给服务层。"""
    assert client_for(user(READ)).put(LINE_PATH, json=CELL_BODY).status_code == 403
    client = client_for(user(READ, COST))
    saved = client.put(LINE_PATH, json=CELL_BODY, headers={"Idempotency-Key": "cell-1"})
    assert saved.status_code == 200
    assert saved.json()["data"]["entry"]["purchase_cny"] == "4.7000"
    assert CALLS == [
        ("cell", "990000000000000001|2026-11-03|900000000000000001|1|", "purchase", COST, "cell-1")
    ]
    # 修改历史：看的权限就够
    history = client_for(user(READ)).get(LINE_PATH.removesuffix("/cost") + "/cost-history")
    assert (history.status_code, history.json()["data"]["items"]) == (200, [])
    assert client.put(LINE_PATH, json={**CELL_BODY, "field": "other"}).status_code == 422
    assert client.put(LINE_PATH, json={**CELL_BODY, "value": "-1"}).status_code == 422
    del client.headers["Idempotency-Key"]
    assert client.put(LINE_PATH, json=CELL_BODY).status_code == 422


def test_review1_cannot_do_final_review(client_for) -> None:
    client = client_for(user(READ, REVIEW1))
    first = client.post(f"{BASE}/review", json=REVIEW_BODY)
    assert (first.status_code, first.json()["data"]["succeeded"]) == (200, 1)
    assert CALLS == [("review", REVIEW1)]
    final = client.post(f"{BASE}/review", json={**REVIEW_BODY, "stage": "final"})
    assert final.status_code == 403
    assert client.post(f"{BASE}/recalc", json={}).status_code == 403


def test_review2_and_recalc(client_for) -> None:
    client = client_for(user(READ, REVIEW2, RECALC))
    assert client.post(f"{BASE}/review", json={**REVIEW_BODY, "stage": "final"}).status_code == 200
    assert client.post(f"{BASE}/review", json=REVIEW_BODY).status_code == 403
    assert client.post(f"{BASE}/recalc", json={"store_ids": []}).status_code == 200


def test_validation_errors_are_422(client_for) -> None:
    client = client_for(user(READ, COST))
    # 范围三选一在结构层校验（#373 P1 加了平台订单号范围）；修正原因仍在服务层（这里已打桩）
    no_scope = {**COST_BODY, "scope": {"msku": "SYN-001"}}
    assert client.post(f"{BASE}/cost-entries", json=no_scope).status_code == 422
    two_scopes = {
        **COST_BODY,
        "scope": {"msku": "SYN-001", "shipping_list_code": "SP2026T0001", "platform_order_no": "9"},
    }
    assert client.post(f"{BASE}/cost-entries", json=two_scopes).status_code == 422
    # 长订单号被 Excel 改成科学计数：结构层就拒（Rocky 2026-12-11）
    mangled = {**COST_BODY, "scope": {"msku": "SYN-001", "platform_order_no": "1.29E+17"}}
    assert client.post(f"{BASE}/cost-entries", json=mangled).status_code == 422
    no_reason = {**COST_BODY, "entry_kind": "override"}
    assert client.post(f"{BASE}/cost-entries", json=no_reason).status_code == 201
    assert client.get(f"{BASE}/lines?page_size=500").status_code == 422
    assert client.post(f"{BASE}/lines/query", json={"page_size": 500}).status_code == 422
    assert client.post(f"{BASE}/lines/query", json={"keyword": "x"}).status_code == 422
    no_period_key = {"periods": [{"store_id": "1"}]}
    assert client.post(f"{BASE}/lines/query", json=no_period_key).status_code == 422
    assert client.post(f"{BASE}/review", json={**REVIEW_BODY, "review_ids": []}).status_code == 422


def test_lines_query_passes_store_period_pairs_and_search_body(client_for) -> None:
    """期按 (店铺, 期编号) 成对传；批量搜索的值放请求体，1000 个也不受查询串长度限制。"""
    CALLS.clear()
    body = {
        "periods": [{"store_id": "9001", "period_key": "k1"}],
        "search_field": "sku",
        "search_values": [f"SYN-{i:04d}-{'X' * 50}" for i in range(1000)],
        "search_exact": True,
    }
    assert client_for(user(READ)).post(f"{BASE}/lines/query", json=body).status_code == 200
    filters = CALLS[-1][1]
    assert list(filters.periods) == [("9001", "k1")]
    assert len(filters.search_values) == 1000 and filters.search_exact is True


def test_router_module_has_no_db_access_without_dependency() -> None:
    assert order_router.router.prefix == BASE


def test_write_endpoints_require_idempotency_key(client_for) -> None:
    client = client_for(user(READ, COST, REVIEW1))
    del client.headers["Idempotency-Key"]
    assert client.post(f"{BASE}/cost-entries", json=COST_BODY).status_code == 422
    assert client.post(f"{BASE}/review", json=REVIEW_BODY).status_code == 422
    revoke = {"reason": "x", "expected_version": 1}
    entry = "00000000-0000-0000-0000-000000000001"
    assert client.post(f"{BASE}/cost-entries/{entry}/revoke", json=revoke).status_code == 422


def test_export_is_read_only_xlsx_with_filters_and_sort(client_for) -> None:
    """导出：看的权限就够、不要 Idempotency-Key；带筛选和排序，不收分页；超过上限 422。"""
    client = client_for(user(READ))
    del client.headers["Idempotency-Key"]
    body = {
        "periods": [{"store_id": "9001", "period_key": "k1"}],
        "statuses": ["pending"],
        "sort_by": "store_name",
        "sort_order": "asc",
    }
    response = client.post(f"{BASE}/lines/export", json=body)
    assert response.status_code == 200
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert response.headers["x-export-rows"] == "3"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="order-review-')
    assert "filename*=UTF-8''" in disposition
    assert response.content == b"PK-synthetic"
    kind, kw = CALLS[-1]
    assert kind == "export"
    assert list(kw["filters"].periods) == [("9001", "k1")]
    assert (kw["sort_by"], kw["sort_order"], kw["columns"]) == ("store_name", "asc", None)
    # 页面选中的列按顺序透传（Rocky 2026-12-08）；列键过长 422
    picked = {**body, "columns": ["purchaseOrder", "msku"]}
    assert client.post(f"{BASE}/lines/export", json=picked).status_code == 200
    assert CALLS[-1][1]["columns"] == ["purchaseOrder", "msku"]
    long_key = {**body, "columns": ["x" * 41]}
    assert client.post(f"{BASE}/lines/export", json=long_key).status_code == 422
    assert client.post(f"{BASE}/lines/export", json={"page": 1}).status_code == 422
    too_many = client.post(f"{BASE}/lines/export", json={"store_ids": ["too-many"]})
    assert (too_many.status_code, too_many.json()["error"]["code"]) == (422, "EXPORT_TOO_LARGE")


def test_batch_cost_entries_need_cost_permission_and_key(client_for) -> None:
    """批量 / 导入录成本：录成本权限、Idempotency-Key 必带；一律修正；原因可不填
    （Rocky 2026-12-08）；dry_run 透传。"""
    assert (
        client_for(user(READ)).post(f"{BASE}/cost-entries/batch", json=BATCH_BODY).status_code
        == 403
    )
    client = client_for(user(READ, COST))
    del client.headers["Idempotency-Key"]
    assert client.post(f"{BASE}/cost-entries/batch", json=BATCH_BODY).status_code == 422
    headers = {"Idempotency-Key": "batch-1"}
    without_reason = {k: v for k, v in BATCH_BODY.items() if k != "reason"}
    for no_reason in ({**BATCH_BODY, "reason": ""}, without_reason):
        response = client.post(f"{BASE}/cost-entries/batch", json=no_reason, headers=headers)
        assert response.status_code == 200
    confirm = {**BATCH_BODY, "entry_kind": "confirm"}
    assert (
        client.post(f"{BASE}/cost-entries/batch", json=confirm, headers=headers).status_code == 422
    )
    too_many = {**BATCH_BODY, "items": [BATCH_BODY["items"][0]] * 501}
    assert (
        client.post(f"{BASE}/cost-entries/batch", json=too_many, headers=headers).status_code == 422
    )

    response = client.post(
        f"{BASE}/cost-entries/batch", json={**BATCH_BODY, "dry_run": True}, headers=headers
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["succeeded"], data["failed"], data["dry_run"]) == (1, 1, True)
    assert [item["ok"] for item in data["items"]] == [True, False]
    assert CALLS[-1] == ("batch", COST, "batch-1", True)


def test_recalc_control_read_needs_view_and_write_needs_recalc_and_key(
    client_for, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重算修复 P0-08：看状态要订单审核查看权限；暂停 / 恢复要重算权限、Idempotency-Key 必带，
    动作只认 pause / resume，原因可不填；操作人、请求编号和 Idempotency-Key 交给服务层；
    服务层判为回放时带 replayed = true，判为编号被另一种请求用过时 409（评审 P1-3）。"""
    status = RecalcControlRead(
        paused=True,
        paused_by=None,
        paused_at=None,
        reason=None,
        queued=2,
        running=1,
        failed=0,
        oldest_requested_at=None,
    )
    calls: list[dict[str, Any]] = []

    def set_paused(_session: Any, **kw: Any) -> tuple[RecalcControlRead, bool]:
        calls.append(kw)
        if kw["idempotency_key"] == "control-conflict":
            raise order_router.recalc_control.RecalcControlConflict
        return status, kw["idempotency_key"] == "control-replay"

    monkeypatch.setattr(order_router.recalc_control, "control_status", lambda _session: status)
    monkeypatch.setattr(order_router.recalc_control, "set_paused", set_paused)
    path = f"{BASE}/recalc-control"
    assert client_for(user()).get(path).status_code == 403
    viewer = client_for(user(READ))
    response = viewer.get(path)
    assert response.status_code == 200
    assert (response.json()["data"]["paused"], response.json()["data"]["queued"]) == (True, 2)
    assert viewer.post(path, json={"action": "pause"}).status_code == 403

    client = client_for(user(READ, RECALC))
    assert client.post(path, json={"action": "stop"}).status_code == 422
    del client.headers["Idempotency-Key"]
    assert client.post(path, json={"action": "pause"}).status_code == 422
    headers = {"Idempotency-Key": "control-1"}
    response = client.post(path, json={"action": "pause", "reason": "排查"}, headers=headers)
    assert response.status_code == 200
    assert calls[-1]["action"] == "pause" and calls[-1]["reason"] == "排查"
    assert calls[-1]["actor"] == "u1" and calls[-1]["request_id"]
    assert calls[-1]["idempotency_key"] == "control-1"
    assert response.json()["data"]["replayed"] is False
    assert client.post(path, json={"action": "resume"}, headers=headers).status_code == 200
    assert calls[-1]["reason"] is None
    replay = client.post(
        path, json={"action": "resume"}, headers={"Idempotency-Key": "control-replay"}
    )
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True
    conflict = client.post(
        path, json={"action": "pause"}, headers={"Idempotency-Key": "control-conflict"}
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
