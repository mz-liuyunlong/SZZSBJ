"""Run inside the deployed API container before resuming dispatch or Beat."""

from __future__ import annotations


def missing_queues(required, replies):
    consumed = {queue["name"] for queues in replies.values() for queue in queues}
    return sorted(set(required) - consumed)


if __name__ == "__main__":
    from app.celery_app import celery_app

    inspector = celery_app.control.inspect(timeout=5)
    replies = inspector.active_queues() or {}
    missing = missing_queues((q.name for q in celery_app.conf.task_queues), replies)
    for node, queues in sorted(replies.items()):
        print(node, " ".join(sorted(q["name"] for q in queues)))
    if not replies or missing:
        raise SystemExit("Missing queue consumers: " + ", ".join(missing))
