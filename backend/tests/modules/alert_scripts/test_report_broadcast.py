"""Tests for REPORT-03/04/05 performance broadcast (W-01)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.celery_app import create_celery_app
from app.modules.alert_scripts import performance_broadcast as pb

SHANGHAI = ZoneInfo("Asia/Shanghai")


class _MappingResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return _MappingResult(self._rows)


class _FakeSession:
    def __init__(self, *, scalar=None, rows=()):
        self.scalar_value = scalar
        self.rows = list(rows)
        self.scalar_calls = []
        self.execute_calls = []

    def scalar(self, statement, params=None):
        self.scalar_calls.append((str(statement), params))
        return self.scalar_value

    def execute(self, statement, params=None):
        self.execute_calls.append((str(statement), params))
        return _Result(self.rows)


def _row(**overrides):
    values = {
        "business_date_la": date(2026, 12, 16),
        "store_id": "s1",
        "store_name": "店铺A",
        "owner_ref": "张三",
        "sales_currency_code": "USD",
        "gross_profit_currency_code": "USD",
        "ad_spend_currency_code": "USD",
        "sales_amount": Decimal("100"),
        "gross_profit_amount": Decimal("20"),
        "ad_spend_amount": Decimal("0"),
        "sem_ad_spend_amount": Decimal("0"),
        "cost_status": "complete",
    }
    values.update(overrides)
    return values


def _now(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 9, 5, tzinfo=SHANGHAI)


def test_report_window_04_and_05_contract_examples() -> None:
    assert pb.report_window("REPORT-04", date(2026, 12, 28)) == (
        date(2026, 12, 19),
        date(2026, 12, 25),
    )
    assert pb.report_window("REPORT-05", date(2026, 12, 28)) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
    )


@pytest.mark.parametrize(
    "today",
    [date(2026, 12, 25), date(2026, 12, 26), date(2026, 12, 27), date(2026, 12, 28)],
)
def test_report_week_ends_on_most_recent_friday(today: date) -> None:
    window = pb.report_window("REPORT-04", today)
    assert window is not None
    start, end = window
    assert end == date(2026, 12, 25)
    assert (end - start).days == 6
    assert end.weekday() == 4


def test_report_month_handles_leap_and_year_boundary() -> None:
    assert pb.report_window("REPORT-05", date(2024, 3, 1)) == (
        date(2024, 2, 1),
        date(2024, 2, 29),
    )
    assert pb.report_window("REPORT-05", date(2025, 1, 15)) == (
        date(2024, 12, 1),
        date(2024, 12, 31),
    )


def test_report_window_03_needs_explicit_latest_business_date() -> None:
    assert pb.report_window("REPORT-03", date(2026, 12, 28)) is None
    window = pb.report_window(
        "REPORT-03", date(2026, 12, 28), latest_business_date=date(2026, 12, 16)
    )
    assert window == (
        date(2026, 12, 16),
        date(2026, 12, 16),
    )
    with pytest.raises(ValueError):
        pb.report_window("REPORT-99", date(2026, 12, 28))


def test_evaluate_report_03_uses_latest_date_and_reports_currency_totals(monkeypatch) -> None:
    monkeypatch.delenv(pb.EXCLUDED_STORES_ENV, raising=False)
    session = _FakeSession(scalar=date(2026, 12, 16), rows=[_row()])
    result = pb.evaluate_performance_broadcast(session, "REPORT-03", _now(date(2026, 12, 28)))
    assert result.rule_code == "REPORT-03"
    assert result.data_date == date(2026, 12, 16)
    assert result.skipped is None
    assert result.stats["rows"] == 1
    assert result.stats["currencies"] == 1
    body = result.broadcasts["REPORT-03"]
    assert "2026-12-16" in body and "销售额" in body and "毛利" in body
    # the report window scalar is bounded to the Shanghai calendar date
    assert any(
        params and params.get("today") == date(2026, 12, 28) for _, params in session.scalar_calls
    )


def test_evaluate_report_03_no_data_is_silent() -> None:
    session = _FakeSession(scalar=None, rows=[])
    result = pb.evaluate_performance_broadcast(session, "REPORT-03", _now(date(2026, 12, 28)))
    assert result.skipped == "NO_DATA"
    assert result.messages == [] and result.broadcasts == {}


def test_evaluate_excludes_configured_store_before_totals(monkeypatch) -> None:
    monkeypatch.delenv(pb.EXCLUDED_STORES_ENV, raising=False)
    excluded = "CN2502-悦斯电子(陈文胜）"
    session = _FakeSession(
        scalar=date(2026, 12, 16),
        rows=[_row(), _row(store_id="s2", store_name=excluded, sales_amount=Decimal("999"))],
    )
    result = pb.evaluate_performance_broadcast(session, "REPORT-03", _now(date(2026, 12, 28)))
    assert result.stats["source_rows"] == 2
    assert result.stats["excluded_rows"] == 1
    assert result.stats["rows"] == 1
    assert "999" not in result.broadcasts["REPORT-03"]

    monkeypatch.setenv(pb.EXCLUDED_STORES_ENV, "some-other-store")
    result2 = pb.evaluate_performance_broadcast(session, "REPORT-03", _now(date(2026, 12, 28)))
    assert result2.stats["excluded_rows"] == 0 and result2.stats["rows"] == 2


def test_evaluate_keeps_currencies_separate(monkeypatch) -> None:
    monkeypatch.delenv(pb.EXCLUDED_STORES_ENV, raising=False)
    rows = [
        _row(),
        _row(
            store_id="s2",
            sales_currency_code="CNY",
            gross_profit_currency_code="CNY",
            ad_spend_currency_code="CNY",
        ),
    ]
    session = _FakeSession(scalar=date(2026, 12, 16), rows=rows)
    result = pb.evaluate_performance_broadcast(session, "REPORT-03", _now(date(2026, 12, 28)))
    assert result.stats["currencies"] == 2
    assert "[USD]" in result.broadcasts["REPORT-03"]
    assert "[CNY]" in result.broadcasts["REPORT-03"]


def test_report_tasks_and_beat_entries_are_registered() -> None:
    schedule = create_celery_app(broker_url="memory://").conf.beat_schedule
    expected = {
        "alert-scripts-report-03": "alert_scripts.report_03",
        "alert-scripts-report-04": "alert_scripts.report_04",
        "alert-scripts-report-05": "alert_scripts.report_05",
    }
    for key, task in expected.items():
        assert schedule[key]["task"] == task
    assert schedule["alert-scripts-report-03"]["schedule"].hour == {1}
    assert schedule["alert-scripts-report-03"]["schedule"].minute == {5}
    assert schedule["alert-scripts-report-04"]["schedule"].day_of_week == {1}
    assert schedule["alert-scripts-report-05"]["schedule"].day_of_month == {1}


def test_stable_store_exclusions(monkeypatch) -> None:
    monkeypatch.setenv(pb.EXCLUDED_STORES_ENV, "id:s2, code:ZZ0042, legacy")
    values = pb.excluded_stores()
    assert pb._excluded(dict(store_id="s2", store_name="renamed"), values)
    assert pb._excluded(dict(store_name="ZZ0042-renamed"), values)
    assert pb._excluded(dict(store_name="legacy"), values)
    assert not pb._excluded(dict(store_id="s21", store_name="ZZ00421-other"), values)
    monkeypatch.setenv(pb.EXCLUDED_STORES_ENV, "")
    assert not pb._excluded(dict(store_id="s2"), pb.excluded_stores())
