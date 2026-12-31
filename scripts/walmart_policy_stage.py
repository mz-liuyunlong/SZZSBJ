#!/usr/bin/python3 -I
"""Independent publisher for an already registered reviewed deployment.

Existing host entries (do not overwrite or run alongside this replacement):
  /usr/local/sbin/szzsbj-release-policy-stage preview|apply SHA
  /usr/local/sbin/szzsbj-walmart-policy preview

Install separately from the target checkout. Never start/stop units, bootstrap
rules or import application code in the supervisor. The existing release CLI
owns credential checks, Git ancestry, audit, compare-and-set and persistence.
"""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

UNITS = (
    "szzsbj-backend",
    "szzsbj-celery-worker",
    "szzsbj-celery-beat",
    "szzsbj-integration-sync",
    "integration-sync-control",
    "wmt-owner-459-cn2601",
)
PUBLISHER = "SZZSBJ_WALMART_POLICY_PUBLISHER_REDIS_URL"
PUBLIC_KEYS = "SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS"
FILE_STAGE = "SZZSBJ_WALMART_FILE_STAGE_APPROVED"
CLI = Path("scripts/run_walmart_auto_approval.py")
MODULE = Path("app/integrations/walmart")
TOOLS = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}


class Stop(Exception):
    """Only fixed codes and known unit names may be printed."""


def require(condition, reason):
    if not condition:
        raise Stop(reason)


def output(args, *, cwd=None, env=TOOLS, timeout=30):
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        timeout=timeout,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def check_stopped():
    expected = {
        "LoadState": "loaded",
        "ActiveState": "inactive",
        "SubState": "dead",
        "MainPID": "0",
        "ControlPID": "0",
    }
    for unit in UNITS:
        lines = output(
            ["systemctl", "show", unit + ".service", "-p", ",".join(expected)]
        )
        state = dict(line.split("=", 1) for line in lines.splitlines())
        require(state == expected, "STOP_REQUIRED " + unit)


def check_code(backend, owner, target):
    def git(*args):
        return output(["git", *args], cwd=backend.parent)

    require(git("rev-parse", "HEAD") == target, "TARGET_MISMATCH")
    require(not git("status", "--porcelain", "--untracked-files=all"), "DIRTY_RELEASE")
    require(not backend.samefile(owner), "OWNER_NOT_INDEPENDENT")
    files = {CLI, MODULE / "auto_approval.py", MODULE / "policy_sync.py"}
    for root in (backend, owner):
        files.update(path.relative_to(root) for path in (root / MODULE).rglob("*.py"))
    differences = sum(
        not (backend / name).is_file()
        or not (owner / name).is_file()
        or (backend / name).read_bytes() != (owner / name).read_bytes()
        for name in files
    )
    print(f"OWNER_DIFFERENCES={differences}")
    require(not differences, "OWNER_UPDATE_REQUIRED")


def run_stage(action, target):
    require(action in {"preview", "apply", "verify"}, "INVALID_ACTION")
    require(re.fullmatch("[0-9a-f]{40}", target), "INVALID_TARGET")
    backend = Path(os.environ["RELEASE_ROOT"]) / target / "source/backend"
    owner = Path(os.environ["OWNER_BACKEND"])
    rules = Path(os.environ["OWNER_RULES"])
    digest = os.environ["PINNED_DIGEST"]
    require(
        all(p.is_absolute() for p in (backend, owner, rules)), "ABSOLUTE_PATH_REQUIRED"
    )
    require(re.fullmatch("[0-9a-f]{64}", digest), "INVALID_PIN")
    require(not os.environ.get("CI"), "NO_CI_PUBLISHER")
    require(
        not any(
            k.startswith("SZZSBJ_WALMART_")
            and k not in (PUBLISHER, PUBLIC_KEYS, "SZZSBJ_WALMART_ACTIVE_SNAPSHOT")
            for k in os.environ
        ),
        "PUBLISHER_ENV_NOT_ISOLATED",
    )
    print(f"TARGET={target}")
    check_code(backend, owner, target)
    # Compute the expected registry offline, without publisher or data-plane secrets.
    expected = output(
        [
            backend / ".venv/bin/python",
            "-EBs",
            "-c",
            "from app.integrations.walmart.unified_api import reviewed_registry; "
            "print(reviewed_registry().version())",
        ],
        cwd=backend,
        env={**TOOLS, FILE_STAGE: "1"},
    )
    require(re.fullmatch("[0-9a-f]{16}", expected), "INVALID_RUNTIME_REGISTRY")
    print(f"FILE_STAGE=1 EXPECTED_REGISTRY={expected}")
    # No bootstrap option. The CLI verifies ownership, modes and the pinned
    # digest on every call. Serialize releases sharing this private rules copy.
    with rules.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = json.load(handle)
        stores = plan["stores"]
        require(
            plan["schema"] == 2
            and isinstance(stores, dict)
            and 1 <= len(stores) <= 200
            and all(re.fullmatch(r"(?:CN|HK)[0-9]{4}", s) for s in stores),
            "INVALID_REVIEWED_STORES",
        )
        env = {
            **TOOLS,
            FILE_STAGE: "1",
            PUBLISHER: os.environ[PUBLISHER],
            PUBLIC_KEYS: os.environ[PUBLIC_KEYS],
        }

        snapshot = "SZZSBJ_WALMART_ACTIVE_SNAPSHOT"
        if path := os.getenv(snapshot):
            require(
                not Path(path).with_suffix(".pending").exists(), "ENROLLMENT_PENDING"
            )
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
                info = os.fstat(source.fileno())
                require(
                    info.st_uid == 0
                    and not info.st_mode & 0o022
                    and info.st_size <= 131072,
                    "INVALID_SNAPSHOT",
                )
                scope = json.load(source)
            require(stores.items() <= scope["rules"]["stores"].items(), "STORE_REMOVED")
            stores = scope["rules"]["stores"]
            require(
                len(scope["active"]) == len(stores)
                and set(scope["active"]) == set(stores),
                "INVALID_ACTIVE_SCOPE",
            )
            env[snapshot] = path

        def invoke(write=False):
            flag = "--sync-deployment" if write else "--preview-deployment"
            args = [
                backend / ".venv/bin/python",
                "-EBs",
                "-m",
                "scripts.run_walmart_auto_approval",
                "--rules",
                rules,
                "--reviewed-digest",
                digest,
                flag,
                "--release",
                target,
            ]
            raw = output(args, cwd=backend, env=env, timeout=180)
            result = json.loads(raw)
            status, changed = result["status"], result["changed"]
            count, version = result["operations"], result["registry"]
            require(version == expected, "FILE_STAGE_REGISTRY_MISMATCH")
            valid = (
                {"PUBLISHED", "CHECKPOINTED", "UNCHANGED"}
                if write
                else {"PREVIEW", "UNCHANGED"}
            )
            require(
                status in valid
                and result["release"] == target
                and result["stores"] == len(stores)
                and type(count) is int
                and 1 <= count <= 256
                and re.fullmatch("[0-9a-f]{16}", version)
                and isinstance(changed, dict)
                and changed.keys() <= stores.keys()
                and (status == "PREVIEW" or bool(changed) == (status == "PUBLISHED")),
                "INVALID_RECEIPT",
            )
            previous = result["previous_release"]
            require(
                isinstance(previous, str) and re.fullmatch("[a-f0-9]{40}", previous),
                "INVALID_PREVIOUS",
            )
            print(f"PREVIOUS={previous}")
            print(f"STATUS={status}")
            print(f"STORES={len(stores)}")
            print(f"OPERATIONS={count}")
            print(f"CHANGED_STORES={len(changed)}")
            print(f"REGISTRY={version}")
            return result

        preview = invoke()
        if action == "preview":
            print("RELEASE_POLICY_PREFLIGHT=PASS")
            return
        if action == "apply":
            check_stopped()
            print("RELEASE_POLICY_WRITE=START", flush=True)
            applied = invoke(write=True)
            require(
                all(
                    applied[key] == preview[key]
                    for key in ("registry", "operations", "changed")
                ),
                "PLAN_CHANGED_VERIFY_STATE",
            )
            preview = invoke()
            require(
                preview["registry"] == applied["registry"]
                and preview["operations"] == applied["operations"],
                "REGISTRY_CHANGED",
            )
        # UNCHANGED means the stored marker (including release) and all
        # live policy digests match the requested version, even on a retry.
        require(preview["status"] == "UNCHANGED", "VERIFY_FAILED")
        print("RELEASE_POLICY_STAGE=SUCCESS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "apply", "verify"))
    parser.add_argument("target")
    args = parser.parse_args()
    try:
        run_stage(args.action, args.target)
    except Stop as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        # Do not echo credentials, private files, argv or child process output.
        print("STAGE_FAILED_CHECK_STATE_BEFORE_RESUMING", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
