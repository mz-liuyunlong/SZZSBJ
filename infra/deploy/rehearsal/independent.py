"""Repeat an API cutover and independently replace only the Walmart test consumer."""

import json
import time

from exercise import (
    base,
    change,
    check,
    dc,
    issue,
    project,
    redis,
    sr,
    state,
    target,
    verify_queues,
    wait_for,
)
from preflight import LabHost


def consumers(action, names):
    assert names == ["sync-walmart"]
    node = names[0] + "@" + dc("exec", "-T", names[0], "hostname")
    result = sr.command(
        "docker",
        "exec",
        "-i",
        project + "-api-1",
        "python",
        "-",
        action,
        node,
        data=(base / "worker_drain.py").read_bytes(),
        timeout=90,
    )
    assert result == "OK"


if __name__ == "__main__":
    old = json.loads(state.read_bytes())
    initial = sr.snapshot(dc)
    image = sr.command(
        "docker", "image", "inspect", "-f", "{{.Id}}", sr.PREFIX + target
    )
    assert initial["api"][1] != image
    start = time.monotonic()
    change(old, target, image)
    print("repeat API elapsed", round(time.monotonic() - start, 2), flush=True)
    startbeats = int(redis("get", "beats"))
    active = json.loads(state.read_bytes())
    issue("""q=route('lingxing')
work.apply_async(args=('independent',95),queue=q,routing_key=q)""")
    wait_for("independent:started", 1)

    def pause(names):
        consumers("drain", names)
        issue("""q=route('walmart')
work.apply_async(args=('waiting',0),queue=q,routing_key=q)""")
        assert not redis("get", "waiting:started")

    host = LabHost()
    expected = host.flags("sync-walmart", split=True)
    host.target = target
    host.override = {"sync-walmart": {"image": sr.PREFIX + target}}
    assert host.flags("sync-walmart", True, split=True) == expected

    def verify_worker():
        check()
        assert host.flags("sync-walmart", split=True) == expected

    sr.switch_services(
        dc,
        state,
        active,
        target,
        image,
        ["sync-walmart"],
        verify_worker,
        lambda phase: print(phase, flush=True),
        quiesce=pause,
        resume=lambda n: consumers("resume", n),
    )
    wait_for("waiting:finished", 1)
    assert not redis("get", "independent:finished")
    assert redis("get", "waiting:node") == "sync-walmart"
    wait_for("beats", startbeats + 2)
    verify_queues()
    wait_for("independent:finished", 1)
    final = sr.snapshot(dc)
    assert all(
        initial[n] == final[n] for n in sr.SPLIT if n not in ("api", "sync-walmart")
    )
    assert (
        redis("get", "independent:finished") == redis("get", "waiting:finished") == "1"
    )
    print(
        "PASS: worker cutover, queued message transferred, other workers untouched",
        flush=True,
    )
