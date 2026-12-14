"""Offline comparison of a redacted invoker policy against the reviewed snapshot.

This is not a CAM policy simulator and never establishes effective permissions.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

MAX_BYTES = 65536


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def audit_snapshot(raw: bytes) -> str:
    """Recognize only the narrow documented static policy shape."""
    if not raw or len(raw) > MAX_BYTES:
        return "INVALID_SNAPSHOT"
    try:
        policy = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return "INVALID_SNAPSHOT"
    expected = {
        "version": "2.0",
        "statement": [
            {"effect": "allow", "action": ["scf:Invoke"], "resource": ["*"]}
        ],
    }
    if policy != expected:
        return "STATIC_POLICY_REVIEW_REQUIRED"
    return "STATIC_MATCH_BROAD_INVOKE_REVIEW_REQUIRED"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    try:
        with args.snapshot.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError:
        raw = b""
    print("INVOKER_POLICY=" + audit_snapshot(raw))
    print("EFFECTIVE_PERMISSIONS_VERIFIED=NO")
    print("BROKER_ACCESS_VERIFIED=NO")
    print("ACTIVATION_APPROVED=NO")
    # No static snapshot may authorize activation.
    raise SystemExit(1)


if __name__ == "__main__":
    main()
