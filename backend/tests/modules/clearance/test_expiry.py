from datetime import date
from unittest.mock import Mock

import pytest

from app.modules.clearance import service
from app.modules.clearance.batch_read import _plan_sales_dates


@pytest.mark.parametrize(
    "deadline,available,sold,expected",
    [
        ("2026-12-31", 5, 2, "running"),
        (None, 5, 2, "running"),
        ("2026-12-30", 5, 2, "expired"),
        ("2026-12-29", 5, None, "expired"),
        ("2026-12-30", 0, 2, "done"),
        ("2026-12-30", 5, 10, "done"),
    ],
)
def test_reconcile_deadline(monkeypatch, deadline, available, sold, expected):
    session = Mock()
    row = dict(
        id="a",
        status="running",
        source_account_ref="s",
        store_id="x",
        item_id="y",
        sold_qty=2,
        approved_qty=10,
    )
    monkeypatch.setattr(service, "_application_row", Mock(return_value=row))
    monkeypatch.setattr(service, "la_today", lambda: date(2026, 12, 30))
    monkeypatch.setattr(
        service,
        "application_saved_metadata",
        Mock(return_value={"a": {"planned_completion_date": deadline}}),
    )
    monkeypatch.setattr(service, "_get_request_listing", Mock())
    monkeypatch.setattr(service, "current_available", Mock(return_value=available))
    sales = Mock(return_value=sold)
    monkeypatch.setattr(service, "_sales_since_approval", sales)
    event = Mock()
    monkeypatch.setattr(service, "_event", event)
    result = service.reconcile_application(session, "a", frozenset({"s"}))
    assert result["status"] == expected
    assert result["sold_qty"] == (sold if sold is not None else 2)
    if expected == "running":
        event.assert_not_called()
    else:
        assert event.call_args.args[2] == expected
        assert session.execute.call_args.args[1]["status"] == expected
    if expected == "expired":
        assert sales.call_args.kwargs["through"] == date.fromisoformat(deadline)
        row["status"] = "expired"
        event.reset_mock()
        assert service.reconcile_application(session, "a", frozenset({"s"}))["status"] == "expired"
        event.assert_not_called()


def test_late_expiration_preserves_sales_cutoff():
    row = dict(
        status="expired",
        submitted_at="2026-12-01T12:00:00Z",
        finished_at="2026-12-30T12:00:00Z",
        planned_completion_date="2026-12-25",
    )
    assert _plan_sales_dates(row, date(2026, 12, 30))[1] == date(2026, 12, 25)


def test_daily_reconciliation_skips_forced_and_closes_expired(monkeypatch):
    from app.modules.listing_rule_config.clearance_workflow import ACTOR, PREFIX

    session = Mock()
    session.execute.return_value.mappings.return_value.all.return_value = [
        dict(id="forced", source_account_ref="s", applicant_ref=ACTOR, note=PREFIX + "test"),
        dict(id="ordinary", source_account_ref="s", applicant_ref="user", note=""),
    ]
    reconcile = Mock(return_value={"status": "expired"})
    monkeypatch.setattr(service, "reconcile_application", reconcile)
    assert service.batch_reconcile_running(session) == {"checked": 1, "finished": 1}
    reconcile.assert_called_once_with(session, "ordinary", frozenset({"s"}))
