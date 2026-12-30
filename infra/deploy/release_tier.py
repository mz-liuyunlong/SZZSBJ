"""Classify the deployed backend and frontend independently. No network or writes."""

import argparse
import json
import re
import subprocess

from backup_scope import backup_scope


def git(*args):
    return subprocess.check_output(["git", *args]).decode().strip()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def changes(base, target):
    for sha in (base, target):
        require(re.fullmatch("[0-9a-f]{40}", sha), "full commit SHA required")
        require(
            git("rev-parse", "--verify", sha + "^{commit}") == sha, "invalid commit"
        )
    git("merge-base", "--is-ancestor", base, target)
    raw = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", base, target, "--"]
    )
    return {path.decode() for path in raw.split(b"\0") if path}


# Non-runtime files only. Unknown paths never qualify for a static deployment.
TOOLS = {
    "Makefile",
    ".github/workflows/ci.yml",
    ".github/workflows/preflight.yml",
    "scripts/check-shards.py",
    "scripts/shard-report.cjs",
    "infra/deploy/release_ci.py",
    "infra/deploy/scoped_release.py",
    "infra/deploy/worker_drain.py",
    "infra/deploy/service_probe.py",
    "infra/deploy/SPLIT.md",
    "infra/deploy/rehearsal/preflight.py",
    "infra/deploy/rehearsal/independent.py",
    "infra/deploy/rehearsal/model.py",
    "infra/deploy/rehearsal/run.sh",
    "infra/deploy/test_scoped_release.py",
    "infra/deploy/release_host.py",
    "infra/deploy/release.py",
    "infra/deploy/test_release.py",
    "infra/deploy/release_switch.py",
    "infra/deploy/test_release_switch.py",
    "infra/deploy/release-control",
    "infra/deploy/RELEASE.md",
    "AGENTS.md",
    "scripts/ci-preflight.sh",
    "frontend/build.sh",
    "frontend/README.md",
    "frontend/AGENTS.md",
    "infra/deploy/README.md",
    "infra/deploy/release_tier.py",
    "infra/deploy/backup_scope.py",
    "infra/deploy/backup-if-needed.sh",
    "infra/deploy/test_backup_scope.py",
    "infra/deploy/frontend_release.py",
    "infra/deploy/test_frontend_release.py",
}


def kind(path):
    if path.startswith("old-system/"):
        return "blocked"
    if path in TOOLS or path.startswith(
        ("docs/", "PRPs/", ".planning/", "frontend/e2e/", "backend/tests/")
    ):
        return "metadata"
    if (
        path.startswith(("frontend/src/", "frontend/public/"))
        or path == "frontend/index.html"
    ):
        return "frontend"
    if path.startswith("backend/alembic/") or path == "backend/alembic.ini":
        return "database"
    if path.startswith(
        ("backend/app/integrations/walmart/", "backend/app/modules/walmart_scf/")
    ) or any(
        key in path.lower()
        for key in (
            "gateway",
            "walmart_policy",
            "walmart_auto_approval",
            "production-policy",
        )
    ):
        return "gateway"
    if path.startswith("backend/app/modules/"):
        return "backend"
    return "review"


def plan(backend, frontend, target, data_change="none"):
    # A newer frontend must never hide a pending migration or a gateway change.
    server = changes(backend, target)
    ui = changes(frontend, target)
    paths = {p for p in server if not p.startswith("frontend/")}
    paths.update(p for p in ui if p.startswith("frontend/"))
    groups = {}
    for path in sorted(paths):
        groups.setdefault(kind(path), []).append(path)
    tier = next(
        (
            k
            for k in ("blocked", "review", "gateway", "database", "backend", "frontend")
            if k in groups
        ),
        "none",
    )
    scope = backup_scope(backend, target, groups.get("database", []), data_change)
    if data_change != "none" and tier in ("none", "frontend", "backend"):
        tier = "database"
    return {
        **scope,
        "data_change": data_change,
        "backend": backend,
        "frontend": frontend,
        "target": target,
        "tier": tier,
        "migration_review": "database" in groups,
        "gateway_review": "gateway" in groups,
        "changes": groups,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("backend", "frontend", "target"):
        parser.add_argument(field)
    parser.add_argument(
        "--data-change",
        choices=("none", "additive", "destructive", "review"),
        default="none",
    )
    parser.add_argument(
        "--backup-gate",
        action="store_true",
        help="exit 3 if a scoped backup is required",
    )
    args = parser.parse_args()
    result = plan(args.backend, args.frontend, args.target, args.data_change)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if result["tier"] in ("blocked", "review") or result["backup_review"]:
        raise SystemExit(2)
    if args.backup_gate and result["extra_db_backup"] == "required":
        raise SystemExit(3)
