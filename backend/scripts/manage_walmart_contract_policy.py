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
    MAX_POLICY_RELEASE_BYTES,
    _directory,
    apply_next_policy_release,
    build_next_policy_release,
    build_policy_manifest,
    build_policy_release,
    publish_reviewed_policy,
    publish_reviewed_release,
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


def _read_artifact(path: Path, *, limit: int):
    directory = _directory(path.parent)
    try:
        return read_private_json(directory, path.name, limit=limit)
    finally:
        os.close(directory)


def _verified_artifact(path: Path, *, limit: int) -> dict:
    artifact = _read_artifact(path, limit=limit)
    if (
        not isinstance(artifact, dict)
        or set(artifact) != {"manifest", "sha256"}
        or artifact["sha256"] != sha256_hex(artifact["manifest"])
    ):
        raise ValueError
    return artifact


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
    batch = commands.add_parser("plan-batch")
    batch.add_argument("--selection", type=Path, required=True)
    next_plan = commands.add_parser("plan-next")
    next_plan.add_argument("--baseline", type=Path, required=True)
    next_plan.add_argument("--selection", type=Path)
    for command in ("apply", "apply-batch", "apply-next"):
        apply = commands.add_parser(command)
        apply.add_argument("--manifest", type=Path, required=True)
        apply.add_argument("--reviewed-digest", required=True)
        if command == "apply-next":
            apply.add_argument("--baseline", type=Path, required=True)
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
        if args.command == "plan-batch":
            manifest = build_policy_release(
                registry,
                release=release,
                selections=_read_artifact(args.selection, limit=1024 * 1024),
            )
            print(
                json.dumps({"manifest": manifest, "sha256": sha256_hex(manifest)}, sort_keys=True)
            )
            return 0
        if args.command in ("plan-next", "apply-next"):
            baseline = _verified_artifact(args.baseline, limit=MAX_POLICY_RELEASE_BYTES + 1024)
        if args.command == "plan-next":
            selections = (
                _read_artifact(args.selection, limit=1024 * 1024) if args.selection else []
            )
            manifest, _ = build_next_policy_release(
                registry,
                release=release,
                baseline=baseline["manifest"],
                baseline_digest=baseline["sha256"],
                selections=selections,
            )
            print(
                json.dumps({"manifest": manifest, "sha256": sha256_hex(manifest)}, sort_keys=True)
            )
            return 0
        limit = 4 * 1024**2 if args.command == "apply" else MAX_POLICY_RELEASE_BYTES + 1024
        artifact = _verified_artifact(args.manifest, limit=limit)
        if artifact["sha256"] != args.reviewed_digest:
            raise ValueError
        if args.command == "apply-next":
            plan = artifact["manifest"]
            # The no-change path is revalidated but does not open a Redis connection.
            client = None
            if plan["publication"]["manifests"]:
                client = CloudSafetyGate.from_env(os.environ)._redis
            try:
                receipt = apply_next_policy_release(
                    client,
                    registry,
                    plan,
                    baseline=baseline["manifest"],
                    baseline_digest=baseline["sha256"],
                    reviewed_digest=args.reviewed_digest,
                    expected_release=release,
                )
            finally:
                if client is not None:
                    client.close()
            print(json.dumps(receipt, sort_keys=True))
            return 0
        # Only the independent owner identity may publish to the control hash.
        # The executor and main-host identities must not have this permission.
        client = CloudSafetyGate.from_env(os.environ)._redis
        try:
            publish = (
                publish_reviewed_release
                if args.command == "apply-batch"
                else publish_reviewed_policy
            )
            receipt = publish(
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
