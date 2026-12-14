"""Regression checks for the opt-in dedicated task-center execution queue."""

from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import uuid4

from app.celery_app import (
    INTEGRATION_QUEUE,
    INTEGRATION_SYNC_QUEUE,
    create_celery_app,
    integration_sync_execution_queue,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository

FLAG = "INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED"


def test_execution_queue_default_compatible(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    app = create_celery_app(broker_url="memory://")
    assert integration_sync_execution_queue() == INTEGRATION_QUEUE
    assert INTEGRATION_SYNC_QUEUE not in {q.name for q in app.conf.task_queues}
    route = app.amqp.router.route({}, "integration_sync.execute_sync_run")
    assert route["queue"].name == INTEGRATION_QUEUE


def test_execution_queue_does_not_move_finance_or_other_business(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED", "1")
    app = create_celery_app(broker_url="memory://")
    assert integration_sync_execution_queue() == INTEGRATION_SYNC_QUEUE
    assert INTEGRATION_SYNC_QUEUE in {q.name for q in app.conf.task_queues}
    router = app.amqp.router
    for task, expected in (
        ("integration_sync.execute_sync_run", INTEGRATION_SYNC_QUEUE),
        ("settlement_profit.order_review_recalc", INTEGRATION_QUEUE),
        ("settlement_profit.order_review_recalc_sweep", INTEGRATION_QUEUE),
        ("listing_lifecycle.scheduler_tick", INTEGRATION_QUEUE),
        ("business_connectors.notification_tick", "notifications"),
        ("ai_runtime.recover_keyword_jobs", "ai-keyword"),
    ):
        assert router.route({}, task)["queue"].name == expected
    assert (
        app.conf.beat_schedule["integration-sync-scheduler"]["options"]["queue"]
        == "integration-control"
    )


def test_reservation_lock_contention_defers_without_writing(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    session = MagicMock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.return_value = False
    repo = IntegrationSyncRepository(session)
    assert repo.reserve_dispatch(uuid4(), datetime.now(UTC)) is None
    session.add.assert_not_called()


def test_running_sync_defers_another_publication(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    session = MagicMock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.side_effect = [True, uuid4()]
    repo = IntegrationSyncRepository(session)
    assert repo.reserve_dispatch(uuid4(), datetime.now(UTC)) is None
    session.add.assert_not_called()


def test_outstanding_reservation_defers_publication(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    session = MagicMock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.side_effect = [True, None, 1]
    repo = IntegrationSyncRepository(session)
    assert repo.reserve_dispatch(uuid4(), datetime.now(UTC)) is None
    session.add.assert_not_called()


def test_newer_manual_request_cannot_jump_oldest_runnable(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    session = MagicMock()
    repo = IntegrationSyncRepository(session)
    monkeypatch.setattr(repo, "_dedicated_dispatch_available", lambda now: True)
    monkeypatch.setattr(repo, "list_recoverable_queued_run_ids", lambda now, limit: [uuid4()])
    assert repo.reserve_dispatch(uuid4(), datetime.now(UTC)) is None
    session.add.assert_not_called()
