"""Run inside the deployed API container before resuming dispatch or Beat."""

from __future__ import annotations


def missing_queues(required, replies):
    consumed = {queue["name"] for queues in replies.values() for queue in queues}
    return sorted(set(required) - consumed)


def verify_production(nodes, required, replies, stats):
    required = set(required)
    split = bool(required & {"sync-lingxing", "sync-walmart"})
    dedicated = ["integration-sync", "integration-control"]
    if split:
        dedicated += ["sync-lingxing", "sync-walmart"]
    expected = [(required - set(dedicated), 1)]
    expected.extend(
        ({q}, 3 if q == "integration-sync" and not split else 1) for q in dedicated
    )
    if (
        not required.issuperset(dedicated)
        or len(nodes) != len(expected)
        or len(set(nodes)) != len(expected)
        or set(nodes) != set(replies)
        or set(nodes) != set(stats)
    ):
        raise SystemExit("Missing, duplicate or unexpected Compose worker")
    for node, (queues, concurrency) in zip(nodes, expected, strict=True):
        actual = {q["name"] for q in replies[node]}
        pool = stats[node].get("pool", {})
        if (
            actual != queues
            or pool.get("max-concurrency") != concurrency
            or len(pool.get("processes", [])) != concurrency
        ):
            raise SystemExit(f"Wrong queues or pool size: {node}")


if __name__ == "__main__":
    import os
    import sys

    from app.celery_app import celery_app

    inspector = celery_app.control.inspect(timeout=5)
    replies = inspector.active_queues() or {}
    missing = missing_queues((q.name for q in celery_app.conf.task_queues), replies)
    for node, queues in sorted(replies.items()):
        print(node, " ".join(sorted(q["name"] for q in queues)))
    if not replies or missing:
        raise SystemExit("Missing queue consumers: " + ", ".join(missing))
    if sys.argv[1:] or os.getenv("APP_ENV") == "production":
        verify_production(
            sys.argv[1:],
            (q.name for q in celery_app.conf.task_queues),
            replies,
            inspector.stats() or {},
        )
