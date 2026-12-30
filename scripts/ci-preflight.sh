#!/usr/bin/env bash
# Shared, non-destructive checks for local AI development and GitHub Actions.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-all}"
cd "$ROOT"

rules() {
  python3 -B scripts/check_walmart_v3.py
  echo "[preflight] rule pack and diff whitespace"
  git diff --check
  git diff --cached --check
  bash scripts/check-rule-pack.sh
  if grep -E 'INSTALL_SSH_CLIENT|openssh-client' backend/Dockerfile.runtime backend/Dockerfile infra/deploy/build-images.sh; then
    echo "Business image must not install an SSH client" >&2
    return 1
  fi
  if grep -Ein 'token[-_ ]broker|walmart-broker-stage|test_walmart_scf_token_bundle' .github/workflows/*.yml; then
    echo "Retired Walmart token broker must not be built, tested or uploaded" >&2
    return 1
  fi
  python3 -B scripts/test_walmart_policy_stage.py
  for script in frontend/build.sh infra/deploy/*.sh; do bash -n "$script"; done
  bash infra/deploy/test-production-policy.sh
  bash infra/deploy/test-frontend-publish.sh
  python3 -B infra/deploy/test_frontend_release.py
  python3 -B infra/deploy/test_backup_scope.py
  python3 -B infra/deploy/test_queue_coverage.py
  bash -n infra/deploy/release-control
  python3 -B infra/deploy/test_release.py
  python3 -B infra/deploy/test_release_switch.py
}
backend() {
  echo "[preflight] backend"
  cd "$ROOT/backend"
  uv sync --frozen
  uv run ruff format --check .
  uv run ruff check .
  uv run pytest
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    uv run python scripts/wfs_isolated_ci.py
  fi
  uv run python -c "import app.main"
}
frontend() {
  local suite="${1:-all}"
  echo "[preflight] frontend $suite"
  cd "$ROOT/frontend"
  test -f package-lock.json || { echo "Missing frontend/package-lock.json" >&2; exit 1; }
  npm ci
  if [[ "$suite" == all || "$suite" == static ]]; then
    npm run lint --if-present
    npm run typecheck --if-present
  fi
  if [[ "$suite" == all || "$suite" == unit ]]; then
    npm run test --if-present -- --run
  fi
  if [[ "$suite" == all || "$suite" == static ]]; then
    npm run build --if-present
  fi
  [[ "$suite" == all || "$suite" == e2e ]] || return 0
  if node -e "const p=require('./package.json'); process.exit(p.scripts && p.scripts['test:e2e'] ? 0 : 1)"; then
    if [[ "${CI:-}" == "true" ]]; then
      npx playwright install --with-deps chromium
    else
      npx playwright install
    fi
    if [[ -n "${E2E_PART:-}" ]]; then
      [[ "$E2E_PART" =~ ^[123]$ ]] || exit 2
      mkdir -p ../reports
      if [[ "$E2E_PART" == 1 ]]; then
        SHARD_REPORT=../reports/all.json npm run test:e2e -- --list --reporter=../scripts/shard-report.cjs
      fi
      SHARD_REPORT="../reports/$E2E_PART.json" npm run test:e2e -- --fully-parallel --shard="$E2E_PART/3" --reporter=list,../scripts/shard-report.cjs
    else
      npm run test:e2e
    fi
  fi
}
case "$MODE" in
  rules) rules ;;
  backend) backend ;;
  frontend) frontend ;;
  frontend-static|frontend-unit|frontend-e2e) frontend "${MODE#frontend-}" ;;
  all)
    rules
    [[ ! -f backend/pyproject.toml ]] || backend
    [[ ! -f frontend/package.json ]] || frontend
    ;;
  *) echo "Usage: bash scripts/ci-preflight.sh [rules|backend|frontend|frontend-static|frontend-unit|frontend-e2e|all]" >&2; exit 2 ;;
esac
echo "[preflight] PASS: $MODE"
