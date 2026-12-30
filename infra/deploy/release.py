"""Release CLI for a trusted checkout. No live switch without a matching approval."""

import argparse
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import release_ci as ci
from release_host import HERE, SERVICES, Host, checksum, command, trusted
from release_tier import git, plan, require

STATE_ROOT = Path("/var/lib/release-control")


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def save(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(encoded(value))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def exclusive(path):
    import fcntl

    with path.open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def current(target):
    require(
        git("ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0]
        == target,
        "main advanced",
    )
    require(
        git("rev-parse", "HEAD") == target and not git("status", "--porcelain"),
        "use a clean checkout of the target",
    )


def inspect_plan(target):
    current(target)
    live = json.loads(
        command(sys.executable, "-B", HERE / "frontend_release.py", "status")
    )
    scope = plan(live["backend"], live["frontend"], target)
    from scoped_release import add_scope

    add_scope(scope)
    scope["live_digest"] = live["digest"]
    scope["tree"] = git("rev-parse", target + "^{tree}")
    scope["rollback"] = (
        "static history"
        if scope["tier"] == "frontend"
        else "previous image before policy; forward recovery after policy"
    )
    return scope


def supported(scope):
    require(
        scope["tier"] not in ("review", "blocked") and not scope["backup_review"],
        "review required: use the reviewed manual procedure for unknown or dynamic changes",
    )


def prepare(host, scope):
    from frontend_release import digest, retain_assets

    supported(scope)
    started = time.monotonic()
    path = host.folder / "manifest.json"
    t = host.target
    if path.exists():
        manifest = json.loads(path.read_bytes())
        require(manifest["scope"] == scope, "stale manifest")
        validate(host, manifest)
        return manifest
    progress = host.folder / "preparation.json"
    number = ci.run_id(t)
    save(progress, {"phase": "building", "run": number})
    result = {"scope": scope, "started": time.time(), "site": host.site_id()}
    if scope["tier"] != "frontend":
        result["baseline"] = host.baseline(scope)
        result["image"] = host.build(scope)
        heads = command(
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--pull",
            "never",
            result["image"],
            "alembic",
            "heads",
        )
        match = re.fullmatch(r"([A-Za-z0-9_]+) \(head\)", heads)
        require(match, "expected a single migration head")
        result["head"] = match[1]
        require(
            (result["head"] != result["baseline"]["schema"])
            == scope["migration_review"],
            "migration scope mismatch",
        )
        for svc in scope.get("affected", SERVICES):
            require(
                host.flags(svc, True, split="affected" in scope)
                == result["baseline"]["flags"][svc],
                "candidate switches differ: " + svc,
            )
        if "affected" not in scope:
            result["preview"] = host.policy("preview", scope["backend"])
        result["backup"] = scope["extra_db_backup"]
    result["build_seconds"] = round(time.monotonic() - started, 2)
    save(
        progress, {"phase": "checking-ci", "run": number, "image": result.get("image")}
    )
    result["ci"] = ci.evidence(number, t, wait=True)
    save(progress, {"phase": "staging-static", "run": number})
    result["static"] = ci.artifact(number, t, host.dist)
    if scope["tier"] != "frontend":
        # Preserve immutable URLs from open tabs in the new site, never in the original CI package.
        import shutil

        dest = host.release / "source/frontend/dist"
        import tempfile

        with tempfile.TemporaryDirectory(dir=host.folder) as temp:
            staged = Path(temp) / "site"
            shutil.copytree(host.dist, staged)
            retain_assets(
                host.root
                / scope.get("service_state", {}).get("x-static", scope["backend"])
                / "source/frontend/dist",
                staged,
            )
            result["site_digest"] = digest(staged)
            if not dest.exists():
                shutil.copytree(staged, dest)
        for folder in (host.release, host.release / "source", dest.parent):
            folder.chmod(0o711)
    require(inspect_plan(t) == scope, "baseline changed during prepare")
    result["prepare_seconds"] = round(time.monotonic() - started, 2)
    validate(host, result)
    result["prepared_at"] = time.time()
    save(path, result)
    return result


def validate(host, manifest):
    from frontend_release import digest

    t = host.target
    scope = manifest["scope"]
    supported(scope)
    require(host.site_id() == manifest["site"], "site command or configuration drift")
    require(
        scope["target"] == t
        and ci.evidence(manifest["ci"]["run"], t) == manifest["ci"],
        "CI evidence changed",
    )
    require(digest(host.dist) == manifest["static"]["digest"], "artifact drift")
    if scope["tier"] == "frontend":
        return
    require(host.baseline(scope) == manifest["baseline"], "service or patch drift")
    require(
        command("docker", "image", "inspect", "-f", "{{.Id}}", "szzsbj-backend:" + t)
        == manifest["image"],
        "image drift",
    )
    require(
        digest(host.release / "source/frontend/dist") == manifest["site_digest"],
        "site drift",
    )
    if "affected" in scope:
        # A prepared image or its runtime files may have changed since prepare.
        for name in scope["affected"]:
            require(
                host.flags(name, True, split=True)
                == manifest["baseline"]["flags"][name],
                "candidate switches differ: " + name,
            )
        return
    require(
        host.policy("preview", scope["backend"]) == manifest["preview"],
        "preview changed",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("plan", "prepare", "status", "deploy", "resume", "verify")
    )
    parser.add_argument("--target", default=os.getenv("TARGET"))
    args = parser.parse_args()
    t = args.target or git("rev-parse", "HEAD")
    require(re.fullmatch("[0-9a-f]{40}", t), "full target SHA required")
    if sys.platform != "linux":
        # Only the action enum and validated SHA cross the SSH boundary.
        alias = os.environ["RELEASE_HOST"]
        require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", alias), "SSH alias required")
        import subprocess

        raise SystemExit(
            subprocess.call(
                [
                    "ssh",
                    "-oBatchMode=yes",
                    "-oStrictHostKeyChecking=yes",
                    alias,
                    "/usr/local/sbin/release-control",
                    args.action,
                    t,
                ]
            )
        )
    os.umask(0o077)
    os.chdir(HERE.parents[1])
    require(
        not os.getenv("GH_REPO")
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT"),
        "use default local project and daemon",
    )
    if args.action in ("deploy", "prepare", "resume") and not os.environ.get(
        "INVOCATION_ID"
    ):
        import subprocess

        print(
            "Follow journalctl -u release-" + t + " or make release-status", flush=True
        )
        subprocess.run(
            [
                "systemd-run",
                *([] if args.action == "prepare" else ["--wait"]),
                "--collect",
                "--unit=release-" + t,
                "--working-directory=" + os.getcwd(),
                "--property=Type=exec",
                sys.executable,
                "-B",
                HERE / "release.py",
                args.action,
                "--target",
                t,
            ],
            check=True,
        )
        return
    folder = STATE_ROOT / t
    if args.action == "status":
        print(
            json.dumps(
                {
                    name: json.loads((folder / name).read_bytes())
                    for name in (
                        "preparation.json",
                        "manifest.json",
                        "state.json",
                        "report.json",
                        "failure.json",
                    )
                    if (folder / name).exists()
                },
                indent=2,
            )
        )
        return
    if args.action == "deploy":
        require(
            (folder / "manifest.json").is_file(), "not prepared; check release-status"
        )
    if args.action in ("plan", "prepare", "deploy"):
        scope = inspect_plan(t)
        print(json.dumps(scope, indent=2), flush=True)
        if scope["tier"] == "none":
            return
        if args.action != "plan":
            supported(scope)
        if args.action == "plan" and scope["tier"] in ("frontend", "blocked"):
            return
    config = json.loads(trusted("/etc/release-control/site.json").read_bytes())
    host = Host(config, t, folder)
    if args.action == "plan":
        print(json.dumps(host.baseline(scope), indent=2))
        return
    if args.action in ("verify", "resume"):
        require((folder / "manifest.json").is_file(), "no release record")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive(folder / "operation.lock"):
        if args.action == "prepare":
            progress = folder / "preparation.json"
            try:
                save(progress, {"phase": "starting"})
                m = prepare(host, scope)
            except Exception as exc:
                save(progress, {"phase": "failed", "type": type(exc).__name__})
                raise
            sha = checksum(encoded(m))
            save(progress, {"phase": "ready", "manifest_sha256": sha})
            print("Manifest SHA256", sha, flush=True)
            return
        m = json.loads((folder / "manifest.json").read_bytes())
        if args.action == "deploy":
            progress = json.loads((folder / "preparation.json").read_bytes())
            require(
                progress["phase"] == "ready"
                and progress["manifest_sha256"] == checksum(encoded(m)),
                "preparation incomplete or changed",
            )
            require(m["scope"] == scope, "stale manifest")
            if not (Path("/etc/release-control/approvals") / (t + ".json")).is_file():
                print(
                    "Prepared only. Missing owner approval bound to manifest"
                    + (
                        " and migration " + m["head"]
                        if scope["migration_review"]
                        else ""
                    )
                )
                raise SystemExit(2)
        from release_switch import operate

        try:
            operate(host, m, args.action)
        except Exception as exc:
            save(
                folder / "failure.json",
                {"at": time.time(), "action": args.action, "type": type(exc).__name__},
            )
            raise


if __name__ == "__main__":
    main()
