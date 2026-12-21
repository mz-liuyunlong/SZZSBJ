"""Field-permission redaction for new-product read payloads.

Synthetic unit evidence only: these tests build small payload dicts.  No real
database is touched here.  Real isolated PostgreSQL acceptance is a separate
verification task.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.api import ApiError
from app.modules.new_products import sku_progress_query, tracking_read
from app.modules.new_products.field_access import (
    LOGISTICS_COST_PERMISSION,
    ORDER_PROFIT_GROSS_PROFIT_PERMISSION,
    ORDER_PROFIT_PROFIT_MARGIN_PERMISSION,
    PURCHASE_COST_PERMISSION,
    FieldAccess,
    ScopedAccounts,
    field_access_for,
    field_access_of,
    redact_payload,
)
from app.modules.new_products.schemas import ListingQuery

PROFIT = ORDER_PROFIT_GROSS_PROFIT_PERMISSION
MARGIN = ORDER_PROFIT_PROFIT_MARGIN_PERMISSION
PURCHASE = PURCHASE_COST_PERMISSION
LOGISTICS = LOGISTICS_COST_PERMISSION

ALL_PERMISSIONS = frozenset({PROFIT, MARGIN, PURCHASE, LOGISTICS})


def access(*permissions: str) -> FieldAccess:
    return FieldAccess.from_permissions(frozenset(permissions))


def assert_blank(value: object) -> None:
    assert value is None


def sample_facts() -> dict:
    return {
        "profit_usd": "10",
        "roi": "1.2",
        "gross_margin_pct": "20",
        "ad_spend_usd": "3",
        "ad_total_spend_usd": "3",
        "sp_ad_spend_usd": "1",
        "sem_ad_spend_usd": "2",
        "acos_pct": "15",
        "ad_share_pct": "3",
        "purchase_cost_total_usd": "4",
        "first_leg_cost_total_usd": "5",
        "invested_usd": "9",
        "returned_units": "1",
        "return_rate_units_pct": "10",
        "sample_units": "2",
        "sales_amount_usd": "100",
        "sales_units": "10",
        "sales_orders": "8",
        "ad_clicks": "30",
        "ad_revenue_usd": "20",
        "profit_calc_status": "scored",
    }


def test_permission_keys_are_the_existing_canonical_keys():
    assert FieldAccess.from_permissions(frozenset()).all_visible is False
    assert access(PROFIT).can_view_gross_profit is True
    assert access(PROFIT).can_view_margin is False
    assert access(MARGIN).can_view_margin is False
    assert access(PROFIT, MARGIN).can_view_margin is True
    assert access(*ALL_PERMISSIONS).all_visible is True
    assert access("*").all_visible is True
    assert field_access_for(SimpleNamespace(permissions=frozenset({PROFIT}))) == access(PROFIT)


def test_without_gross_profit_all_profit_and_formula_inputs_are_blank():
    out = redact_payload({"facts": sample_facts()}, access())["facts"]
    for key in (
        "profit_usd",
        "roi",
        "gross_margin_pct",
        "ad_spend_usd",
        "ad_total_spend_usd",
        "sp_ad_spend_usd",
        "sem_ad_spend_usd",
        "acos_pct",
        "ad_share_pct",
        "purchase_cost_total_usd",
        "first_leg_cost_total_usd",
        "invested_usd",
    ):
        assert_blank(out[key]), key
    # sales amount / quantity stay visible; refund/sample *quantities* stay visible
    assert out["sales_amount_usd"] == "100"
    assert out["sales_units"] == "10"
    assert out["sales_orders"] == "8"
    assert out["returned_units"] == "1"
    assert out["sample_units"] == "2"
    assert out["ad_clicks"] == "30"
    assert out["ad_revenue_usd"] == "20"


def test_margin_roi_require_both_gross_profit_and_profit_margin():
    gross_only = redact_payload({"facts": sample_facts()}, access(PROFIT))["facts"]
    assert gross_only["profit_usd"] == "10"
    assert gross_only["ad_spend_usd"] == "3"
    assert gross_only["acos_pct"] == "15"
    assert_blank(gross_only["roi"])
    assert_blank(gross_only["gross_margin_pct"])

    margin_only = redact_payload({"facts": sample_facts()}, access(MARGIN))["facts"]
    assert_blank(margin_only["profit_usd"])
    assert_blank(margin_only["roi"])
    assert_blank(margin_only["gross_margin_pct"])

    both = redact_payload({"facts": sample_facts()}, access(PROFIT, MARGIN))["facts"]
    assert both["roi"] == "1.2"
    assert both["gross_margin_pct"] == "20"


def test_purchase_and_logistics_reuse_existing_permissions():
    gross_only = redact_payload({"facts": sample_facts()}, access(PROFIT))["facts"]
    assert_blank(gross_only["purchase_cost_total_usd"])
    assert_blank(gross_only["first_leg_cost_total_usd"])
    # total-cost aggregates are unambiguous gross-profit inputs; whether they
    # also need purchase/logistics is an owner decision documented in handoff
    assert gross_only["invested_usd"] == "9"

    with_purchase = redact_payload({"facts": sample_facts()}, access(PROFIT, PURCHASE))["facts"]
    assert with_purchase["purchase_cost_total_usd"] == "4"
    assert_blank(with_purchase["first_leg_cost_total_usd"])

    with_logistics = redact_payload({"facts": sample_facts()}, access(PROFIT, LOGISTICS))["facts"]
    assert with_logistics["first_leg_cost_total_usd"] == "5"
    assert_blank(with_logistics["purchase_cost_total_usd"])


def test_all_four_permissions_keep_payload_unchanged():
    payload = {"facts": sample_facts()}
    assert redact_payload(payload, access(*ALL_PERMISSIONS)) == payload


def test_redaction_is_pure_and_does_not_mutate_input():
    payload = {"facts": sample_facts()}
    before = {"facts": dict(payload["facts"])}
    out = redact_payload(payload, access())
    assert payload == before
    assert out is not payload
    assert out["facts"]["profit_usd"] is None


def test_operating_daily_rows_and_totals_are_redacted():
    payload = {
        "evaluation_operating_daily": {
            "status": "scored",
            "rows": [
                {
                    "date": "2026-01-01",
                    "sales_units": "3",
                    "sales_orders": "2",
                    "sales_amount_usd": "30",
                    "ad_spend_usd": "5",
                    "profit_usd": "7",
                    "invested_usd": "10",
                    "margin_pct": "23",
                    "roi": "0.7",
                    "ad_share_pct": "16.6",
                    "average_price_usd": "10",
                    "has_mart_evidence": True,
                }
            ],
            "totals": {
                "sales_units": "3",
                "sales_orders": "2",
                "sales_amount_usd": "30",
                "ad_spend_usd": "5",
                "profit_usd": "7",
                "roi": "0.7",
                "margin_pct": "23",
                "invested_usd": "10",
            },
        }
    }
    out = redact_payload(payload, access())["evaluation_operating_daily"]
    row = out["rows"][0]
    assert row["sales_units"] == "3"
    assert row["sales_amount_usd"] == "30"
    assert row["average_price_usd"] == "10"
    assert row["ad_spend_usd"] is None
    assert row["profit_usd"] is None
    assert row["invested_usd"] is None
    assert row["margin_pct"] is None
    assert row["roi"] is None
    assert row["ad_share_pct"] is None
    assert out["totals"]["profit_usd"] is None
    assert out["totals"]["sales_amount_usd"] == "30"
    with_gross = redact_payload(payload, access(PROFIT))["evaluation_operating_daily"]["rows"][0]
    assert with_gross["profit_usd"] == "7"
    assert with_gross["ad_spend_usd"] == "5"
    assert with_gross["margin_pct"] is None
    assert with_gross["roi"] is None


def test_sales_series_redacted():
    payload = {
        "sales_series": [
            {
                "day": "2026-01-01",
                "sales_qty": "4",
                "order_count": "3",
                "sales_amount": "40",
                "gross_profit_amount": "9",
                "roi": "0.9",
                "gross_margin": "22.5",
                "ad_spend_amount": "6",
                "sem_ad_spend_amount": "2",
                "purchase_cost_total_usd": "10",
                "first_leg_cost_total_usd": "2",
                "cost_status": "complete",
            }
        ]
    }
    row = redact_payload(payload, access())["sales_series"][0]
    assert row["sales_qty"] == "4"
    assert row["sales_amount"] == "40"
    for key in (
        "gross_profit_amount",
        "roi",
        "gross_margin",
        "ad_spend_amount",
        "sem_ad_spend_amount",
        "purchase_cost_total_usd",
        "first_leg_cost_total_usd",
    ):
        assert row[key] is None, key
    assert row["cost_status"] == "complete"


def test_system_risk_display_values_are_redacted_unless_full_evidence_access():
    payload = {
        "system_risk_display": {
            "source": "saved_verified_risk_evidence",
            "rule_version": 3,
            "grade_cap_applied": False,
            "rules": [
                {
                    "code": "low_margin",
                    "name": "毛利率过低",
                    "enabled": True,
                    "status": "hit",
                    "limit": "C",
                    "basis": "累计利润率 8.5%；规则：低于 10%",
                    "cutoff_la": "2026-01-01",
                }
            ],
        }
    }
    redacted = redact_payload(payload, access(PROFIT, MARGIN))["system_risk_display"]
    assert redacted["rules"][0]["status"] == "unverified"
    assert "8.5" not in str(redacted["rules"][0]["basis"])
    assert redact_payload(payload, access(*ALL_PERMISSIONS)) == payload


def test_scoped_accounts_carries_field_access_plain_frozenset_does_not():
    scoped = ScopedAccounts({"a"}, access(PROFIT))
    assert field_access_of(scoped) == access(PROFIT)
    assert field_access_of(frozenset({"a"})) is None
    assert scoped == frozenset({"a"})


def test_require_new_product_scope_returns_scoped_accounts(monkeypatch):
    from app.modules.new_products import read_source

    monkeypatch.setattr(
        read_source, "require_source_account_scope", lambda *_args: frozenset({"account-a"})
    )
    result = read_source.require_new_product_scope(
        SimpleNamespace(user_id="26", permissions=frozenset({PROFIT})), None, None
    )
    assert isinstance(result, ScopedAccounts)
    assert result == frozenset({"account-a"})
    assert field_access_of(result) == access(PROFIT)


def test_no_hidden_financial_sort_or_filter_parameter_exists():
    for name in ListingQuery.model_fields:
        assert not any(word in name for word in ("profit", "margin", "roi", "cost", "spend"))
    with pytest.raises(ValidationError):
        ListingQuery(sort_by="profit")
    assert not any(
        any(word in name for word in ("profit", "margin", "roi", "cost", "spend"))
        for name in sku_progress_query.SORTS
    )
    assert not any(
        any(word in facet for word in ("profit", "margin", "roi", "cost", "spend"))
        for facet in sku_progress_query.FACETS
    )
    with pytest.raises(ApiError) as excinfo:
        tracking_read.detail_list(
            None,
            None,
            frozenset({"account-a"}),
            page=1,
            page_size=20,
            keyword="",
            owners="",
            grades="",
            outcome="all",
            drill_kind="",
            drill_value="",
            parent_category="",
            start_date=None,
            end_date=None,
            sort_by="profit",
        )
    assert excinfo.value.code == "NP_TRACKING_SORT_INVALID"


def test_listings_endpoint_redacts_sensitive_facts(monkeypatch):
    from fastapi.testclient import TestClient

    from app.core.auth import Principal, get_optional_principal
    from app.db.session import get_db_session
    from app.main import create_app
    from app.modules.new_products import evaluation_workflow, remark_service
    from app.modules.new_products.permissions import PERFORMANCE_VIEW
    from app.modules.new_products.read_source import (
        get_new_product_read_session,
        require_new_product_scope,
    )
    from app.modules.new_products.service import NewProductService

    app = create_app()
    principal = Principal(user_id="26", permissions=frozenset({PERFORMANCE_VIEW}))
    app.dependency_overrides[get_optional_principal] = lambda: principal
    app.dependency_overrides[get_db_session] = lambda: object()
    app.dependency_overrides[get_new_product_read_session] = lambda: object()
    app.dependency_overrides[require_new_product_scope] = lambda: ScopedAccounts(
        {"account-a"}, access()
    )
    row = {
        "listing": {"source_account_ref": "account-a", "store_id": "s", "item_id": "i"},
        "facts": sample_facts(),
        "evaluation": {"dimensions": {"profit": "5"}},
    }
    monkeypatch.setattr(NewProductService, "list", lambda _self, accounts, query: {"items": [row]})
    monkeypatch.setattr(evaluation_workflow, "decorate_page", lambda _db, data: data)
    monkeypatch.setattr(remark_service, "attach_page", lambda _db, data, _scope: data)
    client = TestClient(app)
    response = client.get("/api/new-products/listings")
    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["facts"]["profit_usd"] is None
    assert item["facts"]["roi"] is None
    assert item["facts"]["sales_amount_usd"] == "100"


def test_score_endpoint_redacts_with_gross_profit_only(monkeypatch):
    from fastapi.testclient import TestClient

    from app.core.auth import Principal, get_optional_principal
    from app.db.session import get_db_session
    from app.main import create_app
    from app.modules.new_products.permissions import PERFORMANCE_VIEW
    from app.modules.new_products.read_source import (
        get_new_product_read_session,
        require_new_product_scope,
    )
    from app.modules.new_products.service import NewProductService

    app = create_app()
    principal = Principal(user_id="26", permissions=frozenset({PERFORMANCE_VIEW, PROFIT}))
    app.dependency_overrides[get_optional_principal] = lambda: principal
    app.dependency_overrides[get_db_session] = lambda: object()
    app.dependency_overrides[get_new_product_read_session] = lambda: object()
    app.dependency_overrides[require_new_product_scope] = lambda: ScopedAccounts(
        {"account-a"}, access(PROFIT)
    )
    monkeypatch.setattr(
        NewProductService,
        "persisted_score",
        lambda _self, accounts, account, store, item: {
            "identity": {"source_account_ref": account, "store_id": store, "item_id": item},
            "listing": {"source_account_ref": account, "store_id": store, "item_id": item},
            "facts": sample_facts(),
            "evaluation": {"dimensions": {"profit": "5"}},
        },
    )
    client = TestClient(app)
    response = client.get("/api/new-products/listings/account-a/s/i/score")
    assert response.status_code == 200
    facts = response.json()["data"]["facts"]
    assert facts["profit_usd"] == "10"
    assert facts["roi"] is None
    assert facts["gross_margin_pct"] is None
    assert facts["purchase_cost_total_usd"] is None
