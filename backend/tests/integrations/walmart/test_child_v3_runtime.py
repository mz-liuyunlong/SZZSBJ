"""The actual entrypoints stay disabled by default; never exercise a live store."""

from __future__ import annotations

import json
from unittest.mock import Mock

from app.integrations.walmart.store_server import child_broker_runtime, child_worker_runtime
from app.integrations.walmart.store_server.v3_transport import V3StoreServerTransport

STORE = "HK2614"


def test_broker_refuses_raw_token_before_constructing_live_dependencies(monkeypatch):
    build = Mock(side_effect=AssertionError("unexpected configuration"))
    monkeypatch.setattr(child_broker_runtime, "_build", build)
    monkeypatch.setenv("SZZSBJ_WALMART_BOUND_STORE", STORE)
    event = {"version": 1, "operation": "issue_store_token", "store_code": STORE}
    monkeypatch.delenv(child_broker_runtime.ENABLE_ENV, raising=False)
    assert child_broker_runtime.main_handler(event, None)["success"] is False
    monkeypatch.setenv(child_broker_runtime.ENABLE_ENV, "1")
    assert child_broker_runtime.main_handler(event, None)["success"] is False
    build.assert_not_called()


def test_worker_health_does_not_execute_provider(monkeypatch):
    child = Mock()
    monkeypatch.setattr(child_worker_runtime, "_load", lambda: (STORE, child))
    health = {"operation": "health", "store_code": STORE}
    assert child_worker_runtime.handle(json.dumps(health).encode()) == {
        "success": True,
        "status": "CHILD_EXECUTOR_CONFIGURED",
        "store_code": STORE,
    }
    child.invoke.assert_not_called()
    assert child_worker_runtime.handle(b"x" * (child_worker_runtime.MAX_WIRE_BYTES + 1)) == {
        "success": False,
        "status": "WALMART_CHILD_UNAVAILABLE",
    }


def test_transport_health_preserves_exact_store_and_ssh_route():
    cloud = Mock()
    cloud.request.return_value = {
        "Result": {
            "InvokeResult": 0,
            "RetMsg": json.dumps(
                {"success": True, "status": "CHILD_BROKER_CONFIGURED", "store_code": STORE}
            ),
        }
    }
    runner = Mock(
        return_value=(
            0,
            json.dumps(
                {"success": True, "status": "CHILD_EXECUTOR_CONFIGURED", "store_code": STORE}
            ),
        )
    )
    transport = V3StoreServerTransport(
        hosts={STORE: "synthetic-child"},
        cloud_api=cloud,
        signer=Mock(),
        owner_approval=Mock(),
        operations=frozenset({"report_requests_list"}),
        runner=runner,
    )
    transport.readiness(STORE)
    request = cloud.request.call_args.args[1]
    assert request["Qualifier"] == "protected-child"
    assert request["FunctionName"] == "szzsbj-walmart-hk2614-token-broker"
    args = runner.call_args.args[0]
    assert args[-2:] == ["synthetic-child", "walmart-child-v3"]
    assert json.loads(runner.call_args.kwargs["data"]) == {
        "operation": "health",
        "store_code": STORE,
    }
