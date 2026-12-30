"""Task-center release and completion contracts, using no application database."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage import release_policy as policy
from app.modules.base_data_linkage import task_center as tc
from app.modules.base_data_linkage.dispatch import BatchOutcome

NOW = datetime(2026, 12, 14, tzinfo=UTC)


@pytest.mark.parametrize("operating,wfs", [(False, False), (False, True)])
def test_operating_gate_blocks_consumer(monkeypatch, operating, wfs):
    monkeypatch.delenv("SZZSBJ_LOCAL_LINKAGE", raising=False)
    monkeypatch.setattr(policy, "OPERATING_LINKAGE_RELEASED", operating)
    monkeypatch.setattr(policy, "ACTUAL_WFS_SALES_DATE_RELEASED", wfs)
    assert tc.ready_processor() is None


@pytest.mark.parametrize("wfs", [False, True])
def test_operating_processor_is_independent(monkeypatch, wfs):
    from app.modules.base_data_linkage import consumer

    processor = MagicMock()
    builder = MagicMock(return_value=processor)
    monkeypatch.setattr(consumer, "build_staged_processor", builder)
    monkeypatch.setattr(policy, "OPERATING_LINKAGE_RELEASED", True)
    monkeypatch.setattr(policy, "ACTUAL_WFS_SALES_DATE_RELEASED", wfs)
    assert tc.ready_processor() is processor
    builder.assert_called_once_with()


@pytest.mark.parametrize(
    "errors,queued,running,failed,expected",
    [
        (0, 0, 0, 0, None),
        (0, 1, 0, 0, "BASE_LINKAGE_QUEUE_PENDING"),
        (0, 0, 1, 0, "BASE_LINKAGE_QUEUE_PENDING"),
        (1, 1, 0, 0, "BASE_LINKAGE_QUEUE_ERRORS"),
        (0, 0, 0, 1, "BASE_LINKAGE_QUEUE_ERRORS"),
    ],
)
def test_terminal_result_accounts_for_remaining_work(errors, queued, running, failed, expected):
    result = BatchOutcome(1, 1 - errors, errors, queued, running, failed)
    status, code, message = tc.batch_terminal(result)
    assert code == expected
    assert status == ("succeeded" if expected is None else "failed")
    assert bool(message) == bool(expected)


@pytest.mark.parametrize(
    "has_lock,expires,run_status",
    [
        (False, 1, "running"),
        (True, 0, "running"),
        (True, 1, "canceled"),
        (True, 1, None),
    ],
)
def test_fence_rejects_stale_or_terminal_run(monkeypatch, has_lock, expires, run_status):
    session = MagicMock()
    lock = SimpleNamespace(expires_at=NOW + timedelta(seconds=expires), heartbeat_at=None)
    run = SimpleNamespace(status=run_status) if run_status is not None else None
    session.scalar.side_effect = [lock if has_lock else None, run]
    monkeypatch.setattr(q, "_now", lambda _session: NOW)
    with pytest.raises(q.LinkageLeaseLostError, match="BASE_LINKAGE_TASK_LEASE_LOST"):
        tc._fence(session, uuid4())
    assert lock.heartbeat_at is None
    session.commit.assert_not_called()


def test_fence_uses_database_time_and_does_not_commit(monkeypatch):
    session = MagicMock()
    lock = SimpleNamespace(expires_at=NOW + timedelta(seconds=1), heartbeat_at=None)
    session.scalar.side_effect = [lock, SimpleNamespace(status="running")]
    monkeypatch.setattr(q, "_now", lambda _session: NOW)
    tc._fence(session, uuid4())
    assert lock.heartbeat_at == NOW
    assert lock.expires_at == NOW + timedelta(minutes=10)
    session.commit.assert_not_called()


def test_release_defaults_remain_closed(monkeypatch):
    monkeypatch.delenv("SZZSBJ_LOCAL_LINKAGE", raising=False)
    assert policy.OPERATING_LINKAGE_RELEASED is False
    assert policy.ACTUAL_WFS_SALES_DATE_RELEASED is False
    assert tc.ready_processor() is None


@pytest.mark.parametrize(
    ("env", "host", "allowed"),
    [("local", "127.0.0.1", True), ("production", "127.0.0.1", False), ("dev", "db", False)],
)
def test_dev_gate(monkeypatch, env, host, allowed):
    from app.core import config

    monkeypatch.setenv("SZZSBJ_LOCAL_LINKAGE", "1")
    monkeypatch.setattr(
        config, "get_settings", lambda: SimpleNamespace(app_env=config.AppEnvironment(env))
    )
    monkeypatch.setattr(config, "get_database_url", lambda _: SimpleNamespace(host=host, query={}))
    assert policy.local_linkage_enabled() is allowed
    assert policy.ACTUAL_WFS_SALES_DATE_RELEASED is False


def test_lock_wait_warns_once_then_resets_after_progress():
    busy = BatchOutcome(0, 0, 0, 214, 0, 0, lock_wait=True)
    state = {}
    for seconds, expected in [
        (0, "LOCK_WAIT"),
        (60, "LOCK_WAIT"),
        (599, "LOCK_WAIT"),
        (600, "LOCK_STALLED"),
        (660, "LOCK_STILL_WAITING"),
    ]:
        status, code, _, event, state = tc._batch_report(
            busy, NOW + timedelta(seconds=seconds), state
        )
        assert event == "BASE_LINKAGE_" + expected
        assert state["wait_since"] == NOW.isoformat()
        assert (status, code) == (("failed", event) if seconds == 600 else ("succeeded", None))
    progress = BatchOutcome(4, 4, 0, 210, 0, 0, sku_progress=True)
    resumed = tc._batch_report(progress, NOW + timedelta(minutes=12), state)
    assert resumed[3] == "BASE_LINKAGE_LOCK_RESUMED"
    assert (
        tc._batch_report(busy, NOW + timedelta(minutes=13), resumed[4])[3]
        == "BASE_LINKAGE_LOCK_WAIT"
    )
    empty = BatchOutcome(0, 0, 0, 0, 0, 0)
    assert (
        tc._batch_report(empty, NOW + timedelta(minutes=12), state)[3]
        == "BASE_LINKAGE_LOCK_DRAINED"
    )


@pytest.mark.parametrize(
    "result",
    [
        BatchOutcome(0, 0, 0, 214, 0, 0),
        BatchOutcome(0, 0, 0, 214, 1, 0, lock_wait=True),
        BatchOutcome(1, 0, 1, 214, 0, 0, lock_wait=True),
        BatchOutcome(0, 0, 0, 214, 0, 1, lock_wait=True),
    ],
)
def test_lock_wait_does_not_suppress_other_failures(result):
    prior = {"wait_since": NOW.isoformat(), "wait_alerted": True}
    report = tc._batch_report(result, NOW, prior)
    assert report[:3] == tc.batch_terminal(result)
    assert report[0] == "failed" and "wait_since" not in report[4]
