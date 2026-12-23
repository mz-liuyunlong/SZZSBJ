#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../../backend"
: "${IMAGE_TAG:?set release tag}"

# Only dependency inputs enter the environment build context.
ssh_client=${INSTALL_SSH_CLIENT:-0}
[[ $ssh_client == 0 || $ssh_client == 1 ]] || { echo "INSTALL_SSH_CLIENT must be 0 or 1" >&2; exit 2; }
runtime_tag=$({ sha256sum Dockerfile.runtime pyproject.toml uv.lock; echo "ssh=$ssh_client"; } | sha256sum | cut -d' ' -f1)
runtime="szzsbj-runtime:$runtime_tag"
context=$(mktemp -d)
trap 'rm -rf -- "$context"' EXIT
if ! docker image inspect "$runtime" >/dev/null 2>&1; then
    cp -- Dockerfile.runtime pyproject.toml uv.lock "$context/"
    docker build --build-arg "INSTALL_SSH_CLIENT=$ssh_client" -f "$context/Dockerfile.runtime" -t "$runtime" "$context"
fi
# Stage only executable modules, migration scripts and the three runtime data assets.
code="$context/code"
mkdir -p "$code"
find app alembic -type f -name '*.py' -exec cp --parents -t "$code" {} +
cp --parents -t "$code" Dockerfile alembic.ini scripts/{__init__,import_after_sales_refund_items}.py \
    app/integrations/lingxing/data/official_verified_interfaces.csv \
    app/integrations/walmart/public_catalog_coverage.csv app/modules/new_products/v6_sql_attestations.json
# The non-root image user must be able to read COPY inputs even under umask 077.
# Only normalize the allowlisted snapshot inside the private temporary directory.
chmod -R a+rX "$code"
docker build --build-arg "RUNTIME_IMAGE=$runtime" -t "szzsbj-backend:$IMAGE_TAG" "$code"
printf 'runtime=%s\ncode=%s\n' "$runtime" "szzsbj-backend:$IMAGE_TAG"
