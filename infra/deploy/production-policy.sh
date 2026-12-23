#!/usr/bin/env bash
# Run on the production Docker host under the existing, serialized release procedure.
set -euo pipefail
action=${1:?expected preview, apply or verify}
target=${2:?expected approved main commit}
[[ $target =~ ^[0-9a-f]{40}$ ]] || exit 2
: "${POLICY_STAGE:?set installed independent publisher}" "${POLICY_CHECK:?set installed read-only verification entry}"
[[ $POLICY_STAGE == /* && $POLICY_CHECK == /* ]] || exit 2

case "$action" in
    preview) exec "$POLICY_STAGE" preview "$target" ;;
    apply)
        # The existing publisher checks the legacy units and independent owner.
        # Also require a stopped Compose stack on the same rootful Docker daemon.
        running=$(docker --host unix:///var/run/docker.sock ps --quiet \
            --filter label=com.docker.compose.project=szzsbj-production)
        [[ -z $running ]] || { echo 'Production containers still running' >&2; exit 1; }
        exec "$POLICY_STAGE" apply "$target"
        ;;
    verify)
        if [[ $POLICY_STAGE == "$POLICY_CHECK" ]]; then
            exec "$POLICY_CHECK" verify "$target"
        fi
        exec "$POLICY_CHECK" preview
        ;;
    *) exit 2 ;;
esac
