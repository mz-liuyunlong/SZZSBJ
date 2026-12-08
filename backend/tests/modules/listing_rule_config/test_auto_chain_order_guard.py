"""Reject a diagnostic completed from a lifecycle state older than the current run."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

from app.modules.listing_rule_config import tasks


def test_lifecycle_must_finish_before_diagnostic_starts():
    session = MagicMock()
    get_row = session.execute.return_value.mappings.return_value.first
    day = date(2026, 12, 8)
    cutoff = date(2026, 12, 6)
    start = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    for finish, expected in (
        (None, False),
        (start + timedelta(seconds=1), False),
        (start, True),
        (start - timedelta(seconds=1), True),
    ):
        get_row.return_value = {
            "status": "succeeded",
            "cutoff_date_la": cutoff,
            "rule_version": 2,
            "finished_at": finish,
        }
        assert (
            tasks._lifecycle_ready(session, today=day, cutoff=cutoff, version=2, before=start)
            is expected
        )


def test_lifecycle_chronology_does_not_replace_original_scope_gate():
    session = MagicMock()
    now = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    cutoff = date(2026, 12, 6)
    row = {
        "status": "succeeded",
        "cutoff_date_la": cutoff,
        "rule_version": 1,
        "finished_at": now,
    }
    session.execute.return_value.mappings.return_value.first.return_value = row
    assert not tasks._lifecycle_ready(
        session, today=now.date(), cutoff=cutoff, version=2, before=now
    )
