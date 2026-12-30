#!/usr/bin/env bash
# Run from a fresh, private /tmp/szz-split247-XXXXXXXX directory.
# Supply two already-built, dedicated test tags without the szzsbj-backend: prefix.
set -euo pipefail
umask 077
[[ "$PWD" =~ ^/tmp/szz-split247-[A-Za-z0-9]{8}$ && -O "$PWD" && ! -e old.json && ! -e pins.json ]]
P=${PWD##*/}
P=${P,,}
[[ $1 == split247-* && $2 == split247-* && $1 != "$2" ]]
test -z "$(docker ps -aq --filter label=com.docker.compose.project="$P")"
for tag in "$1" "$2"; do docker image inspect -f '{{.Id}}' "szzsbj-backend:$tag"; done
if docker image inspect "szzsbj-backend:$2-api" >/dev/null 2>&1; then exit 1; fi
dc(){ docker compose -p "$P" --env-file /dev/null -f "$mode.json" "$@"; }
chmod 644 infra/deploy/rehearsal/probe.py
python3 infra/deploy/rehearsal/model.py old "$1"
python3 infra/deploy/rehearsal/model.py split "$2"
mode=old
dc up -d --pull never --no-build --wait --wait-timeout 145 >old-up.log 2>&1
for i in {1..30}; do
    if [[ $(dc exec -T cache redis-cli -n 3 get beats) -ge 2 ]]; then break; fi
    sleep 2
done
test "$(dc exec -T cache redis-cli -n 3 get beats)" -ge 2
mode=old
dc exec -T cache redis-cli -n 3 get beats
dc stop celery-beat integration-sync >stop.log 2>&1
dc exec -T api python -c 'from probe import work;work.apply_async(args=("legacy",0),queue="integration-sync",routing_key="integration-sync")'
test "$(dc exec -T cache redis-cli llen integration-sync)" = 1
mode=split
dc up -d --no-build --pull never --wait --wait-timeout 180 integration-sync sync-lingxing sync-walmart integration-sync-control celery-worker >workers.log 2>&1 || { tail workers.log; exit 1; }
test "$(dc exec -T cache redis-cli -n 3 get legacy:finished)" = 1
dc up -d --no-build --pull never --wait --wait-timeout 150 api celery-beat >api.log 2>&1 || { tail api.log; exit 1; }
dc ps --format '{{.Service}} {{.Status}}'
dc exec -T cache redis-cli -n 3 mget beats legacy:node legacy:finished
free -m
python3 -B infra/deploy/rehearsal/preflight.py | tee preflight.log
python3 -B infra/deploy/rehearsal/exercise.py | tee exercise.log
python3 -B infra/deploy/rehearsal/independent.py | tee independent.log
test -f pins.json
grep -q 'PASS: worker cutover' independent.log
dc exec -T cache redis-cli -n 3 mget long:finished queued:finished independent:finished waiting:finished retry:finished legacy:finished beats
for q in sync-walmart sync-lingxing integration-sync; do test "$(dc exec -T cache redis-cli llen "$q")" = 0; done
dc stop celery-beat sync-walmart sync-lingxing >rollback.log 2>&1
dc rm -f sync-walmart sync-lingxing >>rollback.log 2>&1
mode=old
dc up -d --pull never --no-build --wait --wait-timeout 165 >rollback-up.log 2>&1 || { tail rollback-up.log; exit 1; }
dc ps --format '{{.Service}} {{.Status}}'
before=$(dc exec -T cache redis-cli -n 3 get beats)
dc exec -T api python -c 'from probe import work;work.apply_async(args=("afterrollback",0),queue="integration-sync",routing_key="integration-sync")'
sleep 12
test "$(dc exec -T cache redis-cli -n 3 get afterrollback:finished)" = 1
after=$(dc exec -T cache redis-cli -n 3 get beats)
test "$after" -ge "$((before+2))"
echo "ROLLBACK_PASS $before $after"
dc down --volumes
docker image rm "szzsbj-backend:$2-api"
