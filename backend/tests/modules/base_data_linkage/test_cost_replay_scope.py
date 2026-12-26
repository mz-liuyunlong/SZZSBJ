"""Offline safety contracts for the single-day cost replay and writer fence."""

from datetime import date
from unittest.mock import MagicMock

import pytest

from app.modules.integration_sync import data_pages_business_rules_v4 as v4
from app.modules.integration_sync import data_pages_sem_source as sem
from app.modules.integration_sync.data_pages_ad_spend_recovery import recover_standard_ad_spend
from app.modules.integration_sync.data_pages_business_rules_v3 import (
    DataPagesRealSyncRunner as HistoricalAdRunner,
)
from app.modules.integration_sync.data_pages_sample_isolation import mark_isolated_sample_finance

DAY = date(2026, 11, 30)
OTHER = date(2026, 11, 29)


def runner():
    return v4.DataPagesRealSyncRunner(
        session=MagicMock(),
        client=None,
        source_account_ref="synthetic",
        business_date=DAY,
        page_size=100,
        campaign_type="SP",
        max_advertisers=20,
    )


@pytest.mark.parametrize(
    "field", ["_refund_affected_business_dates", "_sample_affected_business_dates"]
)
def test_cost_only_refuses_secondary_day_before_writes(monkeypatch, field):
    instance = runner()
    setattr(instance, field, (OTHER,))
    daily = MagicMock()
    order = MagicMock()
    monkeypatch.setattr(HistoricalAdRunner, "_refresh_daily_sales_mart", daily)
    monkeypatch.setattr(HistoricalAdRunner, "_refresh_order_profit_mart", order)
    with pytest.raises(ValueError, match="BASE_LINKAGE_RECONCILIATION_FAILED"):
        instance._refresh_daily_sales_mart(expected_day=DAY)
    daily.assert_not_called()
    order.assert_not_called()
    assert instance.business_date == DAY


def test_cost_only_refuses_wrong_requested_day(monkeypatch):
    instance = runner()
    daily = MagicMock()
    monkeypatch.setattr(HistoricalAdRunner, "_refresh_daily_sales_mart", daily)
    with pytest.raises(ValueError, match="BASE_LINKAGE_RECONCILIATION_FAILED"):
        instance._refresh_daily_sales_mart(expected_day=OTHER)
    daily.assert_not_called()


def test_cost_only_replays_exactly_one_day(monkeypatch):
    instance = runner()
    calls = []

    def daily(r):
        calls.append(("daily", r.business_date))
        return 2

    def order(r):
        calls.append(("order", r.business_date))
        return 1

    monkeypatch.setattr(HistoricalAdRunner, "_refresh_daily_sales_mart", daily)
    monkeypatch.setattr(HistoricalAdRunner, "_refresh_order_profit_mart", order)
    monkeypatch.setattr(v4, "snapshot_automatic_marts", MagicMock())
    check = MagicMock()
    monkeypatch.setattr(v4, "validate_automatic_mart_replay", check)
    assert instance._refresh_daily_sales_mart(expected_day=DAY) == 2
    assert instance._refresh_order_profit_mart() == 1
    assert calls == [("daily", DAY), ("order", DAY)] * 2
    check.assert_called_once()


@pytest.mark.parametrize("writer", [recover_standard_ad_spend, mark_isolated_sample_finance])
def test_direct_writer_acquires_shared_fence_before_sql(monkeypatch, writer):
    session = MagicMock()
    lock = MagicMock(side_effect=RuntimeError("synthetic_lock_failure"))
    monkeypatch.setattr(sem, "lock_sem_mart", lock)
    with pytest.raises(RuntimeError, match="synthetic_lock_failure"):
        writer(session, "synthetic", DAY)
    lock.assert_called_once_with(session, "synthetic", DAY)
    session.execute.assert_not_called()
    session.commit.assert_not_called()
