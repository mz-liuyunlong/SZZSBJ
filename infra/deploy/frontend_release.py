"""Production static-only publisher for the existing fixed Nginx dist root (Linux)."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from release_tier import git, plan, require

LOCK_ROOT = Path("/run/lock")
RELEASE_ROOT = Path("/opt/szzsbj/releases")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(root):
    """Same sorted, NUL-terminated manifest as frontend/build.sh."""
    require(root.is_dir() and not root.is_symlink(), "invalid static directory")
    result = hashlib.sha256()
    for p in sorted(root.rglob("*"), key=lambda f: bytes(f.relative_to(root))):
        require(
            not p.is_symlink() and (p.is_dir() or p.is_file()),
            "non-regular static entry",
        )
        if p.is_file():
            result.update(
                sha(p.read_bytes()).encode()
                + b"  ./"
                + bytes(p.relative_to(root))
                + b"\0"
            )
    return result.hexdigest()


def exchange(a, b):
    # Linux RENAME_EXCHANGE has no interval where dist is missing. Never fall back to two moves.
    swap = ctypes.CDLL(None, use_errno=True).renameat2
    swap.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    if swap(-100, bytes(a), -100, bytes(b), 2):
        raise OSError(ctypes.get_errno(), "atomic directory exchange failed")


def retain_assets(source, target):
    for p in (source / "assets").rglob("*"):
        if not p.is_file():
            continue
        dest = target / p.relative_to(source)
        if dest.exists():
            require(
                dest.read_bytes() == p.read_bytes(),
                "same asset URL with different bytes",
            )
        else:
            dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            shutil.copyfile(p, dest)
            dest.chmod(0o644)


def entries(dist):
    html = (dist / "index.html").read_bytes()
    paths = re.findall(rb'(?:src|href)="(/assets/[a-zA-Z0-9_./-]+)"', html)
    require(any(p.endswith(b".js") for p in paths), "missing JS entry")
    names = [p.decode() for p in paths]
    for path in names:
        require(
            ".." not in path and (dist / path[1:]).is_file(), "invalid or missing asset"
        )
    return html, ["/", *names]


def check_http(url, dist):
    # Use the real route, with normal certificate validation. Never follow redirects.
    base = urlsplit(url)
    require(
        base.scheme == "https"
        or (base.scheme == "http" and base.hostname == "127.0.0.1"),
        "use HTTPS or the loopback listener",
    )
    require(
        base.path in ("", "/") and not (base.query or base.fragment or base.username),
        "expected site origin",
    )
    html, paths = entries(dist)
    for path in paths:
        expected = html if path == "/" else (dist / path[1:]).read_bytes()
        data = subprocess.check_output(
            [
                "curl",
                "-q",
                "-fsS",
                "--max-time",
                "12",
                "--noproxy",
                "*",
                "-w",
                "%{http_code}",
                url.rstrip("/") + path,
            ]
        )
        require(data == expected + b"200", "static verification failed: " + path)


def save(path, record):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(record, sort_keys=True) + "\n")
    os.replace(temp, path)


def activate(live, history, current, target, source, expected, verify, guard):
    """Save the old tree outside the web root. An interrupted release leaves evidence."""
    require(live.is_dir() and not live.is_symlink(), "expected fixed dist root")
    require(not history.resolve().is_relative_to(live.resolve()), "history inside dist")
    history.mkdir(mode=0o700, exist_ok=True)
    state = history / "current.json"
    old = digest(live)
    if state.exists():
        receipt = json.loads(state.read_text())
        require(
            (receipt["sha"], receipt["digest"]) == (current, old), "live frontend drift"
        )
    require(
        not history.resolve().is_relative_to(source.resolve()),
        "source contains history",
    )
    require(digest(source) == expected, "build or rollback receipt mismatch")
    entries(source)
    verify(live)
    work = Path(tempfile.mkdtemp(prefix="release-", dir=history))
    candidate = work / "dist"
    shutil.copytree(source, candidate, symlinks=True)
    require(digest(candidate) == expected, "staged content changed")
    retain_assets(live, candidate)
    for path in [candidate, *candidate.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    record = {
        "sha": target,
        "digest": digest(candidate),
        "previous": current,
        "backup": work.name,
        "previous_digest": old,
    }
    save(work / "plan.json", record)
    guard()
    require(digest(live) == old, "live directory changed")
    if not state.exists():
        # A crash between exchange and commit must not infer the old SHA on the next run.
        receipt = {"sha": current, "digest": old}
        save(state, receipt)
    exchange(live, candidate)
    try:
        verify(live)
        save(state, record)
    except BaseException:
        # A client may already have read the short-lived new index.
        try:
            retain_assets(live, candidate)
        finally:
            exchange(live, candidate)
        restored = {**receipt, "sha": current, "digest": digest(live)}
        save(state, restored)
        verify(live)
        raise
    print(json.dumps(record))


def backend_version():
    from scoped_release import SPLIT, read_state

    state = read_state()
    if state:
        for svc in SPLIT:
            tag = subprocess.check_output(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{.State.Running}} {{.Config.Image}} {{.Image}}",
                    "szzsbj-production-" + svc + "-1",
                ],
                text=True,
            ).strip()
            require(
                tag
                == "true "
                + state["services"][svc]["image"]
                + " "
                + state["x-images"][svc],
                "service drift: " + svc,
            )
        return state["x-release"]
    tags = set()
    for service in (
        "api",
        "celery-worker",
        "integration-sync",
        "integration-sync-control",
        "celery-beat",
    ):
        name = "szzsbj-production-" + service + "-1"
        tag = subprocess.check_output(
            [
                "docker",
                "inspect",
                "--format",
                "{{.State.Running}} {{.Config.Image}}",
                name,
            ],
            text=True,
        ).strip()
        require(
            re.fullmatch("true szzsbj-backend:[0-9a-f]{40}", tag),
            "unexpected service: " + service,
        )
        tags.add(tag.split(":")[1])
    require(len(tags) == 1, "mixed backend releases")
    return tags.pop()


def release_locks(stack: ExitStack, folder):
    for name in (
        "production-deploy",
        "release",
        "frontend-deploy",
        "backend-deploy",
    ):
        lock = stack.enter_context((folder / ("szzsbj-" + name + ".lock")).open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["status", "publish", "rollback"])
    parser.add_argument("--current")
    parser.add_argument("--target")
    parser.add_argument("--origin")
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--receipt")
    args = parser.parse_args()
    os.umask(0o022)
    with ExitStack() as stack:
        release_locks(stack, LOCK_ROOT)
        backend = backend_version()
        from scoped_release import read_state

        active_services = read_state()
        anchor = active_services["x-static"] if active_services else backend
        release = RELEASE_ROOT / anchor
        live = release / "source/frontend/dist"
        history = release / "frontend-history"
        state = history / "current.json"
        record = json.loads(state.read_text()) if state.exists() else {"sha": anchor}
        current = record["sha"]
        actual = digest(live)
        require(actual == record.get("digest", actual), "live directory drift")
        if args.action == "status":
            print(
                json.dumps({"backend": backend, "frontend": current, "digest": actual})
            )
            return
        require(
            args.current == current and args.target and args.origin,
            "expected current SHA and site origin",
        )
        if args.action == "publish":
            target = args.target
            require(
                plan(backend, current, target)["tier"] == "frontend",
                "not frontend-only",
            )
            require(
                args.dist
                and args.receipt
                and re.fullmatch(target + ":[0-9a-f]{64}", args.receipt),
                "supply verified build directory and matching SHA:digest receipt",
            )
            source, expected = args.dist, args.receipt.split(":")[1]
        else:
            require(
                record.get("previous") and args.target == record["previous"],
                "wrong rollback target",
            )
            target = record["previous"]
            source = history / record["backup"] / "dist"
            expected = record["previous_digest"]

        def guard():
            require(backend_version() == backend, "backend drift")
            if args.action == "publish":
                require(
                    git(
                        "ls-remote", "--exit-code", "origin", "refs/heads/main"
                    ).split()[0]
                    == target,
                    "main advanced",
                )

        activate(
            live,
            history,
            current,
            target,
            source,
            expected,
            lambda tree: check_http(args.origin, tree),
            guard,
        )


if __name__ == "__main__":
    main()
