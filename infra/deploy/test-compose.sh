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
