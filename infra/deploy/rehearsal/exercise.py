"""Run only in a disposable split247 project with its own Redis and PostgreSQL."""

import json
import subprocess
import sys
import time
from pathlib import Path

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
import scoped_release as sr
from release import save

root = Path.cwd()
assert root.parent == Path("/tmp") and root.name.startswith("szz-split247-")
project = root.name.lower()
state = root / "pins.json"
lab = json.loads(Path("split.json").read_bytes())
assert lab["name"] == project and lab["networks"] == {"private": {"internal": True}}
assert all(
    s.get("networks") == ["private"]
    and not s.get("ports")
    and not s.get("network_mode")
    for s in lab["services"].values()
)
tag = lab["services"]["api"]["image"].split(":")[1]
assert tag.startswith("split247-")
target = tag + "-api"
dc_args = [
    "docker",
    "compose",
    "-p",
    project,
    "--env-file",
    "/dev/null",
    "-f",
    "split.json",
]


def dc(*args, timeout=210):
    extra = ["-f", str(state)] if state.exists() else []
    return sr.command(*dc_args, *extra, *args, timeout=timeout)


def redis(*args):
    return sr.command(
        "docker", "exec", project + "-cache-1", "redis-cli", "-n", "3", "--raw", *args
    )


def issue(code):
    return sr.command(
        "docker",
        "exec",
        project + "-api-1",
        "python",
        "-c",
        "from probe import store,work;from app.celery_app import integration_sync_execution_queue as route\n"
        + code,
    )


def check():
    assert (
        dc(
            "exec",
            "-T",
            "api",
            "python",
            "-c",
            "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8010/health', timeout=5).status)",
        )
        == "200"
    )


def wait_for(key, n, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if int(redis("get", key) or "0") >= n:
            return
        time.sleep(1)
    raise RuntimeError(key)


def verify_queues():
    args = [name + "@" + dc("exec", "-T", name, "hostname") for name in sr.SPLIT[1:-1]]
    print(
        sr.command(
            "docker",
            "exec",
            "-i",
            project + "-api-1",
            "python",
            "-",
            *args,
            data=(base / "verify_queues.py").read_bytes(),
            timeout=60,
        ),
        flush=True,
    )


def change(old, tag, image, verify=check):
    def unexpected(*a):
        raise AssertionError("API switch asked to drain workers")

    sr.switch_services(
        dc,
        state,
        old,
        tag,
        image,
        ["api"],
        verify,
        lambda phase: print(phase, round(time.monotonic(), 1), flush=True),
        quiesce=unexpected,
        resume=unexpected,
    )


def exercise():
    assert not state.exists()
    rows = sr.snapshot(dc)
    assert len({v[1] for v in rows.values()}) == 1
    assert redis("get", "legacy:finished") == "1"
    verify_queues()
    print("legacy survived exactly once", flush=True)
    original = {
        "services": {s: {"image": v[0]} for s, v in rows.items()},
        "x-images": {s: v[1] for s, v in rows.items()},
        "x-release": tag,
        "x-policy": tag,
        "x-static": tag,
    }
    save(state, original)
    # A different image ID, same code: exercise the cutover without introducing business changes.
    subprocess.run(
        [
            "docker",
            "build",
            "--network",
            "none",
            "--pull=false",
            "-q",
            "-t",
            sr.PREFIX + target,
            "-",
        ],
        input=(
            "FROM " + sr.PREFIX + tag + "\nLABEL rehearsal=" + project + "\n"
        ).encode(),
        check=True,
    )
    image = sr.command(
        "docker", "image", "inspect", "-f", "{{.Id}}", sr.PREFIX + target
    )
    assert image != rows["api"][1]
    startbeats = int(redis("get", "beats"))
    issue("""for p,k,secs in [('lingxing','long',85),('lingxing','queued',0),('walmart','wm',0),('internal','internal',0),('shopify','retry',0)]:
 q=route(p)
 work.apply_async(args=(k,secs,k=='retry'),queue=q,routing_key=q)
""")
    wait_for("long:started", 1)
    for k in ("wm", "internal", "retry"):
        wait_for(k + ":finished", 1, 25)
    assert redis("get", "retry:started") == "2"
    assert not redis("get", "queued:started")
    print("isolated lanes and retry OK", flush=True)
    start = time.monotonic()
    change(original, target, image)
    print("API elapsed", round(time.monotonic() - start, 2), flush=True)
    assert not redis("get", "long:finished")
    wait_for("beats", startbeats + 2)
    print("beats", startbeats, redis("get", "beats"), flush=True)
    candidate = json.loads(state.read_bytes())
    first = True

    def fail_once():
        nonlocal first
        check()
        if first:
            first = False
            raise RuntimeError("injected")

    try:
        change(candidate, tag, rows["api"][1], fail_once)
    except RuntimeError as exc:
        assert str(exc) == "injected"
    else:
        raise AssertionError("expected failure")
    assert json.loads(state.read_bytes()) == candidate
    assert sr.snapshot(dc)["api"][1] == image
    print("failed cutover rolled back", flush=True)
    wait_for("queued:finished", 1)
    for k, worker in zip(
        ["long", "queued", "wm", "internal", "retry"],
        [
            "sync-lingxing",
            "sync-lingxing",
            "sync-walmart",
            "integration-sync",
            "integration-sync",
        ],
        strict=True,
    ):
        assert (
            redis("get", k + ":finished") == "1" and redis("get", k + ":node") == worker
        )
    change(candidate, tag, rows["api"][1])
    verify_queues()
    final = sr.snapshot(dc)
    assert all(rows[s] == final[s] for s in sr.SPLIT if s != "api")
    print(
        "PASS: seven services, six untouched, rollback, no duplicate completions",
        flush=True,
    )


if __name__ == "__main__":
    exercise()
