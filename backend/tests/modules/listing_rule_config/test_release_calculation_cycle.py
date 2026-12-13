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
    session.execute.return_value.all.return_value = []
    assert read_coverage(session, cycle) == []
    statement = session.execute.call_args.args[0]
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


def test_preflight_uses_same_cycle_and_cache_for_all_scoped_listings(monkeypatch):
    from uuid import UUID

    from app.modules.listing_rule_config import evaluation_cycle

    cycle = SimpleNamespace(rule_version=2, cutoff_date_la=date(2026, 12, 6))
    session = MagicMock()
    ids = [UUID(int=i) for i in range(1, 5)]
    session.execute.return_value.all.return_value = [
        (ids[0], "account-a", "store-a"),
        (ids[1], "account-a", "store-a"),
        (ids[2], "account-a", "store-a"),
        (ids[3], "account-b", "store-b"),
    ]
    base = dict(
        current_stage=None,
        proposed_stage="滞销期",
        grade_action="publish",
        workflow_action="none",
        blockers=[],
    )
    inspector = MagicMock(
        side_effect=[
            base,
            {
                **base,
                "proposed_stage": None,
                "grade_action": "keep",
                "blockers": [
                    "DAILY_SALES_SYNC_FAILED:2026-12-05",
                    "DAILY_SALES_SYNC_FAILED:2026-12-06",
                ],
            },
            {**base, "grade_action": "workflow_pending", "workflow_action": "create_approve"},
            {
                **base,
                "current_stage": "已归档",
                "proposed_stage": "已归档",
                "grade_action": "clear",
            },
        ]
    )
    monkeypatch.setattr(evaluation_cycle, "inspect_listing", inspector)
    a, b = read_coverage(session, cycle)
    assert a["total_listings"] == 3 and b["total_listings"] == 1
    assert a["grade_publish_candidates"] == 1
    assert a["grade_keep_candidates"] == 1 and a["unclassified_proposals"] == 1
    assert a["workflow_review"] == 1 and a["workflow_actions"]["create_approve"] == 1
    assert b["grade_clear_candidates"] == 1
    assert sum(a["proposed_stages"].values()) + a["workflow_review"] == a["total_listings"]
    assert a["blocker_reasons"]["DAILY_SALES_SYNC_FAILED"] == 1
    calls = [c.kwargs for c in inspector.call_args_list]
    assert all(c["cycle"] is cycle for c in calls)
    assert len({id(c["window_totals"]) for c in calls}) == 1
    # Global release preflight must resolve SKU evidence
    # across all accounts included in its Listing scope.
    assert all(c["account_refs"] == frozenset({"account-a", "account-b"}) for c in calls)
    assert [c["listing_id"] for c in calls] == ids
    session.add.assert_not_called()
    session.commit.assert_not_called()


def test_preflight_bulk_uses_verified_snapshot(monkeypatch):
    from contextlib import contextmanager
    from uuid import UUID

    from app.modules.listing_rule_config import (
        batch_read_evidence,
        evaluation_cycle,
        sku_read_snapshot,
    )

    session = MagicMock()
    cycle = SimpleNamespace(rule_version=2, cutoff_date_la=date(2026, 12, 9))
    rows = [(UUID(int=1), "account-a", "store-a", "item-a")]
    session.execute.return_value.all.return_value = rows
    events = []

    @contextmanager
    def snapshot(db, refs):
        assert db is session and refs == frozenset({"account-a"})
        events.append("enter")
        yield
        events.append("exit")

    def configure(db, values):
        assert db is session and values == rows
        events.append("configure")

    def inspect(db, **kwargs):
        assert db is session and kwargs["listing_id"] == rows[0][0]
        assert kwargs["cycle"] is cycle
        events.append("inspect")
        return dict(
            current_stage=None,
            proposed_stage="滞销期",
            grade_action="publish",
            workflow_action="none",
            blockers=[],
        )

    monkeypatch.setattr(sku_read_snapshot, "read_only_sku_snapshot", snapshot)
    monkeypatch.setattr(batch_read_evidence, "configure_batch_reads", configure)
    monkeypatch.setattr(evaluation_cycle, "inspect_listing", inspect)
    result = read_coverage(session, cycle, bulk=True)
    assert events == ["enter", "configure", "inspect", "exit"]
    assert result[0]["grade_publish_candidates"] == 1
    session.add.assert_not_called()
    session.commit.assert_not_called()



def test_manual_request_before_schedule_uses_current_rule():
    from uuid import uuid4

    now = datetime(2026, 12, 9, 17, 0, tzinfo=CHINA)
    session = MagicMock()
    session.scalar.return_value = SimpleNamespace(
        version=24,
        effective_from=datetime(2026, 12, 9, 10, 0, tzinfo=CHINA),
        config_json=ListingGradeRuleConfig().model_dump(mode="json"),
    )
    key = uuid4()
    cycle = resolve_listing_cycle(session, now=now, manual=True, manual_task_id=key)
    assert cycle.rule_version == 24
    assert cycle.schedule_date_cn == date(2026, 12, 9)
    assert cycle.cutoff_date_la == date(2026, 12, 7)
    assert cycle.manual_task_id == key
    assert cycle.scheduled_at == now
