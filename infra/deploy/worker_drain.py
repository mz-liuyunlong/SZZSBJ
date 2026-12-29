"""Run on stdin in the API container. Only touch the explicitly named consumers."""

import os
import sys
import time

from celery import Celery


def run(control, action, nodes, queues, timeout=480):
    if action not in ("drain", "resume") or not nodes or len(set(nodes)) != len(nodes):
        raise ValueError("invalid worker operation")
    for node in nodes:
        service, sep, host = node.partition("@")
        if not sep or not host or service not in queues or not queues[service]:
            raise ValueError("unknown worker")
    inspector = control.inspect(destination=nodes, timeout=5)

    def subscriptions():
        result = inspector.active_queues() or {}
        if set(result) != set(nodes):
            raise RuntimeError("missing consumer")
        return {node: {q["name"] for q in result[node]} for node in nodes}

    expected = {node: queues[node.split("@")[0]] for node in nodes}
    current = subscriptions()
    for node in nodes:
        if not current[node] <= expected[node] or (
            action == "drain" and current[node] != expected[node]
        ):
            raise RuntimeError("unexpected subscriptions")
    for node in nodes:
        for name in sorted(
            current[node] if action == "drain" else expected[node] - current[node]
        ):
            fn = control.cancel_consumer if action == "drain" else control.add_consumer
            reply = fn(name, destination=[node], reply=True, timeout=5)
            if not reply or len(reply) != 1 or "ok" not in reply[0].get(node, {}):
                raise RuntimeError("queue change not acknowledged")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        actual = subscriptions()
        if action == "resume":
            if actual == expected:
                return
        elif not any(actual.values()):
            for query in (inspector.active, inspector.reserved, inspector.scheduled):
                state = query() or {}
                if set(state) != set(nodes) or any(state.values()):
                    break
            else:
                return
        time.sleep(2)
    raise TimeoutError("consumer state did not converge")


if __name__ == "__main__":
    from app.celery_app import celery_app

    dedicated = {
        "integration-sync",
        "integration-control",
        "sync-lingxing",
        "sync-walmart",
    }
    names = {q.name for q in celery_app.conf.task_queues}
    if not dedicated <= names:
        raise SystemExit("split mode required")
    queues = {
        "celery-worker": names - dedicated,
        "integration-sync-control": {"integration-control"},
        "integration-sync": {"integration-sync"},
        "sync-lingxing": {"sync-lingxing"},
        "sync-walmart": {"sync-walmart"},
    }
    with Celery("drain", broker=os.environ["CELERY_BROKER_URL"]) as client:
        run(
            client.control,
            sys.argv[1],
            sys.argv[2:],
            queues,
            480 if sys.argv[1] == "drain" else 30,
        )
    print("OK")
