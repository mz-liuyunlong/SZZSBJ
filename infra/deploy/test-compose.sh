#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
export IMAGE_TAG=compose-test RUNTIME_ENV_DIR="$tmp" API_PORT=8010
export MEDIA_STORAGE_ROOT="$tmp/media" WALMART_ARCHIVE_ROOT="$tmp/archive"
export WALMART_OUTBOX_ROOT="$tmp/outbox" BEAT_STATE_DIR="$tmp/beat"
for svc in api celery-worker integration-sync integration-sync-control celery-beat; do
    touch "$tmp/$svc.env"
done
dc() { docker compose --env-file /dev/null -f "infra/deploy/$1" --profile beat config "${@:2}"; }
unset GENERAL_QUEUES
dc docker-compose.yml -q
dc docker-compose.yml --format json | python3 -c '
import json, sys
cmd = json.load(sys.stdin)["services"]["celery-worker"]["command"]
assert set(cmd[cmd.index("-Q") + 1].split(",")) == {"integration","media","operation-logs","notifications","ai-keyword"}
'
if dc compose.production.yml -q 2>/dev/null; then echo "Missing GENERAL_QUEUES accepted" >&2; exit 1; fi
export GENERAL_QUEUES=integration,media,operation-logs,notifications,ai-keyword
dc compose.production.yml -q

for model in docker-compose.yml compose.production.yml; do
    dc "$model" --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
for svc in ("celery-worker", "integration-sync", "integration-sync-control"):
    cmd = services[svc]["command"]
    prefix = cmd[cmd.index("-n") + 1].split("@")[0] if "-n" in cmd else "celery"
    health = services[svc]["healthcheck"]
    assert health["test"] == ["CMD", "python", "-I", "app/worker_health.py", prefix]
    assert health["timeout"] == "25s" and health["retries"] == 3
    assert health["start_period"] in ("2m0s", "2m", "120s")
    assert health["interval"] in ("1m0s", "1m", "60s")
'
done
python3 infra/deploy/test_worker_health.py

# Exercise the real staging copy without a daemon build or access to secrets.
(
    umask 077
    docker() {
        if [[ $1 == image && $2 == inspect ]]; then return 0; fi
        [[ $1 == build && $3 == RUNTIME_IMAGE=* ]]
        local snapshot=${!#}
        test -f "$snapshot/app/celery_app.py"
        test -f "$snapshot/alembic.ini"
        test -z "$(find "$snapshot" \( -type f ! -perm -004 -o -type d ! -perm -005 \) -print -quit)"
    }
    export -f docker
    bash infra/deploy/build-images.sh
)
