"""Tests for the opt-in Listing evaluation scheduler."""

from datetime import UTC, datetime

from app.modules.listing_rule_config import tasks
from app.modules.listing_rule_config.models import ListingGradeRuleVersion


def test_retired_scheduler_never_opens_database(monkeypatch):
    from app.db import session as db_session

    def forbid_database(*args, **kwargs):
        raise AssertionError("Retired scheduler must not open database")

    monkeypatch.setattr(db_session, "get_engine", forbid_database)
    monkeypatch.setattr(db_session, "get_session_factory", forbid_database)
    monkeypatch.setattr(tasks, "get_engine", forbid_database, raising=False)

    assert tasks.scheduler_tick.run() is None
    assert tasks.lifecycle_scheduler_tick.run() is None


def test_schedule_default_is_china_2230():
    from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

    assert ListingGradeRuleConfig().execution_time == "22:30"


def test_pending_schedule_supersedes_old_boundary_without_early_run() -> None:
    now = datetime(2026, 1, 15, 14, 30, tzinfo=UTC)  # 22:30 China time
    pending = ListingGradeRuleVersion(
        version=2,
        config_json={"execution_time": "23:00"},
        effective_from=datetime(2026, 1, 15, 15, 0, tzinfo=UTC),
        created_at=now,
        created_by="synthetic-operator",
        change_reason="synthetic schedule change",
    )

    assert tasks.rule_is_due(pending, now) is False
    assert tasks.rule_is_due(pending, pending.effective_from) is True


def test_schedule_moved_earlier_does_not_catch_up_before_effective_date() -> None:
    now = datetime(2026, 1, 15, 15, 30, tzinfo=UTC)  # 23:30 China time
    pending = ListingGradeRuleVersion(
        version=2,
        config_json={"execution_time": "22:30"},
        effective_from=datetime(2026, 1, 16, 14, 30, tzinfo=UTC),
        created_at=now,
        created_by="synthetic-operator",
        change_reason="synthetic schedule change",
    )

    assert tasks.rule_is_due(pending, now) is False
