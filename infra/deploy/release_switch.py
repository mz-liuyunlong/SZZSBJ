"""Serialized switch. Persist intent before writes, never replay uncertain operations."""

import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

from frontend_release import (
    LOCK_ROOT,
    backend_version,
    check_http,
    digest,
    release_locks,
)
from release import current, encoded, exclusive, save, validate
from release_host import HERE, SERVICES, checksum, command, trusted
from release_tier import require

APP = SERVICES[:-1]
BEAT = SERVICES[-1]
PROBES = ("wfs_inventory", "recon_report_dates", "wfs_inventory_health_download")


def authorize(approval, manifest, now):
    require(
        approval["manifest"] == checksum(encoded(manifest))
        and approval["expires"] > now
        and approval["deploy"] is True,
        "missing or expired release approval",
    )
    if manifest["scope"]["migration_review"]:
        require(
            approval.get("migration") == manifest["head"]
            and manifest["head"] != manifest["baseline"]["schema"],
            "separate migration approval required",
        )


def stores(config):
    from release_host import reviewed_stores

    codes = reviewed_stores(config)
    require(
        isinstance(codes, list)
        and 1 <= len(codes) <= 200
        and len(codes) == len(set(codes))
        and all(re.fullmatch("(?:CN|HK)[0-9]{4}", v) for v in codes),
        "distinct reviewed stores required",
    )
    return codes


def probe_stores(host):
    serial = threading.Lock()
    throttled = threading.Event()
    width = 2 if host.config.get("two_stores_approved") is True else 1

    def one(code):
        checks = []
        for op in PROBES:
            for attempt in range(4):
                if throttled.is_set():
                    with serial:
                        reply = host.site("probe", code, op)
                else:
                    reply = host.site("probe", code, op)
                if reply == "PASS":
                    checks.append(op)
                    break
                require(
                    reply == "RATE_LIMIT" and attempt < 3,
                    "store probe failed: " + code + " " + op,
                )
                throttled.set()
                time.sleep(5 * (attempt + 1))
        return code, checks

    with ThreadPoolExecutor(width) as pool:
        result = dict(pool.map(one, stores(host.config)))
    require(
        set(result) == set(stores(host.config))
        and all(tuple(v) == tuple(PROBES) for v in result.values()),
        "probe mismatch",
    )
    return result


def verify_services(host, m, beat=False):
    services = SERVICES if beat else APP
    require(
        set(host.compose("ps", "--services", "--status", "running").splitlines())
        == set(services),
        "unexpected running services",
    )
    require(
        set(host.containers(host.target, services).values()) == {m["image"]},
        "running image mismatch",
    )
    for svc in services:
        require(
            host.flags(svc) == m["baseline"]["flags"][svc],
            "runtime switch drift: " + svc,
        )
    require(host.site("schema") == m["head"], "schema drift")
    host.site("owner-health")
    host.site("health")


def verify_workers(host, services=APP):
    nodes = [
        svc + "@" + host.compose("exec", "-T", svc, "hostname") for svc in services[1:]
    ]
    host.compose(
        "exec",
        "-T",
        "api",
        "python",
        "-",
        *nodes,
        data=(HERE / "verify_queues.py").read_bytes(),
    )
    host.site("registered")


def drain(host, seconds=180):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = host.site("idle", timeout=45)
        if state == "IDLE":
            return
        require(state == "BUSY", "unknown queue status")
        time.sleep(3)
    raise TimeoutError("tasks did not drain")


def live(host, m):
    scope = m["scope"]
    if scope["tier"] == "frontend":
        actual = json.loads(
            command(sys.executable, "-B", HERE / "frontend_release.py", "status")
        )
        require(
            actual["backend"] == scope["backend"] and actual["frontend"] == host.target,
            "static version mismatch",
        )
        check_http(host.config["origin"], host.dist)
        return
    if "affected" in scope:
        from scoped_release import SPLIT, read_state, snapshot, verify_state

        state = read_state()
        require(state and state["x-release"] == host.target, "scoped version mismatch")
        rows = snapshot(host.compose)
        verify_state(rows, state)
        for name in SPLIT:
            want = (
                m["image"]
                if name in scope["affected"]
                else m["baseline"]["images"][name]
            )
            require(rows[name][1] == want, "image drift")
            require(
                host.flags(name, split=True) == m["baseline"]["flags"][name],
                "runtime switch drift: " + name,
            )
        host.site("health")
        verify_workers(host, SPLIT[:-1])
        return
    verify_services(host, m, True)
    host.policy("verify", host.target)
    check_http(host.config["origin"], host.release / "source/frontend/dist")
    verify_workers(host)
    host.site("verify-business")


def precheck(host, m):
    scope = m["scope"]
    require(backend_version() == scope["backend"], "backend changed")
    old = host.root / scope.get("service_state", {}).get("x-static", scope["backend"])
    history = old / "frontend-history/current.json"
    active = (
        json.loads(history.read_bytes())["sha"]
        if history.exists()
        else scope.get("service_state", {}).get("x-static", scope["backend"])
    )
    require(
        active == scope["frontend"]
        and digest(old / "source/frontend/dist") == scope["live_digest"],
        "frontend changed",
    )
    validate(host, m)
    if "affected" not in scope:
        stores(host.config)
    host.site("preflight")
    host.site("snapshot")
    host.site("backup-release")
    current(host.target)


class Switch:
    def __init__(self, host, m):
        self.host = host
        self.m = m
        self.path = host.folder / "state.json"
        self.state = (
            json.loads(self.path.read_bytes())
            if self.path.exists()
            else {"phase": "ready", "events": [], "manifest": checksum(encoded(m))}
        )
        require(self.state["manifest"] == checksum(encoded(m)), "inconsistent journal")

    def mark(self, phase, **details):
        self.state["events"].append({"phase": phase, "time": time.time()})
        self.state.update(phase=phase, **details)
        save(self.path, self.state)
        print(phase, flush=True)

    def stop(self):
        h = self.host
        self.mark("draining")
        h.compose("stop", BEAT, timeout=350)
        started = time.monotonic()
        drain(h)
        current(h.target)
        elapsed = round(time.monotonic() - started, 2)
        h.site("pause")
        self.mark("paused", paused=time.time(), online_drain_seconds=elapsed)
        # Close the race with submissions accepted while the API was still live.
        require(h.site("idle", timeout=45) == "IDLE", "queue changed during pause")
        h.site("freeze-check")
        self.mark("stopping")

        def stop(svc):
            start = time.monotonic()
            h.compose("stop", svc, timeout=360)
            return svc, round(time.monotonic() - start, 2)

        with ThreadPoolExecutor(len(APP)) as pool:
            timings = dict(pool.map(stop, APP))
        h.site("owner-stop")
        h.site("stopped")
        self.mark("stopped", stop_seconds=timings)

    def migrate(self):
        h = self.host
        m = self.m
        scope = m["scope"]
        current(h.target)
        require(h.site("schema") == m["baseline"]["schema"], "unexpected schema")
        command(
            "bash",
            HERE / "backup-if-needed.sh",
            scope["backend"],
            scope["frontend"],
            h.target,
            "--data-change",
            scope["data_change"],
            timeout=900,
        )
        if scope["migration_review"]:
            self.mark("migrating")
            h.compose(
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "--pull",
                "never",
                "-e",
                "PRODUCTION_MIGRATIONS_AUTHORIZED=true",
                "-e",
                "PGOPTIONS=-c lock_timeout=5s -c statement_timeout=90s",
                "api",
                "alembic",
                "upgrade",
                m["head"],
                tag=h.target,
                timeout=300,
            )
        require(h.site("schema") == m["head"], "migration needs inspection")
        h.site("schema-check")
        self.mark("schema-verified")

    def apply(self):
        h = self.host
        current(h.target)
        h.site("stopped")
        self.mark("policy-pending")
        receipt = h.policy("apply", self.m["scope"]["backend"])
        self.mark("policy-confirmed", policy=receipt)

    def start(self):
        h = self.host
        h.site("activate-tag", self.m["scope"]["backend"])
        h.site("owner-start")
        h.site("owner-health")
        h.compose(
            "up",
            "-d",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "300",
            *APP,
            timeout=360,
        )
        self.mark("checking")

    def check(self):
        h = self.host
        verify_services(h, self.m)
        h.policy("verify", h.target)
        with ThreadPoolExecutor(3) as pool:
            probes = (
                pool.submit(probe_stores, h)
                if self.m["scope"]["gateway_review"]
                else None
            )
            workers = pool.submit(verify_workers, h)
            business = pool.submit(h.site, "compare-snapshot", timeout=300)
            workers.result()
            business.result()
            results = probes.result() if probes is not None else {}
        require(h.site("audit-pending") == "0", "audit backlog")
        h.policy("verify", h.target)
        require(
            digest(h.release / "source/frontend/dist") == self.m["site_digest"],
            "static drift",
        )
        h.site("activate-static")
        check_http(h.config["origin"], h.release / "source/frontend/dist")
        h.site("before-open")
        self.mark("opening", probes=results)
        h.site("open")
        self.mark("restoring-beat", opened=time.time())
        h.compose("up", "-d", "--no-build", "--no-deps", "--pull", "never", BEAT)
        self.mark("observing")

    def observe(self):
        h = self.host
        verify_services(h, self.m, True)
        require(int(h.site("cycles", timeout=400)) >= 2, "two natural cycles required")
        self.mark("complete")

    def restore(self):
        # Automatic rollback ends at the first possible schema or policy write.
        h = self.host
        self.mark("restoring")
        require(
            h.site("compatible", self.m["scope"]["backend"]) == "SAFE",
            "restore requires review",
        )
        h.site("restore", self.m["scope"]["backend"], timeout=480)
        require(
            h.containers(self.m["scope"]["backend"]) == self.m["baseline"]["images"],
            "restore mismatch",
        )
        self.mark("restored")

    def run(self, resume=False):
        phase = self.state["phase"]
        if phase == "complete":
            return
        if not resume:
            require(phase == "ready", "prior attempt requires explicit recovery")
            try:
                self.stop()
                self.migrate()
                self.apply()
            except Exception:
                if self.state["phase"] in ("draining", "paused", "stopping", "stopped"):
                    self.restore()
                raise
        else:
            require(
                phase
                in ("policy-pending", "policy-confirmed", "checking", "observing"),
                "manual recovery required",
            )
            self.host.site("recovery-check", phase)
            if phase == "policy-pending":
                receipt = self.host.policy("verify", self.host.target)
                self.mark("policy-confirmed", policy=receipt)
        if self.state["phase"] == "policy-confirmed":
            self.start()
        if self.state["phase"] == "checking":
            self.check()
        if self.state["phase"] == "observing":
            self.observe()


def operate(host, m, action):
    require(host.target == m["scope"]["target"], "wrong target")
    if action == "verify":
        live(host, m)
        print("VERIFIED")
        return
    approval = trusted(Path("/etc/release-control/approvals") / (host.target + ".json"))

    def permission():
        authorize(json.loads(approval.read_bytes()), m, time.time())

    permission()
    switch = Switch(host, m)
    ready = time.time()
    if switch.state["phase"] == "complete":
        live(host, m)
        return
    if m["scope"]["tier"] == "frontend":
        require(
            action == "deploy" and switch.state["phase"] == "ready",
            "check static history before retry",
        )
        validate(host, m)
        switch.mark("static-pending")
        command(
            sys.executable,
            "-B",
            HERE / "frontend_release.py",
            "publish",
            "--current",
            m["scope"]["frontend"],
            "--target",
            host.target,
            "--origin",
            host.config["origin"],
            "--dist",
            host.dist,
            "--receipt",
            host.target + ":" + m["static"]["digest"],
        )
        switch.mark("complete")
    else:
        with ExitStack() as stack:
            release_locks(stack, LOCK_ROOT)
            stack.enter_context(exclusive(LOCK_ROOT / "szzsbj-996-recovery.lock"))
            if action == "deploy":
                require(switch.state["phase"] == "ready", "use recovery procedure")
                precheck(host, m)
            else:
                require(host.site_id() == m["site"], "recovery configuration changed")
                require(
                    command(
                        "docker",
                        "image",
                        "inspect",
                        "-f",
                        "{{.Id}}",
                        "szzsbj-backend:" + host.target,
                    )
                    == m["image"],
                    "recovery image drift",
                )
            permission()
            if "affected" in m["scope"]:
                from scoped_release import SPLIT, STATE, switch_services

                scope = m["scope"]

                def check():
                    host.site("health")
                    require(host.site("schema") == m["head"], "schema drift")
                    for name in scope["affected"]:
                        require(
                            host.flags(name, split=True)
                            == m["baseline"]["flags"][name],
                            "switch drift",
                        )
                    if any(s not in ("api", BEAT) for s in scope["affected"]):
                        verify_workers(host, SPLIT[:-1])

                if action == "resume":
                    require(
                        switch.state["phase"]
                        in ("scoped-draining", "scoped-switching", "scoped-restoring"),
                        "check journal",
                    )
                    host.site("scoped-restore", *scope["affected"], timeout=480)
                    require(host.baseline(scope) == m["baseline"], "restore drift")
                    switch.mark("restored")
                    return

                def consumers(action, names):
                    nodes = [
                        n + "@" + host.compose("exec", "-T", n, "hostname")
                        for n in names
                    ]
                    reply = host.compose(
                        "exec",
                        "-T",
                        "api",
                        "python",
                        "-",
                        action,
                        *nodes,
                        data=(HERE / "worker_drain.py").read_bytes(),
                        timeout=600,
                    )
                    require(reply == "OK", "consumer transition failed")

                switch_services(
                    host.compose,
                    STATE,
                    scope["service_state"],
                    host.target,
                    m["image"],
                    scope["affected"],
                    check,
                    switch.mark,
                    quiesce=lambda names: consumers("drain", names),
                    resume=lambda names: consumers("resume", names),
                )
            else:
                switch.run(action == "resume")
    s = switch.state
    save(
        host.folder / "report.json",
        {
            "target": host.target,
            "ci": m["ci"],
            "events": s["events"],
            "probes": s.get("probes", {}),
            "store_probe_status": ("passed" if s.get("probes") else "not_applicable"),
            "prepare_seconds": m["prepare_seconds"],
            "approval_wait_seconds": round(
                max(0, ready - m.get("prepared_at", ready)), 2
            ),
            "online_drain_seconds": s.get("online_drain_seconds", 0),
            "stop_seconds": s.get("stop_seconds", {}),
            "affected": m["scope"].get("affected"),
            "api_pause_seconds": (
                None
                if "affected" in m["scope"]
                else round(s.get("opened", 0) - s.get("paused", 0), 2)
            ),
            "total_seconds": round(time.time() - m["started"], 2),
        },
    )
