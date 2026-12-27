from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.api import install_api_foundation
from app.core.auth import Principal, get_optional_principal
from app.core.permission_policy_v2 import permission_for_request
from app.db.session import get_db_session
from app.modules.alert_scripts.report_router import ALL, ORDER, PAGE, PATH, router
from app.modules.data_pages.field_access import ORDER_PROFIT_GROSS_PROFIT_PERMISSION as GROSS
from app.modules.data_pages.field_access import ORDER_PROFIT_MARGIN_PERMISSION as MARGIN
from app.modules.data_pages.field_access import filter_order_profit_list_data
from app.modules.data_pages.models import DailySalesItemDayMart as Mart
from app.modules.data_pages.schemas import OrderProfitQuery
from app.modules.data_pages.service import OrderProfitService
from app.modules.iam.permission_catalog_v2 import PERMISSION_DEFINITIONS, PERMISSION_KEYS
from app.modules.iam.rbac_service import RbacService
from app.modules.integration_sync.dependencies import IntegrationSyncRepository, RbacRepository

DAY = date(2026, 12, 18)
PRIOR = DAY - timedelta(days=1)
QUERY = dict(period="day", start_date_la=str(DAY), end_date_la=str(DAY))
BASE = {PAGE, ORDER}
FULL = BASE | {GROSS, MARGIN, ALL}
BIND = dict(
    account="a",
    product_sku="sku",
    identity_sku=None,
    current_sku=None,
    uid="U",
    label="A",
    app_user_id=7,
)


def row(**values):
    return Mart(
        **(
            dict(
                source_account_ref="a",
                store_id="1",
                store_name="One",
                owner_ref="A",
                local_sku=" SKU ",
                business_date_la=DAY,
                sales_currency_code="USD",
                sales_amount=Decimal("80.0001"),
                gross_profit_currency_code="USD",
                gross_profit_amount=Decimal("-8"),
                cost_status="complete",
                ad_spend_currency_code="USD",
                ad_spend_amount=Decimal("3"),
                sem_ad_spend_amount=Decimal("1"),
            )
            | values
        )
    )


@pytest.fixture
def api():
    app = FastAPI()
    install_api_foundation(app)
    app.include_router(router)
    db = MagicMock(spec=Session)
    app.dependency_overrides[get_db_session] = lambda: db
    with (
        patch.object(
            IntegrationSyncRepository,
            "list_configured_source_account_refs",
            return_value=frozenset({"a", "b"}),
        ),
        patch.object(RbacRepository, "resolve_user_data_scope") as scope,
        TestClient(app) as client,
    ):

        def get(
            rows=(),
            permissions=FULL,
            bindings=(BIND,),
            query=QUERY,
            stores=("1",),
            accounts=("a",),
            root=False,
            uid="7",
        ):
            scope.side_effect = lambda user_id, scope_type: set(
                stores if scope_type == "store" else accounts
            )
            db.execute.return_value.mappings.return_value = list(bindings)
            db.scalars.return_value.all.return_value = list(rows)
            app.dependency_overrides[get_optional_principal] = lambda: (
                Principal(uid, frozenset(permissions), is_super_admin=root)
                if permissions is not None
                else None
            )
            return client.get(PATH, params=query)

        get.schema = app.openapi()
        yield get


def test_contract(api):
    assert {PAGE, ALL} <= set(PERMISSION_KEYS)
    assert permission_for_request("GET", PATH, "wrong") == PAGE
    path = api.schema["paths"][PATH]
    assert set(path) == {"get"}
    assert {p["name"] for p in path["get"]["parameters"]} == set(QUERY) | {"owner_ref", "store_id"}
    response = api()
    assert "no-store" in response.headers["cache-control"]
    out = response.json()
    assert out["success"] and out["request_id"] and out["error"] is out["meta"] is None
    assert out["data"]["currencies"] == []


@pytest.mark.parametrize(
    "grants,status",
    [
        (None, 401),
        ({ALL}, 403),
        ({PAGE, ALL}, 403),
        ({ORDER, ALL}, 403),
        ({"sales:daily-sales:read"}, 403),
    ],
)
def test_pages(api, grants, status):
    assert api(permissions=grants).status_code == status


@pytest.mark.parametrize(
    "bad",
    [
        {"period": "year"},
        {"period": "week"},
        {"period": "month"},
        {"start_date_la": "2026-12-17"},
        {"end_date_la": "20261218"},
        {"start_date_la": "2026-12-18T00:00:00Z"},
        {"user_id": "7"},
        {"view_all": "true"},
        {"source_account_ref": "b"},
        {"owner_ref": " "},
        {"store_id": ["1", "2"]},
        {"owner_ref": ["A", "B"]},
        dict(period="week", start_date_la="2026-12-13", end_date_la="2026-12-19"),
        dict(period="month", start_date_la="2024-02-01", end_date_la="2024-02-28"),
    ],
)
def test_validation(api, bad):
    response = api(query=QUERY | bad)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "period,start,end,previous,through",
    [
        ("week", "2026-12-12", "2026-12-18", "2026-12-05", "2026-12-11"),
        ("month", "2024-03-01", "2024-03-31", "2024-02-01", "2024-02-29"),
        ("month", "2026-01-01", "2026-01-31", "2025-12-01", "2025-12-31"),
    ],
)
def test_period(api, period, start, end, previous, through):
    data = api(query=dict(period=period, start_date_la=start, end_date_la=end)).json()["data"]
    assert (data["previous_start_date_la"], data["previous_end_date_la"]) == (previous, through)


@pytest.mark.parametrize(
    "bindings",
    [
        [],
        [BIND | {"uid": None}],
        [BIND | {"app_user_id": 8}],
        [BIND, BIND | {"uid": "V", "product_sku": "other", "app_user_id": 9}],
        [BIND, BIND | {"uid": "V", "label": "B", "app_user_id": None}],
        [BIND, BIND | {"app_user_id": 8}],
        [BIND | {"account": "b"}],
        [BIND, BIND | {"uid": "V", "label": "B", "product_sku": "other"}],
    ],
)
def test_fail_closed(api, bindings):
    response = api([row()], BASE, bindings)
    assert response.status_code == 403 and response.json()["error"]["code"] == "DATA_SCOPE_DENIED"


def test_own_side_channels(api):
    own = [row(), row(business_date_la=PRIOR)]
    excluded = [
        row(store_id="2"),
        row(owner_ref=None),
        row(owner_ref="B"),
        row(local_sku="other"),
        row(source_account_ref="b"),
        row(
            business_date_la=PRIOR,
            owner_ref="B",
            cost_status="missing",
            gross_profit_currency_code="EUR",
            store_name="Secret",
        ),
        row(business_date_la=DAY + timedelta(days=1)),
    ]
    grants = FULL - {ALL}
    expected = api(own, grants).json()["data"]
    assert expected["options"]["owners"] == [] and expected["currencies"][0]["current"]["rows"] == 1
    assert api(own + excluded, grants).json()["data"] == expected
    for owner in ("A", "B", "A,B"):
        assert api(own, grants, query=QUERY | {"owner_ref": owner}).status_code == 403
    assert not api(own + excluded, grants, query=QUERY | {"store_id": "2"}).json()["data"][
        "currencies"
    ]


def test_all_still_scoped_and_root(api):
    rows = [row(), row(store_id="2", owner_ref="B"), row(source_account_ref="b", owner_ref="C")]
    assert api(rows).json()["data"] == api(rows[:1]).json()["data"]
    assert api(rows, stores=[]).status_code == api(rows, accounts=[]).status_code == 403
    assert api(rows, uid="frontend-preview").status_code == 403
    data = api(rows, set(), root=True, accounts=[], stores=[]).json()["data"]
    assert data["can_view_all"] and data["can_view_margin"]
    assert data["options"]["owners"] == ["A", "B", "C"]
    result = api(rows, query=QUERY | {"owner_ref": "B", "store_id": "2"}, stores=["1", "2"]).json()[
        "data"
    ]
    assert result["currencies"][0]["current"]["rows"] == 1
    assert result["options"]["owners"] == ["A", "B"]


def test_field_noninterference(api):
    hidden = row(gross_profit_amount=None, cost_status="missing", ad_spend_currency_code="EUR")
    for permissions in (BASE, BASE | {MARGIN}, BASE | {ALL}):
        data = api([hidden], permissions).json()["data"]
        assert data == api([row()], permissions).json()["data"]
        total = data["currencies"][0]["current"]
        assert total["missing"] == {"sales_amount": 0} and total["warnings"] == []
        assert total["order_profit"] is total["margin_pct"] is total["ads"] is None
    total = api([row()], BASE | {GROSS}).json()["data"]["currencies"][0]["current"]
    assert Decimal(total["order_profit"]) == -8 and total["margin_pct"] is None


def test_missing_comparison_and_ranks(api):
    rows = [
        row(),
        row(owner_ref=None, cost_status="missing", gross_profit_amount=None),
        row(business_date_la=PRIOR, gross_profit_amount=Decimal("-16")),
        row(
            business_date_la=PRIOR,
            sales_currency_code="EUR",
            gross_profit_currency_code="EUR",
            ad_spend_currency_code="EUR",
        ),
    ]
    data = api(rows).json()["data"]
    (usd,) = data["currencies"]
    assert data["warnings"] == ["上期有 1 行币种异常，仅统计美元指标。"]
    assert Decimal(usd["change_pct"]["sales"]) == 100
    assert Decimal(usd["change_pct"]["order_profit"]) == 50
    assert len(usd["current"]["warnings"]) == 3
    assert Decimal(usd["current"]["margin_pct"]) == Decimal(-8) / Decimal("160.0002") * 100
    assert usd["trend"][0]["totals"] == usd["current"]
    assert [r["rank"] for r in usd["owners"]] == [1, 2]
    assert usd["owners"][0]["key"] is None
    assert Decimal(usd["owners"][0]["totals"]["margin_pct"]) == 0


def test_role_directory_with_registered_rows():
    service = RbacService(MagicMock(spec=Session))
    definitions = [asdict(d) for d in PERMISSION_DEFINITIONS if d.permission_key in {PAGE, ALL}]
    with patch.object(service.repository, "list_permission_catalog_rows", return_value=definitions):
        page = service.permission_catalog().modules[0].pages[0]
    assert page.permission_key == PAGE
    assert [a.permission_key for a in page.actions] == [ALL]
    assert page.actions[0].risk_level == "high"


def test_split_trend_and_zero_baseline(api):
    rows = [row(ad_spend_currency_code="EUR"), row(business_date_la=PRIOR, sales_amount=Decimal(0))]
    (usd,) = api(rows).json()["data"]["currencies"]
    assert usd["currency_code"] == "USD"
    assert usd["trend"][0]["totals"]["ads_including_sem"] is None
    assert usd["current"]["ads_including_sem"] is None
    assert usd["change_pct"]["ads_including_sem"] is None
    assert usd["change_pct"]["sales"] is None
    assert usd["current"]["missing"]["currency_mismatch"] == 1


def test_week_trend_boundaries(api):
    start = DAY - timedelta(days=6)
    prior = start - timedelta(days=7)
    rows = [row(business_date_la=d) for d in [DAY, prior, start, prior - timedelta(days=1)]]
    query = QUERY | {"period": "week", "start_date_la": str(start)}
    currency = api(rows, query=query).json()["data"]["currencies"][0]
    assert [p["date_la"] for p in currency["trend"]] == [str(start), str(DAY)]
    assert currency["previous"]["rows"] == 1 and currency["current"]["rows"] == 2


LEAP = dict(period="day", start_date_la="2024-02-29", end_date_la="2024-02-29")
FOREIGN = dict(gross_profit_currency_code="GBP", ad_spend_currency_code="EUR")


def leap_row(day, **changes):
    return row(
        **(
            dict(
                business_date_la=date(2024, 2, day),
                sales_amount=Decimal(25),
                gross_profit_amount=Decimal(5),
                ad_spend_amount=Decimal(4),
                sem_ad_spend_amount=Decimal(2),
            )
            | changes
        )
    )


@pytest.mark.parametrize("mixed_day", [28, 29])
def test_foreign_amounts_are_not_missing_or_zero(api, mixed_day):
    rows = [leap_row(day, **(FOREIGN if day == mixed_day else {})) for day in (28, 29)]
    data = api(rows, query=LEAP).json()["data"]
    (usd,) = data["currencies"]
    assert usd["currency_code"] == "USD"
    assert len(data["warnings"]) == 1
    period = "current" if mixed_day == 29 else "previous"
    plain = usd["previous" if mixed_day == 29 else "current"]
    assert Decimal(plain["margin_pct"]) == 20 and Decimal(plain["ads_including_sem"]) == 6
    assert usd["change_pct"] == {"sales": "0", "order_profit": None, "ads_including_sem": None}
    total = usd[period]
    assert total["sales"] == "25"
    assert all(
        total[k] is None for k in ("order_profit", "ads", "sem", "ads_including_sem", "margin_pct")
    )
    assert total["warnings"] == ["1 行币种不一致"]
    assert not any(v for k, v in total["missing"].items() if k != "currency_mismatch")
    if mixed_day == 29:
        for dimension in ("trend", "stores", "owners"):
            assert usd[dimension][0]["totals"] == total
    for grants in (BASE, BASE | {ALL, MARGIN}):
        assert (
            api(rows, grants, query=LEAP).json()["data"]
            == api([leap_row(28), leap_row(29)], grants, query=LEAP).json()["data"]
        )


@pytest.mark.parametrize("amount", [None, Decimal(0)])
def test_true_zero_vs_missing(api, amount):
    rows = [
        leap_row(28),
        leap_row(
            29, gross_profit_amount=amount, ad_spend_amount=amount, sem_ad_spend_amount=amount
        ),
    ]
    usd = api(rows, query=LEAP).json()["data"]["currencies"][0]
    total = usd["current"]
    assert Decimal(total["order_profit"]) == Decimal(total["margin_pct"]) == 0
    assert total["missing"]["gross_profit_amount"] == int(amount is None)
    assert bool(total["warnings"]) == (amount is None)
    for metric in ("order_profit", "ads_including_sem"):
        assert usd["change_pct"][metric] == (None if amount is None else "-100")
    for dimension in ("trend", "stores", "owners"):
        assert usd[dimension][0]["totals"] == total


def test_mixed_bucket_recomputes_each_rank(api):
    rows = [leap_row(28), leap_row(29), leap_row(29, store_id="2", owner_ref="B", **FOREIGN)]
    usd = api(rows, query=LEAP, stores=["1", "2"]).json()["data"]["currencies"][-1]
    total = usd["current"]
    assert (
        total["sales"] == "50"
        and total["order_profit"] == "5"
        and total["ads_including_sem"] == "6"
    )
    assert total["margin_pct"] is None and total["missing"]["gross_profit_amount"] == 0
    assert usd["trend"][0]["totals"] == total
    for dimension in ("stores", "owners"):
        plain, mixed = [r["totals"] for r in usd[dimension]]
        assert Decimal(plain["margin_pct"]) == 20 and plain["ads_including_sem"] == "6"
        assert mixed["margin_pct"] is mixed["order_profit"] is mixed["ads_including_sem"] is None


@pytest.mark.parametrize(
    "key,value", [("currency", "EUR"), ("currency_code", "USD"), ("currency_code", "CNY")]
)
def test_no_currency_selector(api, key, value):
    assert api(query=QUERY | {key: value}).status_code == 422


@pytest.mark.parametrize("unit", ["GBP", None, ""])
def test_non_usd_only_quality_after_scope_and_filters(api, unit):
    foreign = row(
        sales_currency_code=unit, gross_profit_currency_code=unit, ad_spend_currency_code=unit
    )
    data = api([foreign]).json()["data"]
    assert data["currencies"] == [] and data["options"] == {"owners": [], "stores": []}
    assert data["warnings"] == ["当期有 1 行币种异常，仅统计美元指标。"]
    assert not api([foreign], query=QUERY | {"store_id": "2"}).json()["data"]["warnings"]
    assert not api([foreign], stores=["2"]).json()["data"]["warnings"]
    assert not api([foreign], BASE, bindings=[BIND | {"label": "Other"}]).json()["data"]["warnings"]
    expected = api([row()]).json()["data"]
    actual = api([row(), foreign]).json()["data"]
    assert actual.pop("warnings") == data["warnings"]
    assert actual == {k: v for k, v in expected.items() if k != "warnings"}


def test_foreign_sales_preserve_only_authorized_usd_fields(api):
    source = row(sales_currency_code="GBP")
    data = api([source]).json()["data"]
    (usd,) = data["currencies"]
    assert usd["current"]["sales"] is usd["current"]["margin_pct"] is None
    assert usd["current"]["order_profit"] == "-8" and usd["current"]["ads_including_sem"] == "4"
    assert usd["change_pct"]["sales"] is None
    assert (
        api([source], BASE).json()["data"]
        == api([row(sales_currency_code="GBP", **FOREIGN)], BASE).json()["data"]
    )


@pytest.mark.parametrize(
    "period,start,end",
    [
        ("day", DAY, DAY),
        ("week", DAY - timedelta(days=6), DAY),
        ("month", date(2026, 12, 1), date(2026, 12, 31)),
    ],
)
def test_usd_matches_installed_page_by_scope(api, period, start, end):
    query = dict(
        period=period, start_date_la=str(start), end_date_la=str(end), store_id="1", owner_ref="A"
    )
    selected = [
        row(item_id="i", business_date_la=start),
        row(item_id="j", business_date_la=end, gross_profit_amount=None),
    ]
    previous = row(item_id="k", business_date_la=start - timedelta(days=1))
    excluded = [
        row(store_id="2"),
        row(owner_ref="B"),
        row(source_account_ref="b"),
        row(store_id="3"),
    ]
    data = api([*selected, previous, *excluded], query=query, stores=["1", "2"]).json()["data"]
    assert not data["warnings"]
    (usd,) = data["currencies"]
    assert usd["currency_code"] == "USD"
    # Simulate the database returning precisely the page's requested slice.
    session = MagicMock(spec=Session)
    session.scalars.return_value.all.return_value = selected
    # Multi-day summaries read SQL groups. Each selected item occurs once here.
    session.execute.return_value.mappings.return_value.all.return_value = [
        {**vars(r), "calculated_at": None, "refund_loss_sum": Decimal(0)} for r in selected
    ]
    page, _, _ = OrderProfitService(session).list_order_profit(
        query=OrderProfitQuery(
            start_date=start, end_date=end, store_id="1", owner_ref="A", summary_only=True
        ),
        account_refs=frozenset({"a"}),
    )
    summary = filter_order_profit_list_data(
        page, can_view_gross_profit=True, can_view_profit_margin=True
    ).summary
    current = usd["current"]
    assert Decimal(current["sales"]) == summary.sales_amount == Decimal("160.0002")
    assert Decimal(current["order_profit"]) == summary.order_profit_amount == -8
    assert Decimal(current["ads_including_sem"]) == summary.total_ad_spend_amount == 8
    assert Decimal(current["margin_pct"]) == summary.table_totals.usd["gross_margin"]
    assert current["missing"]["gross_profit_amount"] == 1
    assert usd["previous"]["rows"] == 1
    assert {k: Decimal(v) for k, v in usd["change_pct"].items()} == dict(
        sales=100, order_profit=0, ads_including_sem=100
    )
    assert sum(Decimal(t["totals"]["sales"]) for t in usd["trend"]) == summary.sales_amount
    for dimension, key in (("stores", "1"), ("owners", "A")):
        assert usd[dimension] == [dict(rank=1, key=key, totals=current)]
