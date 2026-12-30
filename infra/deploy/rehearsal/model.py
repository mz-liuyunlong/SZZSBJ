"""Render a private lab from the actual Compose commands, without site mounts or ports."""

import json
import os
import subprocess
import sys
from pathlib import Path

root = Path.cwd()
assert root.parent == Path("/tmp") and root.name.startswith("szz-split247-")
project = root.name.lower()
base = Path(__file__).resolve().parents[1]
mode, tag = sys.argv[1:]
assert mode in ("old", "split")
split = mode == "split"
args = [
    "docker",
    "compose",
    "--env-file",
    "/dev/null",
    "-p",
    project,
    "-f",
    str(base / "compose.production.yml"),
]
if split:
    args += ["-f", str(base / "compose.split.yml")]
empty = root / "empty"
empty.mkdir(exist_ok=True)
for name in (
    "api",
    "celery-worker",
    "integration-sync",
    "integration-sync-control",
    "celery-beat",
    "sync-lingxing",
    "sync-walmart",
):
    link = empty / (name + ".env")
    if not link.is_symlink():
        link.symlink_to("/dev/null")
    assert link.resolve() == Path("/dev/null")
env = {
    "PATH": os.environ["PATH"],
    "HOME": os.environ["HOME"],
    "IMAGE_TAG": tag,
    "API_PORT": "8010",
    "RUNTIME_ENV_DIR": str(empty),
    "MEDIA_STORAGE_ROOT": "/unused",
    "WALMART_ARCHIVE_ROOT": "/unused",
    "WALMART_OUTBOX_ROOT": "/unused",
    "BEAT_STATE_DIR": "/unused",
    "SYNC_SPLIT": str(int(split)),
    "GENERAL_QUEUES": "integration,media,operation-logs,notifications,ai-keyword",
}
render = json.loads(
    subprocess.check_output(
        args + ["--profile", "beat", "config", "--format", "json"], env=env
    )
)
services = render["services"]
assert len(services) == (7 if split else 5)
for name, svc in services.items():
    for field in ("env_file", "volumes", "network_mode", "profiles", "restart"):
        svc.pop(field, None)
    svc["networks"] = ["private"]
    svc["mem_limit"] = "560m"
    svc["environment"] = {
        k: v for k, v in svc["environment"].items() if k.startswith("INTEGRATION_SYNC_")
    }
    svc["environment"].update(
        APP_ENV="test",
        TEST_DATABASE_URL="postgresql+psycopg://probe@db/probe",
        SZZSBJ_WALMART_FILE_STAGE_APPROVED=(
            "0" if name in ("celery-beat", "sync-lingxing") else "1"
        ),
        CELERY_BROKER_URL="redis://cache:6379/0",
        PYTHONPATH="/probe:/srv/backend",
        PYTHONDONTWRITEBYTECODE="1",
    )
    svc["volumes"] = [str(base / "rehearsal/probe.py") + ":/probe/probe.py:ro"]
    if name != "api":
        cmd = svc["command"]
        assert cmd[2] == "app.celery_app:celery_app"
        cmd[2] = "probe:app"
        if name == "celery-beat":
            cmd[cmd.index("-s") + 1] = "/tmp/beat"
    if "healthcheck" in svc:
        svc["healthcheck"].update(
            interval="12s", start_interval="3s", start_period="90s"
        )
    assert not svc.get("ports") and not svc.get("privileged")
services["cache"] = {
    "image": "redis:7.4-alpine",
    "command": ["redis-server", "--save", "", "--appendonly", "no"],
    "networks": ["private"],
    "mem_limit": "96m",
}
services["db"] = {
    "image": "postgres:14-bookworm",
    "environment": {"POSTGRES_USER": "probe", "POSTGRES_HOST_AUTH_METHOD": "trust"},
    "tmpfs": ["/var/lib/postgresql/data"],
    "networks": ["private"],
    "mem_limit": "180m",
}
Path(mode + ".json").write_text(
    json.dumps(
        {
            "name": project,
            "networks": {"private": {"internal": True}},
            "services": services,
        }
    )
)
