"""Linux Compose adapter. Site-only operations use an installed, root-owned command."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from release_tier import git, require

HERE = Path(__file__).resolve().parent
SERVICES = (
    "api",
    "celery-worker",
    "integration-sync",
    "integration-sync-control",
    "celery-beat",
)
SWITCHES = (
    "OPERATING_LINKAGE_RELEASED",
    "WFS_PERIOD_RELEASED",
    "ACTUAL_WFS_SALES_DATE_RELEASED",
    "WALMART_FILE_STAGE_APPROVED",
)
PREFIX = "szzsbj-backend:"


def command(*args, cwd=None, data=None, env=None, timeout=120):
    result = subprocess.run(
        list(map(str, args)),
        input=data,
        cwd=cwd,
        env=env,
        timeout=timeout,
        capture_output=True,
        check=False,
    )
    require(
        result.returncode == 0, f"{Path(args[0]).name} failed ({result.returncode})"
    )
    return result.stdout.decode().strip()


def trusted(path):
    p = Path(path)
    require(p.is_absolute() and p.resolve() == p and p.is_file(), "invalid site path")
    for parent in (p, *p.parents):
        st = parent.stat()
        require(st.st_uid == 0 and not st.st_mode & 0o022, "untrusted site path")
    return p


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def check_flags(values, service, *, split):
    allowed = (*SERVICES, "sync-lingxing", "sync-walmart") if split else SERVICES
    require(service in allowed, "unknown service")
    require(
        set(values) == set(SWITCHES) and all(v in ("0", "1") for v in values.values()),
        "switch missing",
    )
    expected = "0" if service in ("celery-beat", "sync-lingxing") else "1"
    require(
        values["WALMART_FILE_STAGE_APPROVED"] == expected,
        "unexpected file staging permission: " + service,
    )
    require(
        values["ACTUAL_WFS_SALES_DATE_RELEASED"] != "1"
        or values["WFS_PERIOD_RELEASED"] != "1",
        "WFS conflict",
    )
    return values


def check_patch(files, approved, changed, target, now):
    require(set(files) == set(approved), "unreviewed hotfix or missing patch")
    for name, blob in files.items():
        rule = approved[name]
        require(
            name.startswith("backend/app/")
            and name.endswith(".py")
            and name not in changed
            and rule["sha256"] == checksum(blob)
            and rule["target"] == target
            and rule["expires"] > now,
            "hotfix collision, changed digest or expired review",
        )


def reviewed_stores(config):
    baseline = config["stores"]
    if "active_snapshot" not in config:
        return baseline
    path = trusted(config["active_snapshot"])
    require(not path.with_suffix(".pending").exists(), "enrollment pending")
    snapshot = json.loads(path.read_bytes())
    codes = snapshot["active"]
    require(
        isinstance(baseline, list)
        and baseline
        and len(baseline) == len(set(baseline))
        and isinstance(codes, list)
        and 1 <= len(codes) <= 200
        and all(re.fullmatch("(?:CN|HK)[0-9]{4}", code) for code in codes)
        and set(baseline) <= set(codes) == set(snapshot["rules"]["stores"])
        and len(set(codes)) == len(codes),
        "invalid reviewed store snapshot",
    )
    return codes


class Host:
    def __init__(self, config, target, folder):
        self.config = config
        self.target = target
        self.folder = folder
        self.root = Path("/opt/szzsbj/releases")
        self.release = self.root / target
        self.dist = folder / "dist"
        self.hook = trusted(config["site_command"])
        self.compose_base = [
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
            "compose",
            "-p",
            "szzsbj-production",
            "--env-file",
            trusted(config["release_env"]),
        ]
        for path in config["compose_files"]:
            self.compose_base.extend(["-f", trusted(path)])
        self.compose_base.extend(["--profile", "beat"])

    def site_id(self):
        raw = trusted("/etc/release-control/site.json").read_bytes()
        require(json.loads(raw) == self.config, "site configuration changed")
        return checksum(raw + trusted(self.hook).read_bytes())

    def site(self, action, *args, timeout=180):
        # No shell, secret values or raw site output in the report.
        reply = command(
            self.hook, action, self.target, self.folder, *args, timeout=timeout
        )
        if action not in (
            "baseline",
            "schema",
            "idle",
            "probe",
            "audit-pending",
            "compatible",
            "cycles",
        ):
            require(reply == "OK", "missing site receipt: " + action)
        return reply

    def compose(self, *args, tag=None, **options):
        env = dict(os.environ)
        env.pop("IMAGE_TAG", None)
        env.pop("SYNC_SPLIT", None)
        if tag:
            env["IMAGE_TAG"] = tag
        from scoped_release import STATE

        files = ["-f", trusted(STATE)] if STATE.exists() and not tag else []
        return command(*self.compose_base, *files, *args, env=env, **options)

    def containers(self, sha, services=SERVICES):
        result = {}
        for svc in services:
            info = json.loads(
                command(
                    "docker",
                    "inspect",
                    "--format",
                    "{{json .State}}",
                    "szzsbj-production-" + svc + "-1",
                )
            )
            require(
                info["Running"]
                and (svc == "celery-beat" or info["Health"]["Status"] == "healthy"),
                svc + " unhealthy",
            )
            image, tag = command(
                "docker",
                "inspect",
                "-f",
                "{{.Image}} {{.Config.Image}}",
                "szzsbj-production-" + svc + "-1",
            ).split()
            require(
                tag == PREFIX + sha and re.fullmatch("sha256:[0-9a-f]{64}", image),
                "image drift",
            )
            result[svc] = image
        require(len(set(result.values())) == 1, "mixed image ids")
        return result

    def flags(self, svc, candidate=False, *, split=False):
        # Run the application validator inside the actual service environment.
        # Only a fixed set of boolean switches may leave the container.
        probe = (HERE / "service_probe.py").read_bytes()
        args = ("python", "-", svc, str(int(split)), *SWITCHES)
        try:
            if candidate:
                raw = self.compose(
                    "run",
                    "--rm",
                    "--no-deps",
                    "-T",
                    "--pull",
                    "never",
                    "--entrypoint",
                    "python",
                    svc,
                    *args[1:],
                    tag=self.target,
                    data=probe,
                )
            else:
                raw = self.compose("exec", "-T", svc, *args, data=probe)
            values = json.loads(raw)
        except (ValueError, subprocess.TimeoutExpired):
            phase = "candidate" if candidate else "running"
            raise ValueError(f"{phase} application probe failed: {svc}") from None
        return check_flags(values, svc, split=split)

    def patches(self, plan):
        import time

        old = self.root / plan["backend"] / "runtime"
        require(
            command("git", "rev-parse", "HEAD", cwd=old) == plan["backend"],
            "old runtime revision",
        )
        require(
            not command("git", "ls-files", "--others", "--exclude-standard", cwd=old),
            "untracked runtime files",
        )
        names = command("git", "diff", "--name-only", "HEAD", cwd=old).splitlines()
        require(
            all(
                (old / n).resolve().is_relative_to(old) and not (old / n).is_symlink()
                for n in names
            ),
            "hotfix path",
        )
        files = {n: (old / n).read_bytes() for n in names}
        changed = set().union(*plan["changes"].values())
        check_patch(
            files, self.config.get("patches", {}), changed, self.target, time.time()
        )
        for name, blob in files.items():
            for svc in plan.get("service_state", {}).get("services", SERVICES):
                require(
                    self.compose(
                        "exec", "-T", svc, "sha256sum", name.removeprefix("backend/")
                    ).split()[0]
                    == checksum(blob),
                    "live patch differs",
                )
        return files

    def baseline(self, plan):
        from scoped_release import snapshot, verify_state

        state = plan.get("service_state")
        images = None
        if state:
            rows = snapshot(self.compose)
            verify_state(rows, state)
            images = state["x-images"]
        details = json.loads(self.site("baseline", plan["backend"]))
        require(
            details["policy"] == (state["x-policy"] if state else plan["backend"])
            and re.fullmatch("[a-zA-Z0-9_]+", details["schema"])
            and re.fullmatch("[a-f0-9]{64}", details["config_digest"])
            and details["rollback_ready"] is True,
            "unknown site baseline",
        )
        return {
            "policy": details["policy"],
            "schema": details["schema"],
            "config_digest": details["config_digest"],
            "images": images or self.containers(plan["backend"]),
            "flags": {
                s: self.flags(s, split=bool(state)) for s in (images or SERVICES)
            },
            "patches": {n: checksum(b) for n, b in self.patches(plan).items()},
        }

    def policy(self, mode, previous):
        env = dict(
            os.environ,
            IMAGE_TAG=self.target,
            POLICY_STAGE=str(trusted(self.config["policy_stage"])),
            POLICY_CHECK=str(trusted(self.config["policy_check"])),
        )
        if "active_snapshot" in self.config:
            env["SZZSBJ_WALMART_ACTIVE_SNAPSHOT"] = str(
                trusted(self.config["active_snapshot"])
            )
        raw = command(
            "bash",
            HERE / "production-policy.sh",
            mode,
            self.target,
            env=env,
            timeout=300,
        )
        values = dict(re.findall(r"^([A-Z_]+)= *([^\s]+)", raw, re.MULTILINE))
        require(
            values.get("TARGET") == self.target
            and values.get("STORES") == str(len(reviewed_stores(self.config)))
            and values.get("OPERATIONS") == str(self.config["operations"])
            and values.get("CHANGED_STORES") == "0",
            "unreviewed policy change",
        )
        if mode == "preview":
            require(
                values.get("PREVIOUS") == previous
                and values.get("RELEASE_POLICY_PREFLIGHT") == "PASS"
                and values.get("OWNER_DIFFERENCES") == "0"
                and values.get("STATUS") == "PREVIEW",
                "policy preview",
            )
        else:
            require(
                values.get("PREVIOUS") == self.target
                and values.get("STATUS") == "UNCHANGED",
                "policy verification",
            )
            if mode == "apply":
                require(
                    values.get("RELEASE_POLICY_STAGE") == "SUCCESS"
                    and values.get("SYNC") == "CHECKPOINTED",
                    "policy not confirmed",
                )
        return {
            k: values[k]
            for k in (
                "PREVIOUS",
                "TARGET",
                "STORES",
                "OPERATIONS",
                "CHANGED_STORES",
                "STATUS",
            )
        }

    def build(self, plan):
        patches = self.patches(plan)
        self.release.mkdir(mode=0o700, exist_ok=True)
        for name in ("source", "runtime"):
            path = self.release / name
            if not path.exists():
                command(
                    "git",
                    "clone",
                    "--no-local",
                    "--no-checkout",
                    ".",
                    path,
                    timeout=300,
                )
                command("git", "checkout", "--detach", self.target, cwd=path)
                command(
                    "git",
                    "remote",
                    "set-url",
                    "origin",
                    git("remote", "get-url", "origin"),
                    cwd=path,
                )
            require(
                command("git", "rev-parse", "HEAD", cwd=path) == self.target,
                "checkout mismatch",
            )
            if name == "runtime":
                for file, blob in patches.items():
                    dest = path / file
                    require(dest.is_file() and dest.resolve() == dest, "patch path")
                    dest.write_bytes(blob)
            expected = set(patches) if name == "runtime" else set()
            require(
                set(
                    command("git", "diff", "--name-only", "HEAD", cwd=path).splitlines()
                )
                == expected
                and not command(
                    "git", "ls-files", "--others", "--exclude-standard", cwd=path
                ),
                "dirty build input",
            )
            command(
                "uv",
                "sync",
                "--frozen",
                "--offline",
                "--no-dev",
                "--python",
                "3.13",
                cwd=path / "backend",
                timeout=300,
            )
        command(
            "bash",
            "infra/deploy/build-images.sh",
            cwd=self.release / "runtime",
            env=dict(os.environ, IMAGE_TAG=self.target),
            timeout=1200,
        )
        image = command(
            "docker", "image", "inspect", "-f", "{{.Id}}", PREFIX + self.target
        )
        require(
            set(self.compose("config", "--images", tag=self.target).splitlines())
            == {PREFIX + self.target},
            "candidate image mismatch",
        )
        self.site("candidate", image)
        return image
