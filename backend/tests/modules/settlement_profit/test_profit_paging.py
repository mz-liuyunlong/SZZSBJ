"""Read-only parity tests for the paged display. No database or live accounts."""

from datetime import UTC, datetime

import pytest

from app.modules.settlement_profit.store_month.paging import PageRequest, project_row, sort_value
from app.modules.settlement_profit.store_month.schemas import ProfitRow
from app.modules.settlement_profit.store_month.service import MONEY_COLUMNS, _display_page


def row(i, **patch):
    data = dict.fromkeys(MONEY_COLUMNS, "0.0000")
    data.update(
        store_id=str(i % 2),
        store_name="合成店",
        item_id=str(i),
        msku=None,
        sku=f"SKU-{i % 3}",
        owner_id=None,
        bill_month="2026-11-01",
        period_start=None,
        period_end=None,
        quantity=str(i),
        sales_usd="10.5100",
        purchase_cny="1",
        head_cny="0",
        last_leg_cny="0",
        cost_total_cny="1",
        cost_total_usd="0.1500",
        cost_incomplete_lines=0,
        settlement_profit_usd=str(i - 3),
        settlement_profit_cny=str(7 * (i - 3)),
        company_cost_cny=None,
        net_profit_cny=None,
        profit_margin=None,
        packing_fee_usd=None,
        fx_status="final",
        fx_rate="7",
        data_gaps=[],
        flags=[],
        calc_version=1,
        updated_at=datetime(2026, 11, 1, tzinfo=UTC),
    )
    return ProfitRow(**(data | patch))


def page(rows, n, size, request=None):
    return _display_page(
        (r.model_copy(deep=True) for r in rows),
        {},
        set(),
        True,
        True,
        n,
        size,
        True,
        True,
        {},
        request,
    )


@pytest.mark.parametrize("currency", ["USD", "CNY"])
def test_page_matches_original(currency):
    rows = [row(i) for i in range(11)] + [
        row(11, settlement_profit_usd=None, settlement_profit_cny=None, data_gaps=["sem", "ad_sp"]),
        row(12, item_id="2"),
    ]
    original = page(rows, 1, 100)
    pages = [page(rows, n, 5, PageRequest(currency)) for n in (1, 2, 3)]
    for result in pages:
        assert result["totals"] == original["totals"]
        assert result["stats"].item_count == 12 and result["stats"].sku_count == 3
        assert result["stats"].missing["sem"] == 1 and result["stats"].missing["margin"] == 1
        assert result["stats"].missing["offsite"] == 1
    assert [r.model_dump(exclude={"display", "fee_parts"}) for p in pages for r in p["items"]] == [
        r.model_dump(exclude={"display", "fee_parts"}) for r in original["items"]
    ]


def test_stable_global_sort_missing_last():
    rows = [
        row(1, settlement_profit_usd=None),
        row(2, settlement_profit_usd="8"),
        row(3, settlement_profit_usd="8"),
        row(4, settlement_profit_usd="-1"),
    ]
    for desc, expected in [(True, ["2", "3", "4", "1"]), (False, ["4", "2", "3", "1"])]:
        assert [
            r.item_id
            for n in [1, 2]
            for r in page(rows, n, 2, PageRequest("USD", "profit_usd", desc))["items"]
        ] == expected
    assert sort_value(row(10), "item", "USD") > sort_value(row(2), "item", "USD")
    assert sort_value(row(1), "profit_usd", "CNY") == -14


def test_detail_only_for_same_version_and_rate():
    source = row(
        1,
        fee_parts={"sales_usd": {"sale": "10.51"}},
        income_status="current",
        display_fx_rate="7.1",
        ad_sb_usd="1.2345",
        data_gaps=["ad_sp"],
    )
    result = project_row(source, PageRequest("CNY"))
    assert result.fee_parts is None and result.display.values["sales_usd"] == "74.62100"
    assert result.display.values["offsite"] == "8.76495"
    detail = PageRequest("CNY", detail=result.display.version)
    assert project_row(source, detail).fee_parts == source.fee_parts
    source.calc_version += 1
    assert project_row(source, detail).fee_parts is None
    source.display_fx_rate = None
    assert project_row(source, detail).display.values["sales_usd"] is None


@pytest.mark.parametrize("currency", ["USD", "CNY"])
def test_current_income_and_fee_parts_match_original(currency):
    scope = ("1", "p")
    source = {
        scope: {
            "fee_parts_v1": {"i:1": {"commission_usd": {"Sale / Commission on Product": "-1"}}},
            "income_v1": {"month": "2026-11", "rate": "7.1", "pending": 0, "items": {}},
            "platform_fees_v1": {
                "issues": [],
                "items": {"i:1": {"parts": {"packingFee": "-0.30"}}},
            },
        }
    }

    def query(request):
        return _display_page(
            [row(1, commission_usd="-1")],
            {},
            {scope},
            True,
            True,
            1,
            100,
            True,
            True,
            source,
            request,
        )

    original = query(None)
    result = query(PageRequest(currency))
    assert original["totals"] == result["totals"]
    assert original["items"][0].income_status == "current"
    item = result["items"][0]
    assert item.fee_parts is None
    assert result["stats"].values["sales_usd"] == ("10.5100" if currency == "USD" else "74.62100")
    detail = query(PageRequest(currency, detail=item.display.version))["items"][0]
    assert detail.model_dump(exclude={"display"}) == original["items"][0].model_dump(
        exclude={"display"}
    )
    assert (
        detail.display.components["commission_usd"]["Sale / Commission on Product"].percent
        == "100.00"
    )
    assert detail.display.components["other_platform_fees_usd"]["packingFee"].amount == (
        "-0.3000" if currency == "USD" else "-2.13000"
    )


def test_period_paging_and_stale_period(monkeypatch):
    from types import SimpleNamespace

    from app.modules.settlement_profit.store_month import service

    monkeypatch.setattr(service, "_names", lambda *_: {"1": "店铺"})
    monkeypatch.setattr(service, "months", lambda *_: [])
    monkeypatch.setattr(service, "_paid_profit", lambda *_: (None, "snapshot"))
    monkeypatch.setattr(service, "_confirmed_sem_stores", lambda *_: set())
    fields = set(service.MONEY_COLUMNS + service.NULLABLE_MONEY) | {
        "item_id",
        "msku",
        "sku",
        "owner_id",
        "cost_incomplete_lines",
        "fx_rate",
        "fx_status",
        "data_gaps",
        "flags",
    }
    source = row(1)
    day = source.bill_month
    key = ("1", "p")
    rec = SimpleNamespace(
        bill_month=day,
        updated_at=source.updated_at,
        calc_version=1,
        detail={
            "period_dates": [str(day), None, None],
            "store_profit": {"line_count": 3},
            "period_items_v1": [row(i).model_dump(include=fields) for i in [1, 2, 3]],
        },
    )

    def read(request=None):
        return service._period_summary(
            None,
            str(day),
            [],
            {key: (3, None, day, None, None)},
            {key: rec},
            None,
            2,
            2,
            True,
            True,
            True,
            True,
            {},
            request,
        )

    baseline = read()
    changed = read(PageRequest("USD", "quantity", True))
    assert changed.items[0].item_id == "1" and baseline.items[0].item_id == "3"
    assert changed.totals == baseline.totals and changed.stats.item_count == 3
    rec.detail["store_profit"]["line_count"] = 4
    blocked = read(PageRequest("USD"))
    assert blocked.period_pending == ["店铺"] and not blocked.items and not blocked.totals
