"""Shared task/preflight cycle regression tests without a live database."""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from app.modules.listing_rule_config.calculation_cycle import resolve_listing_cycle
from app.modules.listing_rule_config.release_preflight import read_coverage
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CHINA = ZoneInfo("Asia/Shanghai")


@pytest.mark.parametrize(
    ("now", "expected_day", "expected_cutoff"),
    [
        (datetime(2026, 12, 9, 17, 0, tzinfo=CHINA), date(2026, 12, 8), date(2026, 12, 6)),
        (datetime(2026, 12, 9, 22, 29, tzinfo=CHINA), date(2026, 12, 8), date(2026, 12, 6)),
        (datetime(2026, 12, 9, 22, 30, tzinfo=CHINA), date(2026, 12, 9), date(2026, 12, 7)),
        (datetime(2026, 7, 9, 22, 30, tzinfo=CHINA), date(2026, 7, 9), date(2026, 7, 7)),
    ],
)
def test_default_cycle_uses_china_execution_time(now, expected_day, expected_cutoff):
    session = MagicMock()
    session.scalar.return_value = None
    cycle = resolve_listing_cycle(session, now=now)
    assert cycle.rule_version == 0
    assert cycle.schedule_date_cn == expected_day
    assert cycle.cutoff_date_la == expected_cutoff


def test_custom_execution_time_and_rule_version_are_shared_with_preflight():
    now = datetime(2026, 12, 9, 8, 0, tzinfo=CHINA)
    config = ListingGradeRuleConfig(execution_time="06:15", short_days=10, medium_days=21)
    session = MagicMock()
    session.scalar.return_value = SimpleNamespace(
        version=23,
        effective_from=datetime(2026, 12, 8, 6, 15, tzinfo=CHINA),
        config_json=config.model_dump(mode="json"),
    )
    cycle = resolve_listing_cycle(session, now=now, scheduled=True)
    assert cycle == resolve_listing_cycle(session, now=now)
    assert cycle.rule_version == 23
    assert cycle.schedule_date_cn == date(2026, 12, 9)
    # 06:15 China time is still the prior LA calendar day.
    assert cycle.cutoff_date_la == date(2026, 12, 6)
    session.execute.return_value.mappings.return_value = []
    assert read_coverage(session, cycle) == []
    statement, params = session.execute.call_args.args
    assert params == {
        "cycle_config_json": config.model_dump_json(),
        "cycle_cutoff": date(2026, 12, 6),
    }
    assert "CURRENT_TIMESTAMP" not in str(statement)
    assert "biz_listing_grade_rule_versions" not in str(statement)


def test_scheduled_execution_before_due_is_rejected():
    session = MagicMock()
    session.scalar.return_value = None
    with pytest.raises(RuntimeError, match="LISTING_SCHEDULE_NOT_DUE"):
        resolve_listing_cycle(
            session, now=datetime(2026, 12, 9, 22, 29, tzinfo=CHINA), scheduled=True
        )


def test_rule_not_effective_at_selected_cycle_is_rejected_for_both_modes():
    session = MagicMock()
    config = ListingGradeRuleConfig(execution_time="22:30")
    session.scalar.return_value = SimpleNamespace(
        version=24,
        effective_from=datetime(2026, 12, 9, 10, 0, tzinfo=CHINA),
        config_json=config.model_dump(mode="json"),
    )
    now = datetime(2026, 12, 9, 17, 0, tzinfo=CHINA)
    with pytest.raises(RuntimeError, match="LISTING_RULE_CYCLE_NOT_EFFECTIVE"):
        resolve_listing_cycle(session, now=now)
