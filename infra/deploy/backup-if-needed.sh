#!/usr/bin/env bash
# Run only in an approved release window. The site hook owns scope, backup and verification.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
status=0
plan=$(python3 -B "$dir/release_tier.py" --backup-gate "$@") || status=$?
printf '%s\n' "$plan"
case "$status" in
    0) echo 'EXTRA_DB_BACKUP=SKIPPED' ;;
    3)
        hook=${DB_BACKUP_HOOK:-}
        if [[ -z "$plan" || "$hook" != /* || ! -f "$hook" || ! -x "$hook" ]]; then
            echo 'Destructive changes require an approved, absolute DB_BACKUP_HOOK' >&2
            exit 1
        fi
        # The hook receives the exact commit pair and reasons on stdin. No database credentials here.
        printf '%s\n' "$plan" | "$hook"
        echo 'EXTRA_DB_BACKUP=VERIFIED'
        ;;
    *) echo 'Release classification incomplete. Stop for review.' >&2; exit "$status" ;;
esac
