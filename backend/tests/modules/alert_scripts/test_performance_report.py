from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.alert_scripts.performance_report import _differences, performance_report
from app.modules.data_pages import order_profit_range_aggregation as profit
from app.modules.data_pages.field_access import (
    ORDER_PROFIT_GROSS_PROFIT_PERMISSION as GROSS,
)
from app.modules.data_pages.field_access import (
    ORDER_PROFIT_MARGIN_PERMISSION as MARGIN,
)
from app.modules.data_pages.field_access import filter_order_profit_list_data
from app.modules.data_pages.models import DailySalesItemDayMart as Mart
from app.modules.data_pages.order_profit_grouped_read import _compact_summary
from app.modules.data_pages.schemas import OrderProfitQuery
from app.modules.data_pages.service import OrderProfitService
from app.modules.integration_sync.dependencies import IntegrationSyncRepository, RbacRepository

DAY = date(2026, 11, 1)
END = date(2026, 11, 30)
PAGE = "page:sales:order-profit:view"
FULL = Principal("42", frozenset({PAGE, GROSS, MARGIN}))


def row(day=DAY, currency="USD", **changes):
    values = dict(
        source_account_ref="a",
        business_date_la=day,
        item_id="i",
        store_id="s1",
        owner_ref="A",
        sales_amount=Decimal("100.0001"),
        gross_profit_amount=Decimal("20"),
        ad_spend_amount=Decimal("4.2"),
        sem_ad_spend_amount=Decimal("0.8"),
        sales_currency_code=currency,
        gross_profit_currency_code=currency,
        ad_spend_currency_code=currency,
        cost_status="complete",
    )
    return Mart(**(values | changes))


@pytest.fixture
def session():
    with (
        patch.object(
            IntegrationSyncRepository,
            "list_configured_source_account_refs",
            return_value=frozenset({"a", "b"}),
        ),
        patch.object(RbacRepository, "resolve_user_data_scope", return_value={"a"}),
    ):
        yield MagicMock(spec=Session)


def report(session, rows, principal=FULL, code="REPORT-03", start=DAY, end=DAY):
    session.scalars.return_value.all.return_value = rows
    return performance_report(
        session, principal=principal, code=code, start_date_la=start, end_date_la=end
    )


def test_single_day_matches_installed_order_profit_summary(session):
    rows = [row(), row(sales_amount=Decimal("10"), gross_profit_amount=Decimal("-9"))]
    total = report(session, rows).currencies[0].overall
    data, _, _ = OrderProfitService(session).list_order_profit(
        query=OrderProfitQuery(start_date=DAY, end_date=DAY, summary_only=True),
        account_refs=frozenset({"a"}),
    )
    assert total.sales == data.summary.sales_amount == Decimal("110.0001")
    assert total.order_profit == data.summary.order_profit_amount == 11
    assert total.margin_pct == Decimal(11) / total.sales * 100
    assert total.ads == data.summary.ad_spend_amount == Decimal("8.4")
    assert total.sem == data.summary.sem_ad_spend_amount == Decimal("1.6")
    assert total.ads_including_sem == data.summary.total_ad_spend_amount == 10


@pytest.mark.parametrize(
    ("code", "end"), [("REPORT-04", DAY + timedelta(days=6)), ("REPORT-05", END)]
)
def test_window_scope_and_group_reconciliation(session, code, end):
    first = row(sales_amount=Decimal(100))
    last = row(
        end,
        store_id="s2",
        owner_ref="B",
        sales_amount=Decimal(50),
        gross_profit_amount=Decimal(-35),
    )
    unknown = row(
        end, store_id=None, owner_ref=" ", sales_amount=Decimal(0), gross_profit_amount=Decimal(0)
    )
    rows = [
        row(DAY - timedelta(days=1)),
        first,
        last,
        unknown,
        row(end + timedelta(days=1)),
        row(source_account_ref="b"),
    ]
    result = report(session, rows, code=code, end=end)
    params = session.scalars.call_args.args[0].compile().params.values()
    assert ["a"] in params and DAY in params and end in params
    assert result.source_rows == 3
    (group,) = result.currencies
    assert group.overall.margin_pct == -10
    assert (
        group.overall.order_profit
        == profit._summary_from_daily_rows([first, last, unknown]).order_profit_amount
    )
    assert group.stores["s2"].margin_pct == -70
    assert group.owners["B"].order_profit == -35
    assert group.stores[None] == group.owners[None]
    assert group.owners[None].margin_pct is None
    assert group.differences == {"stores": {}, "owners": {}}
    assert _differences(group.overall, {"A": group.owners["A"]})["order_profit"] == 35


def test_week_matches_compact_account_item_summary_across_owner_change(session):
    end = DAY + timedelta(days=6)
    rows = [row(), row(end, owner_ref="B", gross_profit_amount=Decimal("-2"))]
    (group,) = report(session, rows, code="REPORT-04", end=end).currencies
    compact = _compact_summary(
        [
            SimpleNamespace(
                sales_amount=Decimal("200.0002"),
                gross_profit_amount=Decimal(18),
                ad_spend_amount=Decimal("8.4"),
                sem_ad_spend_amount=Decimal("1.6"),
                refund_loss_sum=Decimal(0),
            )
        ]
    )
    assert group.overall.sales == compact.sales_amount
    assert group.overall.order_profit == compact.order_profit_amount
    assert group.overall.ads_including_sem == compact.total_ad_spend_amount
    assert group.owners["A"].order_profit == 20
    assert group.owners["B"].order_profit == -2


def test_mixed_currencies_and_missing_units(session):
    result = report(
        session,
        [
            row(),
            row(currency="CAD"),
            row(currency=None),
            row(gross_profit_currency_code="CAD", ad_spend_currency_code="CAD"),
        ],
    )
    groups = {r.currency_code: r for r in result.currencies}
    assert groups["USD"].overall.sales == Decimal("200.0002")
    assert groups["USD"].overall.order_profit == 20
    assert groups["CAD"].overall.sales == Decimal("100.0001")
    assert groups["CAD"].overall.order_profit == 40
    assert groups["CAD"].overall.ads_including_sem == 10
    assert groups["CAD"].overall.missing["currency_mismatch"] == 1
    assert groups["CAD"].overall.margin_pct is None
    assert groups[None].overall.sales is None
    assert groups[None].overall.missing["currency"] == 1
    assert all(not any(g.differences.values()) for g in result.currencies)


def test_missing_and_negative_sales(session):
    total = (
        report(
            session,
            [
                row(gross_profit_amount=None, sem_ad_spend_amount=None, cost_status="partial"),
                row(sales_amount=None, ad_spend_amount=None),
            ],
        )
        .currencies[0]
        .overall
    )
    assert total.order_profit == 20 and total.ads_including_sem == 5
    assert total.margin_pct is None
    assert total.missing == {
        "sales_amount": 1,
        "gross_profit_amount": 1,
        "ad_spend_amount": 1,
        "sem_ad_spend_amount": 1,
        "incomplete_cost": 1,
        "currency_mismatch": 0,
    }
    assert report(session, [row(sales_amount=Decimal(-1))]).currencies[0].overall.margin_pct is None
    assert report(session, []).currencies == ()


@pytest.mark.parametrize("first", [Decimal(-8), None])
@pytest.mark.parametrize("unit", ["USD", None])
def test_missing_profit_matches_page_and_reconciles(session, first, unit):
    rows = [
        row(sales_amount=Decimal("80.0001"), gross_profit_amount=first),
        row(
            item_id="j",
            store_id="s2",
            owner_ref=None,
            sales_amount=Decimal("80.0001"),
            gross_profit_amount=None,
            gross_profit_currency_code=unit,
        ),
    ]
    (group,) = report(session, rows).currencies
    data, _, _ = OrderProfitService(session).list_order_profit(
        query=OrderProfitQuery(start_date=DAY, end_date=DAY, summary_only=True),
        account_refs=frozenset({"a"}),
    )
    page = filter_order_profit_list_data(
        data, can_view_gross_profit=True, can_view_profit_margin=True
    ).summary
    total = group.overall
    assert total.sales == page.sales_amount == Decimal("160.0002")
    assert total.order_profit == page.order_profit_amount == (first or 0)
    assert total.margin_pct == page.table_totals.usd["gross_margin"]
    assert total.margin_pct.quantize(Decimal("0.01")) == (-5 if first else 0)
    count = 1 if first else 2
    assert total.missing["gross_profit_amount"] == count
    assert f"{count} 行" in total.profit_warning
    assert group.differences == {"stores": {}, "owners": {}}
    for groups, key in ((group.stores, "s2"), (group.owners, None)):
        assert groups[key].order_profit == groups[key].margin_pct == 0
        assert groups[key].profit_warning
        assert sum(g.missing["gross_profit_amount"] for g in groups.values()) == count
        assert sum(g.order_profit for g in groups.values()) == total.order_profit


@pytest.mark.parametrize("sales", [0, -1])
def test_nonpositive_sales_with_missing_profit(session, sales):
    (group,) = report(
        session, [row(sales_amount=Decimal(sales), gross_profit_amount=None)]
    ).currencies
    assert group.overall.order_profit == 0
    assert group.overall.margin_pct is None
    assert group.overall.profit_warning


@pytest.mark.parametrize("permissions", [{PAGE}, {PAGE, MARGIN}])
def test_redaction_indistinguishable_from_hidden_missing_profit(session, permissions):
    principal = Principal("42", frozenset(permissions))
    hidden = report(session, [row(gross_profit_amount=None, cost_status="missing")], principal)
    assert hidden == report(session, [row()], principal)
    (group,) = hidden.currencies
    for total in (group.overall, group.stores["s1"], group.owners["A"]):
        assert total.order_profit is total.margin_pct is total.profit_warning is None
        assert total.missing == {"sales_amount": 0}
    assert group.differences == {"stores": {}, "owners": {}}


def test_missing_profit_without_margin_permission(session):
    principal = Principal("42", frozenset({PAGE, GROSS}))
    (group,) = report(session, [row(gross_profit_amount=None)], principal).currencies
    assert group.overall.order_profit == 0
    assert group.overall.margin_pct is None
    assert group.overall.profit_warning


@pytest.mark.parametrize("unit", ["CAD", None])
def test_foreign_or_unknown_profit_unit_cannot_create_zero_margin(session, unit):
    result = report(session, [row(gross_profit_currency_code=unit)])
    usd = next(group for group in result.currencies if group.currency_code == "USD")
    assert usd.overall.margin_pct is None
    assert usd.overall.missing["currency_mismatch"] == 1


def test_no_page_or_no_scope(session):
    with pytest.raises(ApiError):
        report(session, [], Principal("42", frozenset({"sales:daily-sales:read"})))
    with (
        patch.object(RbacRepository, "resolve_user_data_scope", return_value=set()),
        pytest.raises(ApiError),
    ):
        report(session, [])
    session.scalars.assert_not_called()


def test_field_visibility_including_currency_metadata(session):
    result = report(
        session, [row(ad_spend_currency_code="CAD")], Principal("42", frozenset({PAGE, MARGIN}))
    )
    (group,) = result.currencies
    for t in (group.overall, group.stores["s1"], group.owners["A"]):
        assert t.sales == Decimal("100.0001")
        assert t.order_profit is t.margin_pct is t.ads is t.sem is t.ads_including_sem is None
        assert t.missing == {"sales_amount": 0}
    total = (
        report(session, [row()], Principal("42", frozenset({PAGE, GROSS}))).currencies[0].overall
    )
    assert total.order_profit == 20 and total.margin_pct is None


@pytest.mark.parametrize(
    ("code", "start", "end"),
    [
        ("REPORT-03", DAY, END),
        ("REPORT-04", END, DAY),
        ("REPORT-05", None, DAY),
        ("REPORT-01", DAY, DAY),
    ],
)
def test_invalid_window(session, code, start, end):
    with pytest.raises(ValueError):
        report(session, [], code=code, start=start, end=end)
    session.scalars.assert_not_called()


@pytest.mark.parametrize(
    "actor", [Principal("42", is_super_admin=True), Principal("42", frozenset({"*"}))]
)
def test_report_scope_preserves_global_access(session, actor):
    from app.modules.alert_scripts.report_scope import scopes

    assert scopes(session, actor) == (frozenset({"a", "b"}), {"*"})


def test_report_scope_uses_effective_store_grants(session):
    from app.modules.alert_scripts.report_scope import scopes

    with patch.object(RbacRepository, "resolve_business_scope", side_effect=[{"a"}, {"s1"}]):
        assert scopes(session, FULL) == (frozenset({"a"}), {"s1"})
