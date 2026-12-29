"""Select one main run, wait outside the maintenance window and verify its artifact."""

import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from release_tier import require


def gh(*args):
    return (
        subprocess.check_output(
            ["gh", *map(str, args)], timeout=90, stderr=subprocess.PIPE
        )
        .decode()
        .strip()
    )


def api(route):
    return json.loads(gh("api", "repos/{owner}/{repo}/actions/" + route))


def matches(run, target):
    return (
        run["head_sha"] == target
        and run["head_branch"] == "main"
        and run["event"] == "workflow_dispatch"
        and run["path"] == ".github/workflows/ci.yml"
        and run["repository"]["id"] == run["head_repository"]["id"]
    )


def run_id(target):
    route = (
        "workflows/ci.yml/runs?branch=main&event=workflow_dispatch&head_sha=" + target
    )
    candidates = [r for r in api(route)["workflow_runs"] if matches(r, target)]
    if candidates and candidates[0]["conclusion"] in (None, "success"):
        return candidates[0]["id"]
    url = gh("workflow", "run", "ci.yml", "--ref", "main")
    match = re.search(r"/actions/runs/(\d+)$", url)
    require(match, "dispatch receipt unavailable; recheck run list")
    return int(match[1])


def evidence(number, target, wait=False):
    deadline = time.monotonic() + 3600
    while True:
        run = api(f"runs/{number}")
        require(matches(run, target), "wrong CI source")
        if run["status"] == "completed":
            break
        require(wait and time.monotonic() < deadline, "CI pending")
        time.sleep(20)
    require(run["conclusion"] == "success", "CI failed")
    result = api(f"runs/{number}/jobs?per_page=100")
    jobs = result["jobs"]
    names = {job["name"] for job in jobs}
    required = {
        "rule-pack-check",
        "backend-if-present",
        "frontend-if-present",
        "frontend (unit)",
        "frontend (static)",
        "Domestic chain PostgreSQL (history)",
        "Domestic chain PostgreSQL (business)",
        *(f"frontend (e2e, {i})" for i in range(1, 4)),
    }
    require(
        len(jobs) == result["total_count"]
        and required <= names
        and all(j["conclusion"] == "success" for j in jobs),
        "incomplete CI",
    )
    return {
        "run": number,
        "attempt": run["run_attempt"],
        "jobs": sorted(names),
        "created": run["created_at"],
        "finished": run["updated_at"],
    }


def unpack(folder, target, dest):
    from frontend_release import digest, entries

    archive = folder / "frontend.tgz"
    require((folder / "revision").read_text().strip() == target, "artifact revision")
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    require(
        (folder / "frontend.sha256").read_text().split() == [checksum, "frontend.tgz"],
        "artifact digest",
    )
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        root = Path(temp)
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                path = Path(member.name)
                require(
                    not path.is_absolute()
                    and ".." not in path.parts
                    and (member.isdir() or member.isfile()),
                    "unsafe archive",
                )
                out = root / path
                if member.isdir():
                    out.mkdir(parents=True, exist_ok=True)
                else:
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(member) as src, out.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    out.chmod(0o644)
        for p in [root, *root.rglob("*")]:
            if p.is_dir():
                p.chmod(0o755)
        entries(root)
        value = digest(root)
        if dest.exists():
            require(digest(dest) == value, "staged assets differ")
        else:
            root.rename(dest)
    return {"archive": checksum, "digest": value}


def artifact(number, target, dest):
    with tempfile.TemporaryDirectory() as temp:
        gh("run", "download", number, "-n", "frontend-" + target, "-D", temp)
        return unpack(Path(temp), target, dest)
