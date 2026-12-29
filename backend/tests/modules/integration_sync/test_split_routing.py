from unittest.mock import patch
from uuid import uuid4

import pytest

from app import celery_app as ca
from app.modules.integration_sync import tasks
from app.modules.integration_sync.execution_registry import EXECUTION_FAMILIES


def test_split_registry(monkeypatch):
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    monkeypatch.setenv("INTEGRATION_SYNC_SPLIT_ENABLED", "1")
    app = ca.create_celery_app()
    declared = {q.name for q in app.conf.task_queues}
    assert set(ca.SYNC_QUEUES.values()) <= declared
    assert {p for p, _ in EXECUTION_FAMILIES} == set(ca.SYNC_QUEUES)
    assert app.conf.beat_schedule["ads-campaign-reconcile"]["options"]["queue"] == "sync-lingxing"
    with patch.object(tasks.execute_sync_run, "apply_async") as send:
        for provider, expected in ca.SYNC_QUEUES.items():
            run = uuid4()
            tasks._publish_reserved(run, 30, 45, provider)
            assert (
                send.call_args.kwargs["queue"] == send.call_args.kwargs["routing_key"] == expected
            )
            assert send.call_args.kwargs["args"] == (str(run),)
        send.reset_mock()
        with pytest.raises(tasks.TaskDispatchError):
            tasks._publish_reserved(uuid4(), 30, 45, "unknown")
        send.assert_not_called()
