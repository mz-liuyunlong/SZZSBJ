"""Plan and publish a reviewed store policy on an independent owner host.

No Walmart request, SCF deployment, environment change or automatic approval.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

from app.integrations.walmart.cloud_safety import CloudSafetyGate
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.owner_approval import (
    _directory,
    build_policy_manifest,
    publish_reviewed_policy,
    read_private_json,
)
from app.integrations.walmart.unified_api import reviewed_registry


def _release() -> str:
    root = Path(__file__).resolve().parents[2]
    if subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all"], cwd=root, text=True
    ).strip():
        raise ValueError
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--store", required=True)
    plan.add_argument("--revision", type=int, required=True)
    plan.add_argument("--previous-sha256", default="")
    selection = plan.add_mutually_exclusive_group(required=True)
    selection.add_argument("--operation", action="append")
    selection.add_argument("--empty", action="store_true")
    apply = commands.add_parser("apply")
    apply.add_argument("--manifest", type=Path, required=True)
    apply.add_argument("--reviewed-digest", required=True)
    args = parser.parse_args()
    try:
        release = _release()
        registry = reviewed_registry()
        if args.command == "plan":
            manifest = build_policy_manifest(
                registry,
                store=args.store,
                release=release,
                revision=args.revision,
                previous_sha256=args.previous_sha256,
                operation_keys=args.operation or [],
            )
            print(
                json.dumps({"manifest": manifest, "sha256": sha256_hex(manifest)}, sort_keys=True)
            )
            return 0
        directory = _directory(args.manifest.parent)
        try:
            artifact = read_private_json(directory, args.manifest.name, limit=4 * 1024 * 1024)
        finally:
            os.close(directory)
        if (
            not isinstance(artifact, dict)
            or set(artifact) != {"manifest", "sha256"}
            or artifact["sha256"] != args.reviewed_digest
        ):
            raise ValueError
        # Only the independent owner identity may publish to the control hash.
        # The executor and main-host identities must not have this permission.
        client = CloudSafetyGate.from_env(os.environ)._redis
        try:
            receipt = publish_reviewed_policy(
                client,
                registry,
                artifact["manifest"],
                reviewed_digest=args.reviewed_digest,
                expected_release=release,
            )
        finally:
            client.close()
        print(json.dumps(receipt, sort_keys=True))
        return 0
    except Exception:
        print("WALMART_POLICY_PUBLICATION_DENIED")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
