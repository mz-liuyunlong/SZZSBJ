from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.integration_sync.ad_daily import REPORTS
from app.modules.settlement_profit.store_month import archive_recon
from app.modules.settlement_profit.store_month.archive_ads import replay


def test_zero_requires_receipt():
    receipt = dict(pages=[{}], rows=0, usd="0")
    assert replay([{"data": []}], "SP", "A", receipt) == {}
    with pytest.raises(ValueError):
        replay([], "SP", "A", receipt)


def test_paid_replay_checks_amount():
    row = dict(
        advertiserId="A",
        campaignType=REPORTS["SP"].response_type,
        itemId="12",
        campaignId="3",
        adSpend="1.45",
    )
    pages = [{"data": {"list": [row]}}]
    receipt = dict(pages=[{}], rows=1, usd="1.45")
    assert list(replay(pages, "SP", "A", receipt).values()) == [("12", Decimal("1.45"))]
    with pytest.raises(ValueError):
        replay(pages, "SP", "A", dict(receipt, usd="1.46"))


def test_archive_requires_complete_local_pages(monkeypatch):
    day = date(2026, 10, 6)
    row = SimpleNamespace(
        walmart_total_payable=None,
        walmart_synced_at=None,
        walmart_account_rows=[],
        report_date=day,
        status="open",
        line_count=10,
        source_account_ref="account",
        store_id=1,
        store_name="A",
        currency_code="USD",
        period_end_date=day,
        report_key="k",
    )
    page = SimpleNamespace(store_code="A")
    db = SimpleNamespace(get=lambda *args: page)
    monkeypatch.setattr(archive_recon, "store_code", lambda *args: "A")
    summary = SimpleNamespace(
        page_rows=10, currency_code="USD", period_start_date=day, period_end_date=day
    )

    def read(db, **kw):
        assert kw["cache_only"]
        return summary

    monkeypatch.setattr(archive_recon, "_read_report", read)
    assert not archive_recon.for_month(db, [row])
    summary.page_rows = 11
    assert archive_recon.for_month(db, [row]) == {"k": summary}
    assert not archive_recon.for_month(db, [row, row])
    assert row.walmart_total_payable is None
    page.store_code = "B"
    assert not archive_recon.for_month(db, [row])
