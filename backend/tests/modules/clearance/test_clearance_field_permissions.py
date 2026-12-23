"""Field-permission matrix for the WFS Clearance Center read APIs.

The existing canonical Daily Sales / Order Profit field permission keys are
reused; no new permission key is invented.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.clearance import field_access, hybrid_v28, service
from app.modules.integration_sync.dependencies import require_source_account_scope

GROSS = field_access.ORDER_PROFIT_GROSS_PROFIT_PERMISSION
MARGIN = field_access.ORDER_PROFIT_PROFIT_MARGIN_PERMISSION


def _access(*permissions: str) -> field_access.ClearanceFieldAccess:
    return field_access.ClearanceFieldAccess.from_permissions(permissions)


def _snapshot() -> dict:
    return {
        "item_id": "I1",
        "risk": "high",
        "available": 10,
        "metrics": {
            "wfs_available": 10,
            "sales_30d": 30.0,
            "sales_7d": 7.0,
            "revenue_30d_usd": 100.0,
            "profit_30d_usd": 12.5,
            "margin_30d_percent": 12.5,
            "ad_spend_30d_usd": 3.5,
            "ad_ratio_30d_percent": 3.5,
            "unit_inventory_cost_usd": 2.5,
            "unit_full_sale_cost_usd": 3.0,
            "unit_margin_usd": 1.0,
            "capital_at_cost_usd": 25.0,
            "capital_purchase_first_leg_usd": 20.0,
            "purchase_unit_cost_usd": 2.0,
            "first_leg_unit_cost_usd": 0.5,
            "wfs_fee_unit_usd": 0.2,
            "storage_fee_allocated_unit_usd": 0.1,
            "daily_storage_unit_fee_usd": 0.05,
            "store_commission_rate": 0.15,
            "commission_unit_usd": 0.3,
            "known_sale_unit_cost_ex_storage_usd": 2.8,
            "suggested_floor_price_usd": 2.1,
            "returns_30d": 2.0,
            "return_rate_30d_percent": 6.7,
            "sellout_days": 30.0,
            "rating": 4.5,
            "review_count": 20,
        },
        "signals": [
            {"kind": "profit", "reason": "30天利润率低于8%"},
            {"kind": "sales_decline", "reason": "近7天销量较前7天下降至少20%"},
        ],
        "reasons": ["预计售罄30天，达到高风险180天", "库存资金占用较高（仅影响优先级）"],
        "priority_reasons": ["库存资金占用较高"],
        "rule_hits": [
            {
                "code": "margin_30d",
                "name": "30天利润率偏低",
                "status": "hit",
                "actual_value": 12.5,
                "threshold": {"operator": "<", "value": 8, "unit": "%"},
                "explanation": "实际值达到已配置条件",
            },
            {
                "code": "loss_7d_14d",
                "name": "近7天/14天持续亏损",
                "status": "hit",
                "actual_value": {"profit_7d_usd": -1.0, "profit_14d_usd": -2.0},
                "threshold": {"profit_7d_usd": "< 0", "profit_14d_usd": "< 0"},
                "explanation": "实际值达到已配置条件",
            },
            {
                "code": "inventory_capital",
                "name": "库存资金占用",
                "status": "hit",
                "actual_value": 25.0,
                "threshold": {"operator": ">=", "value": 500, "unit": "USD"},
                "explanation": "实际值达到已配置条件",
            },
            {
                "code": "ad_ratio_rising",
                "name": "广告占比持续升高",
                "status": "hit",
                "actual_value": {
                    "ad_ratio_7d": 5.0,
                    "ad_ratio_30d": 2.0,
                    "difference_percentage_points": 3.0,
                    "profit_7d_usd": -1.0,
                },
                "threshold": {"increase_points_gte": 1, "profit_7d_usd": "< 0"},
                "explanation": "实际值达到已配置条件",
            },
            {
                "code": "coverage_high",
                "name": "预计售罄：高风险",
                "status": "hit",
                "actual_value": 30,
                "threshold": {"operator": ">=", "value": 180, "unit": "天"},
                "explanation": "实际值达到已配置条件",
            },
        ],
        "risk_summary": {
            "counts": {"high": 1, "medium": 0, "low": 0, "none": 0, "unknown": 0},
            "risk_inventory_cost_usd": 20.0,
            "risk_cost_missing": False,
        },
    }


_SENSITIVE_METRICS = (
    "profit_30d_usd",
    "margin_30d_percent",
    "ad_spend_30d_usd",
    "ad_ratio_30d_percent",
    "unit_inventory_cost_usd",
    "unit_full_sale_cost_usd",
    "unit_margin_usd",
    "capital_at_cost_usd",
    "capital_purchase_first_leg_usd",
    "purchase_unit_cost_usd",
    "first_leg_unit_cost_usd",
    "wfs_fee_unit_usd",
    "storage_fee_allocated_unit_usd",
    "daily_storage_unit_fee_usd",
    "store_commission_rate",
    "commission_unit_usd",
    "known_sale_unit_cost_ex_storage_usd",
    "suggested_floor_price_usd",
)


@pytest.mark.parametrize(
    ("permissions", "gross", "margin", "can_margin"),
    [
        ((), False, False, False),
        ((GROSS,), True, False, False),
        ((MARGIN,), False, True, False),
        ((GROSS, MARGIN), True, True, True),
        (("*",), True, True, True),
    ],
)
def test_field_access_matrix_from_permissions(permissions, gross, margin, can_margin):
    access = _access(*permissions)
    assert access.can_view_gross_profit is gross
    assert access.can_view_profit_margin is margin
    assert access.can_view_margin is can_margin


def test_no_permission_redacts_every_sensitive_metric_but_keeps_sales():
    original = _snapshot()
    before = copy.deepcopy(original)
    result = field_access.redact_listing_snapshot(original, _access())

    for key in _SENSITIVE_METRICS:
        assert result["metrics"][key] is None, key
    # Sales amount/quantity, returns quantity, rating and stock remain visible.
    assert result["metrics"]["sales_30d"] == 30.0
    assert result["metrics"]["revenue_30d_usd"] == 100.0
    assert result["metrics"]["returns_30d"] == 2.0
    assert result["metrics"]["wfs_available"] == 10
    assert result["metrics"]["rating"] == 4.5
    assert result["metrics"]["sellout_days"] == 30.0
    # The caller's payload is not mutated.
    assert original == before


def test_gross_profit_only_hides_margin_and_keeps_profit_formula_inputs():
    result = field_access.redact_listing_snapshot(_snapshot(), _access(GROSS))
    assert result["metrics"]["profit_30d_usd"] == 12.5
    assert result["metrics"]["ad_spend_30d_usd"] == 3.5
    assert result["metrics"]["unit_inventory_cost_usd"] == 2.5
    assert result["metrics"]["capital_at_cost_usd"] == 25.0
    assert result["metrics"]["suggested_floor_price_usd"] == 2.1
    assert result["metrics"]["margin_30d_percent"] is None
    assert result["metrics"]["unit_margin_usd"] is None


def test_margin_only_caller_sees_neither_profit_nor_margin():
    result = field_access.redact_listing_snapshot(_snapshot(), _access(MARGIN))
    for key in _SENSITIVE_METRICS:
        assert result["metrics"][key] is None, key
    assert result["metrics"]["sales_30d"] == 30.0


def test_both_permissions_keep_all_financial_metrics():
    result = field_access.redact_listing_snapshot(_snapshot(), _access(GROSS, MARGIN))
    for key in _SENSITIVE_METRICS:
        assert result["metrics"][key] is not None, key


def test_nested_rule_evidence_and_text_are_redacted_without_gross_profit():
    result = field_access.redact_listing_snapshot(_snapshot(), _access())
    by_code = {hit["code"]: hit for hit in result["rule_hits"]}
    assert by_code["margin_30d"]["actual_value"] is None
    assert by_code["margin_30d"]["status"] == "insufficient"
    assert by_code["loss_7d_14d"]["actual_value"] is None
    assert by_code["inventory_capital"]["actual_value"] is None
    assert by_code["ad_ratio_rising"]["actual_value"] is None
    assert by_code["coverage_high"]["actual_value"] == 30  # non-financial evidence stays
    assert result["risk_summary"]["risk_inventory_cost_usd"] is None
    assert [item["kind"] for item in result["signals"]] == ["sales_decline"]
    assert "库存资金占用较高（仅影响优先级）" not in result["reasons"]
    assert result["priority_reasons"] == []


def test_rule_evidence_restored_with_both_permissions():
    result = field_access.redact_listing_snapshot(_snapshot(), _access(GROSS, MARGIN))
    by_code = {hit["code"]: hit for hit in result["rule_hits"]}
    assert by_code["margin_30d"]["actual_value"] == 12.5
    assert by_code["loss_7d_14d"]["actual_value"]["profit_7d_usd"] == -1.0
    assert by_code["inventory_capital"]["actual_value"] == 25.0
    assert result["risk_summary"]["risk_inventory_cost_usd"] == 20.0
    assert len(result["signals"]) == 2


def test_application_detail_nested_snapshot_and_suggestion_are_redacted():
    detail = {
        "application": {
            "id": "app-1",
            "requested_qty": 5,
            "target_inventory_cost_usd": 100.0,
            "unit_inventory_cost_usd": 2.0,
        },
        "current": _snapshot(),
        "submission_suggestion": {
            "suggested_qty": 5,
            "rule_floor_price_usd": 2.1,
            "snapshot_unit_margin_usd": 1.0,
            "snapshot_available_qty": 10,
        },
    }
    result = field_access.redact_application_detail(detail, _access())
    assert result["application"]["target_inventory_cost_usd"] is None
    assert result["application"]["unit_inventory_cost_usd"] is None
    assert result["current"]["metrics"]["profit_30d_usd"] is None
    assert result["current"]["metrics"]["sales_30d"] == 30.0
    assert result["submission_suggestion"]["rule_floor_price_usd"] is None
    assert result["submission_suggestion"]["snapshot_unit_margin_usd"] is None
    assert result["submission_suggestion"]["suggested_qty"] == 5
    assert result["submission_suggestion"]["snapshot_available_qty"] == 10


def test_application_list_live_target_cost_fields_are_redacted():
    data = {
        "items": [
            {
                "id": "app-1",
                "requested_qty": 5,
                "inventory_cost_usd": 20.0,
                "v44_current_target_cost_usd": 22.0,
                "target_inventory_cost_usd": 21.0,
            }
        ],
        "total": 1,
    }
    result = field_access.redact_application_list(data, _access())
    item = result["items"][0]
    assert item["inventory_cost_usd"] is None
    assert item["v44_current_target_cost_usd"] is None
    assert item["target_inventory_cost_usd"] is None
    assert item["requested_qty"] == 5


def _app_with_permissions(permissions: tuple[str, ...], monkeypatch):
    app = create_app()
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="26", permissions=frozenset(permissions)
    )
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"account-a"})
    return app


@pytest.mark.parametrize(
    ("permissions", "profit", "margin"),
    [
        (("page:products:clearance-center:view",), None, None),
        (("page:products:clearance-center:view", GROSS), 12.5, None),
        (("page:products:clearance-center:view", GROSS, MARGIN), 12.5, 12.5),
    ],
)
def test_clearance_listings_route_redacts_before_serialization(
    monkeypatch, permissions, profit, margin
):
    app = _app_with_permissions(permissions, monkeypatch)
    page = {
        "items": [{"item_id": "I1", "risk": "high", "metrics": _snapshot()["metrics"]}],
        "total": 1,
    }
    monkeypatch.setattr(service, "search_listings", lambda *a, **k: page)

    response = TestClient(app).get("/api/clearance/listings")

    assert response.status_code == 200
    metrics = response.json()["data"]["items"][0]["metrics"]
    assert metrics["profit_30d_usd"] == profit
    assert metrics["margin_30d_percent"] == margin
    assert metrics["sales_30d"] == 30.0


def test_clearance_listing_detail_route_redacts_without_gross_profit(monkeypatch):
    from app.modules.clearance import router as clearance_router

    monkeypatch.setattr(clearance_router, "is_local", lambda: False)
    app = _app_with_permissions(("page:products:clearance-center:view",), monkeypatch)
    monkeypatch.setattr(service, "one_listing", lambda *a, **k: _snapshot())

    response = TestClient(app).get(
        "/api/clearance/listing",
        params={
            "source_account_ref": "account-a",
            "store_id": "S1",
            "item_id": "I1",
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["metrics"]["profit_30d_usd"] is None
    assert data["metrics"]["margin_30d_percent"] is None
    assert data["rule_hits"][0]["actual_value"] is None


def test_clearance_application_detail_route_redacts_saved_suggestion(monkeypatch):
    from app.modules.clearance import router as clearance_router

    app = _app_with_permissions(
        ("page:products:clearance-center:view", "page:data-center:approval-workspace:view"),
        monkeypatch,
    )
    detail = {
        "application": {"id": "app-1", "applicant_ref": "2", "target_inventory_cost_usd": 9.0},
        "current": _snapshot(),
        "submission_suggestion": {
            "suggested_qty": 5,
            "rule_floor_price_usd": 2.1,
            "snapshot_unit_margin_usd": 1.0,
            "snapshot_available_qty": 10,
        },
        "events": [],
    }
    monkeypatch.setattr(clearance_router, "attach_clearance_names", lambda session, data: data)
    monkeypatch.setattr(hybrid_v28, "application_detail", lambda *a, **k: detail)

    class _Ctx:
        def __enter__(self):
            return MagicMock()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(clearance_router, "storage_session", lambda session, **k: _Ctx())
    response = TestClient(app).get(
        "/api/clearance/applications/11111111-1111-1111-1111-111111111111"
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["submission_suggestion"]["rule_floor_price_usd"] is None
    assert data["submission_suggestion"]["snapshot_unit_margin_usd"] is None
    assert data["current"]["metrics"]["profit_30d_usd"] is None
    assert data["application"]["target_inventory_cost_usd"] is None
    assert data["submission_suggestion"]["suggested_qty"] == 5


def test_clearance_export_columns_follow_field_permissions():
    from app.modules.product_report_exports import export_core as core

    page = core.PAGE["clearance-analysis"]
    export = core.LISTING_EXPORT

    def allowed(*permissions):
        principal = SimpleNamespace(user_id="42", permissions=frozenset(permissions))
        return {
            field.key
            for _, fields in core.allowed_fields(principal, "clearance-analysis")
            for field in fields
        }

    nothing = allowed(page, export)
    assert not ({"profit", "margin", "ads", "ad_ratio", "stock_cost"} & nothing)
    gross = allowed(page, export, core.PROFIT)
    assert {"profit", "ads", "ad_ratio"} <= gross
    assert "margin" not in gross and "stock_cost" not in gross
    both = allowed(page, export, core.PROFIT, core.MARGIN)
    assert "margin" in both
    full = allowed(page, export, core.PROFIT, core.MARGIN, core.COST, core.LOGISTICS)
    assert "stock_cost" in full

    management = {
        field.key
        for _, fields in core.allowed_fields(
            SimpleNamespace(user_id="42", permissions=frozenset([page, export])),
            "clearance-management",
        )
        for field in fields
    }
    assert "target_cost" not in management
    management_gross = {
        field.key
        for _, fields in core.allowed_fields(
            SimpleNamespace(user_id="42", permissions=frozenset([page, export, core.PROFIT])),
            "clearance-management",
        )
        for field in fields
    }
    assert "target_cost" not in management_gross


def test_clearance_export_value_sort_is_forbidden_without_gross_profit():
    from app.modules.product_report_exports.export_service import clearance_rows

    principal = SimpleNamespace(
        user_id="42",
        permissions=frozenset(["page:products:clearance-center:view"]),
    )
    query = SimpleNamespace(sort="value")
    with pytest.raises(ApiError) as exc:
        list(clearance_rows("clearance-analysis", None, frozenset(), principal, query, set()))
    assert exc.value.status_code == 403


def test_clearance_export_analysis_sort_never_uses_hidden_cost():
    from app.modules.product_report_exports.export_rows import analysis_sort

    cheap = {
        "source_account_ref": "a",
        "store_id": "s",
        "item_id": "A",
        "available": 1,
        "metrics": {"purchase_unit_cost_usd": "1"},
    }
    expensive = {
        "source_account_ref": "a",
        "store_id": "s",
        "item_id": "B",
        "available": 1,
        "metrics": {"purchase_unit_cost_usd": "100"},
    }
    ordered_hidden = sorted(
        [expensive, cheap], key=lambda row: analysis_sort(row, "risk", 30, can_view_cost=False)
    )
    assert [row["item_id"] for row in ordered_hidden] == ["A", "B"]
    ordered_visible = sorted(
        [cheap, expensive], key=lambda row: analysis_sort(row, "risk", 30, can_view_cost=True)
    )
    assert [row["item_id"] for row in ordered_visible] == ["B", "A"]
