"""Run only on the independent approval host. Never signs or invokes SCF."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from app.integrations.walmart.auto_approval import (
    RELAY_ENV,
    OwnerWorker,
    load_rules,
    mailbox_client,
)
from app.integrations.walmart.contract_signing import ContractVerifier
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.file_stage import APPROVED_ENV, REDIS_ENV
from app.integrations.walmart.owner_approval import (
    MAX_POLICY_RELEASE_BYTES,
    _directory,
    read_private_json,
)
from app.integrations.walmart.policy_sync import (
    PolicyMismatch,
    deployed_rules,
    sync_deployment,
    verify_rate_rollout,
)
from app.integrations.walmart.unified_api import reviewed_registry

_PUBLISHER = "SZZSBJ_WALMART_POLICY_PUBLISHER_REDIS_URL"
_OWNER = "SZZSBJ_WALMART_AUTO_OWNER_REDIS_URL"
_ROOT = Path(__file__).resolve().parents[2]


def _git(*arguments: str) -> str:
    return subprocess.check_output(
        ["git", *arguments], cwd=_ROOT, stderr=subprocess.DEVNULL, text=True, timeout=30
    ).strip()


def _verify_release(expected: str) -> None:
    if (
        not expected
        or _git("rev-parse", "HEAD") != expected
        or _git("status", "--porcelain", "--untracked-files=all")
    ):
        raise ValueError


def _check_ancestry(previous: str, release: str) -> None:
    # A late job may still have a clean old checkout. Never roll the policy back.
    _git("merge-base", "--is-ancestor", previous, release)


def _check_publisher_stage(store_count: int) -> None:
    # The publisher builds contracts without any data-plane connection.
    stage = os.environ.get(APPROVED_ENV)
    if REDIS_ENV in os.environ or stage not in {"0", "1"}:
        raise PolicyMismatch("INVALID_PUBLISHER_FILE_STAGE")
    if not 1 <= store_count <= 200 or stage != "1":
        raise PolicyMismatch("FILE_STAGE_REQUIRED")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--reviewed-digest")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preview-deployment", action="store_true")
    action.add_argument("--sync-deployment", action="store_true")
    action.add_argument("--follow-deployment", action="store_true")
    action.add_argument(
        "--verify-rate-rollout",
        type=int,
        metavar="SINCE_MS",
        help="Verify fresh approved read admissions after deployment",
    )
    parser.add_argument("--release", help="Expected deployed Git commit for preview/sync")
    parser.add_argument(
        "--bootstrap-manifests", type=Path, help="Private archive of reviewed pre-sync manifests"
    )
    args = parser.parse_args()
    try:
        verifying = args.verify_rate_rollout is not None
        publishing = args.preview_deployment or args.sync_deployment or verifying
        if (
            (args.check and (publishing or args.follow_deployment))
            or (args.bootstrap_manifests and (not publishing or verifying))
            or publishing != (args.release is not None)
            or (_PUBLISHER in os.environ and not publishing)
            or (publishing and _OWNER in os.environ)
        ):
            raise ValueError
        # Refuse accidental deployment inside the main server or SCF environment.
        if any(
            k in os.environ
            for k in (
                RELAY_ENV,
                "SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_FILE",
                "SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_ID",
                "SZZSBJ_WALMART_BOUND_STORE",
                "SZZSBJ_WALMART_OWNER_APPROVAL_DIR",
            )
        ):
            raise ValueError
        directory = _directory(args.rules.parent)
        try:
            raw = read_private_json(directory, args.rules.name, limit=262144)
        finally:
            os.close(directory)
        digest = sha256_hex(raw)
        rules = load_rules(raw, reviewed_digest=digest if args.check else args.reviewed_digest)
        if args.check:
            print("RULES_SHA256=" + digest)
            return 0
        from app.integrations.walmart.cohort import SNAPSHOT, owner_scope

        path = os.environ.get(SNAPSHOT)
        baseline = rules
        rules = owner_scope(baseline, path)
        public = os.environ["SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS"]
        for store, rule in rules.items():
            verifier = ContractVerifier.from_env_json(
                public, bound_store=store, bound_function=f"szzsbj-walmart-{store.lower()}-executor"
            )
            if rule.kid not in verifier._keys:
                raise ValueError
        if publishing:
            _check_publisher_stage(len(rules))
        registry = reviewed_registry()
        if publishing:
            _verify_release(args.release)
            archive = None
            if args.bootstrap_manifests:
                try:
                    directory = _directory(args.bootstrap_manifests.parent)
                    try:
                        archive = read_private_json(
                            directory, args.bootstrap_manifests.name, limit=MAX_POLICY_RELEASE_BYTES
                        )
                    finally:
                        os.close(directory)
                except Exception:
                    raise PolicyMismatch("BOOTSTRAP_FILE_INVALID") from None
            with mailbox_client(os.environ[_PUBLISHER]) as publisher:
                if verifying:
                    receipt = verify_rate_rollout(
                        publisher,
                        registry,
                        rules,
                        release=args.release,
                        since_ms=args.verify_rate_rollout,
                    )
                    print(json.dumps(receipt, sort_keys=True))
                    return 0
                receipt = sync_deployment(
                    publisher,
                    registry,
                    rules,
                    release=args.release,
                    check_ancestry=_check_ancestry,
                    preview=args.preview_deployment,
                    bootstrap=archive,
                )
            print(json.dumps(receipt, sort_keys=True))
            return 0
        # Separate ACL identity with access to the mailbox and owner-only grant script.
        with mailbox_client(os.environ[_OWNER]) as client:
            if args.follow_deployment:
                rules = deployed_rules(client, registry, rules)
            worker = OwnerWorker(
                rules, registry, public, allow_enrollment=bool(path and args.follow_deployment)
            )
            refresh = 0.0
            loaded = None
            while True:
                if path and args.follow_deployment and time.monotonic() >= refresh:
                    refresh = time.monotonic() + 3
                    try:
                        info = os.stat(path)
                        stamp = (info.st_ino, info.st_ctime_ns, info.st_size)
                        if stamp != loaded:
                            updated = owner_scope(baseline, path)
                            worker = OwnerWorker(
                                deployed_rules(client, registry, updated),
                                registry,
                                public,
                                allow_enrollment=True,
                            )
                            loaded = stamp
                    except Exception:
                        # A rejected snapshot must not keep authorizing removed stores.
                        raise ValueError("WALMART_COHORT_INVALID") from None
                state = worker.step(client)
                if state == "idle":
                    time.sleep(0.1)
                else:
                    print("WALMART_AUTO_READ=" + state, flush=True)
    except PolicyMismatch as error:
        print(str(error), flush=True)
        return 2
    except Exception:
        print("WALMART_AUTO_APPROVAL_STOPPED", flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
