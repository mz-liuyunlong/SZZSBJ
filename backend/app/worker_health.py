"""Run by file path so probes never bootstrap the business application."""

import os
import socket
import sys

from celery import Celery


def main(prefix: str) -> int:
    broker = os.getenv("CELERY_BROKER_URL", "").strip()
    if not broker:
        sys.exit("CELERY_BROKER_URL missing")
    node = f"{prefix}@{socket.gethostname()}"
    try:
        with Celery("worker_health", broker=broker) as client:
            replies = client.control.ping(destination=[node], timeout=5)
    except Exception as exc:
        # Docker health history must never contain connection details.
        sys.exit(f"Worker ping failed ({type(exc).__name__})")
    if replies != [{node: {"ok": "pong"}}]:
        sys.exit(f"No unique pong from {node}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
