#!/usr/bin/env bash
# Offline regression for the extra Docker stop gate around the independent publisher.
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
export POLICY_STAGE="$tmp/publisher" POLICY_CHECK="$tmp/check" PATH="$tmp:$PATH"
cat > "$tmp/docker" <<'SH'
#!/usr/bin/env bash
[[ "$*" == "--host unix:///var/run/docker.sock ps --quiet --filter label=com.docker.compose.project=szzsbj-production" ]] || exit 2
printf '%s' "${RUNNING:-}"
exit "${DOCKER_EXIT:-0}"
SH
printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$*"\n' > "$POLICY_STAGE"
cp "$POLICY_STAGE" "$POLICY_CHECK"
chmod +x "$tmp/docker" "$POLICY_STAGE" "$POLICY_CHECK"
sha=1111111111111111111111111111111111111111
policy() { bash infra/deploy/production-policy.sh "$@"; }
[[ $(policy preview "$sha") == "preview $sha" ]]
[[ $(policy apply "$sha") == "apply $sha" ]]
if RUNNING=abc policy apply "$sha" > "$tmp/output" 2>/dev/null; then exit 1; fi
[[ ! -s $tmp/output ]]
if DOCKER_EXIT=1 policy apply "$sha" > "$tmp/output"; then exit 1; fi
[[ ! -s $tmp/output ]]
[[ $(policy verify "$sha") == preview ]]
[[ $(POLICY_CHECK="$POLICY_STAGE" policy verify "$sha") == "verify $sha" ]]
if policy apply invalid; then exit 1; fi
echo 'PASS production Docker policy stop gate'
