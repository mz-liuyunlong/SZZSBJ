"""Trusted child process entrypoint; the caller controls stdin only, never configuration."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

from app.integrations.walmart.contract_signing import FileReplayStore
from app.integrations.walmart.contracts import ContractError
from app.integrations.walmart.store_server import store_exec
from app.integrations.walmart.store_server.v3_admission import MAX_GRANT_BYTES, ChildExecutor

CONFIG = Path("/etc/szzsbj/walmart-child-v3.json")
REPLAY = Path("/var/lib/szzsbj/walmart-child-v3/replay")
MAX_WIRE_BYTES = store_exec.MAX_INPUT + MAX_GRANT_BYTES + 4096


def _load() -> tuple[str, ChildExecutor]:
    # The release and these fixed paths must be administered independently of
    # the main-server SSH principal. Never accept a caller-provided path.
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
            or info.st_size > 4096
        ):
            raise ContractError("WALMART_CHILD_CONFIG_INVALID")
        config = json.loads(stream.read(4097))
    if not isinstance(config, dict) or set(config) != {"store_code", "grant_key"}:
        raise ContractError("WALMART_CHILD_CONFIG_INVALID")
    store = config["store_code"]
    if not isinstance(store, str) or not re.fullmatch(r"(?:HK|CN)[0-9]{4}", store):
        raise ContractError("WALMART_CHILD_CONFIG_INVALID")
    info = REPLAY.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ContractError("WALMART_CHILD_CONFIG_INVALID")
    child = ChildExecutor(
        store=store,
        cipher=Fernet(config["grant_key"].encode("ascii")),
        replay=FileReplayStore(REPLAY),
    )
    return store, child


def handle(raw: bytes) -> dict[str, Any]:
    try:
        if len(raw) > MAX_WIRE_BYTES:
            raise ContractError("WALMART_CHILD_INPUT_TOO_LARGE")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ContractError("WALMART_CHILD_EVENT_INVALID")
        store, child = _load()
        if payload == {"operation": "health", "store_code": store}:
            return {"success": True, "status": "CHILD_EXECUTOR_CONFIGURED", "store_code": store}
        return child.invoke(payload)
    except Exception:
        return {"success": False, "status": "WALMART_CHILD_UNAVAILABLE"}


def main() -> int:
    if len(sys.argv) != 1:
        result = {"success": False, "status": "WALMART_CHILD_UNAVAILABLE"}
    else:
        result = handle(sys.stdin.buffer.read(MAX_WIRE_BYTES + 1))
    sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
    return 0 if result.get("success") is True else 1


if __name__ == "__main__":
    sys.exit(main())
