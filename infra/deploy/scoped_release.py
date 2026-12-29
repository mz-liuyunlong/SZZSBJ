"""Opt-in seven-service releases. The reviewed state doubles as a Compose override."""

import json
import re
from pathlib import Path

from release_host import PREFIX, SERVICES, command, trusted
from release_tier import changes, kind, require

SPLIT = (*SERVICES[:-1], "sync-lingxing", "sync-walmart", SERVICES[-1])
STATE = Path("/var/lib/release-control/services.json")
REVIEW = Path("/etc/release-control/impact")


def read_state():
    if not STATE.exists():
        return None
    state = json.loads(trusted(STATE).read_bytes())
    require(
        set(state) == {"services", "x-release", "x-static", "x-policy", "x-images"},
        "unexpected service record",
    )
    require(
        set(state["services"]) == set(state["x-images"]) == set(SPLIT),
        "incomplete service record",
    )
    for name, svc in state["services"].items():
        require(
            set(svc) == {"image"}
            and re.fullmatch(PREFIX + "[0-9a-f]{40}", svc["image"]),
            "bad service tag",
        )
        require(
            re.fullmatch(r"sha256:[0-9a-f]{64}", state["x-images"][name]),
            "bad image ID",
        )
    for key in ("x-release", "x-static", "x-policy"):
        require(re.fullmatch("[0-9a-f]{40}", state[key]), "bad release marker")
    return state


def impact(scope, state, review):
    # Each path needs a reviewed service list for this exact base and target.
    require(
        scope["tier"] == "backend"
        and not scope["gateway_review"]
        and not scope["migration_review"]
        and scope["data_change"] == "none"
        and set(scope["changes"]) <= {"backend", "metadata"},
        "shared, mixed or incompatible change needs coordinated review",
    )
    require(
        review["base"] == state["x-release"] == scope["backend"]
        and review["target"] == scope["target"]
        and review["compatible"] is True,
        "invalid compatibility review",
    )
    files = review["files"]
    require(set(files) == set(scope["changes"]["backend"]), "unreviewed file")
    affected = set()
    for path, names in files.items():
        require(
            kind(path) == "backend"
            and isinstance(names, list)
            and names
            and set(names) <= set(SPLIT),
            "unknown consumer",
        )
        affected.update(names)
    require(affected and len(affected) < len(SPLIT), "use coordinated rollout")
    return [s for s in SPLIT if s in affected]


def add_scope(scope):
    state = read_state()
    if not state or scope["tier"] in ("none", "frontend"):
        return
    review = json.loads(trusted(REVIEW / (scope["target"] + ".json")).read_bytes())
    for tag in {s["image"][len(PREFIX) :] for s in state["services"].values()}:
        # A service left behind must have a reviewed chain, never an unrelated SHA.
        changes(tag, state["x-release"])
    scope.update(affected=impact(scope, state, review), service_state=state)


def snapshot(dc):
    rows = {}
    ids = dc("ps", "-q", *SPLIT).splitlines()
    require(
        len(ids) == len(SPLIT) and len(set(ids)) == len(SPLIT),
        "expected seven running containers",
    )
    raw = command(
        "docker",
        "inspect",
        "--format",
        '{{index .Config.Labels "com.docker.compose.service"}} {{.Id}} {{.Config.Image}} {{.Image}} '
        '{{.State.StartedAt}} {{.State.Running}} {{with index .State "Health"}}{{.Status}}{{else}}none{{end}}',
        *ids,
    )
    for line in raw.splitlines():
        svc, ident, tag, image, started, running, health = line.split()
        require(svc in SPLIT and svc not in rows, "duplicate or unexpected service")
        require(
            running == "true"
            and (health == "healthy" or (svc == "celery-beat" and health == "none")),
            "unhealthy " + svc,
        )
        rows[svc] = (tag, image, started, ident)
    require(set(rows) == set(SPLIT), "missing service")
    return rows


def verify_state(rows, state):
    for svc in SPLIT:
        require(
            rows[svc][:2] == (state["services"][svc]["image"], state["x-images"][svc]),
            "live drift " + svc,
        )


def replace(dc, services):
    dc(
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        "--wait",
        "--wait-timeout",
        "150",
        *services,
        timeout=210,
    )


def switch_services(
    dc, path, old, target, image, affected, check, mark, *, quiesce, resume
):
    """The caller holds release locks and has validated approval, CI, rollback and site."""
    from release import save

    require(
        affected
        and len(set(affected)) == len(affected)
        and set(affected) <= set(SPLIT),
        "invalid service scope",
    )
    require(json.loads(path.read_bytes()) == old, "service state changed")
    before = snapshot(dc)
    verify_state(before, old)
    new = json.loads(json.dumps(old))
    new["x-release"] = target
    for svc in affected:
        prior = old["services"][svc]["image"]
        require(
            command("docker", "image", "inspect", "-f", "{{.Id}}", prior)
            == before[svc][1],
            "rollback image mismatch",
        )
        new["services"][svc]["image"] = PREFIX + target
        new["x-images"][svc] = image
    require(
        command("docker", "image", "inspect", "-f", "{{.Id}}", PREFIX + target)
        == image,
        "candidate drift",
    )
    untouched = set(SPLIT) - set(affected)

    def validate(expected):
        rows = snapshot(dc)
        verify_state(rows, expected)
        require(
            all(before[s] == rows[s] for s in untouched), "unrelated service restarted"
        )
        check()

    # API changes never request a worker drain. Persist intent before any side effect.
    workers = [s for s in affected if s not in ("api", "celery-beat")]
    mark("scoped-preflight")
    try:
        if workers:
            mark("scoped-draining")
            quiesce(workers)
        require(snapshot(dc) == before, "service changed before cutover")
        mark("scoped-switching")
        save(path, new)
        replace(dc, affected)
        validate(new)
    except BaseException:
        current = json.loads(path.read_bytes())
        require(current in (old, new), "concurrent release state")
        if current == new:
            mark("scoped-restoring")
            save(path, old)
            replace(dc, affected)
        if workers:
            resume(workers)
        validate(old)
        mark("restored")
        raise
    mark("complete")
