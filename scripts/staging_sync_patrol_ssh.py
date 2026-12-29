"""Single-purpose SSH command, installed in a private staging release directory."""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def collect(directory: Path, uid: int, container: str, worker_digest: str) -> None:
    if os.getuid() != uid or not os.environ.get("SSH_CONNECTION"):
        raise PermissionError("SSH identity required")
    if directory.stat().st_uid != uid or directory.stat().st_mode & 0o077:
        raise PermissionError("private directory required")
    worker = (directory / "staging_sync_patrol.py").read_bytes()
    if hashlib.sha256(worker).hexdigest() != worker_digest:
        raise PermissionError("worker changed")
    approved = json.loads((directory / "approved.json").read_text())
    if not approved or not all(re.fullmatch("[a-f0-9]{64}", ref) for ref in approved):
        raise ValueError("invalid source allowlist")
    checkpoint = directory / "checkpoint.json"
    with (directory / "patrol.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
        result = subprocess.run(
            ["docker", "exec", "-i", container, "python", "-B", "-c", worker.decode()],
            input=json.dumps({"approved": approved, "last": state.get("until")}),
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        body = json.loads(result.stdout)
        seen = set(state.get("seen", []))
        keys = []
        new = []
        for item in body["items"]:
            key = hashlib.sha256(
                (item["run_id"] + "/" + item["category"]).encode()
            ).hexdigest()
            keys.append(key)
            if key not in seen:
                new.append(item)
        summary = {
            "until": body["until"],
            "sources": body["sources"],
            "checked": len(keys),
            "new": new,
        }
        print(json.dumps(summary), flush=True)
        # Keep the identifiers for the next overlapping interval, never raw error text.
        tmp = directory / "checkpoint.tmp"
        tmp.write_text(json.dumps({"until": body["until"], "seen": keys}))
        tmp.replace(checkpoint)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if len(sys.argv) != 1:
            raise ValueError("no arguments accepted")
        base = Path(__file__).resolve().parent
        policy = json.loads((base / "patrol-policy.json").read_text())
        collect(base, policy["uid"], policy["container"], policy["worker_digest"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print("PATROL_FAILED " + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
