#!/usr/bin/env bash
# Exercise the real publisher with a deterministic, local build fixture.
set -euo pipefail
script=$(cd "$(dirname "$0")/../../frontend" && pwd)/build.sh
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp/repo/frontend" "$tmp/bin"
cd "$tmp/repo"
git init -q
git config user.email fixture@localhost
git config user.name Fixture
cp "$script" frontend/
echo dist/ > frontend/.gitignore
echo A > frontend/source
git add frontend
git commit -qm A
printf '#!/bin/sh\necho 24\n' > "$tmp/bin/node"
cat > "$tmp/bin/npm" <<'SH'
#!/bin/sh
set -eu
if [ "$1" = run ]; then
    [ -z "${FAIL_BUILD:-}" ] || exit 1
    mkdir -p dist/assets
    cp source dist/index.html
    echo bundle > dist/assets/app.js
fi
SH
chmod +x "$tmp/bin/"*
export PATH="$tmp/bin:$PATH" FRONTEND_ROOT="$tmp/site"

reject_publish() {
    if bash frontend/build.sh publish; then echo "Invalid release was activated" >&2; exit 1; fi
    test "$(readlink "$FRONTEND_ROOT/current")" = "$original"
}
bash frontend/build.sh
bash frontend/build.sh publish
original=$(readlink "$FRONTEND_ROOT/current")
[[ $original == *-"$(git rev-parse HEAD)" ]]
echo B > frontend/source
git commit -qam B
reject_publish
bash frontend/build.sh build
echo extra > frontend/dist/extra
reject_publish
rm frontend/dist/extra
echo edited > frontend/dist/assets/app.js
reject_publish
rm frontend/dist/assets/app.js
reject_publish
bash frontend/build.sh deploy
original=$(readlink "$FRONTEND_ROOT/current")
[[ $original == *-"$(git rev-parse HEAD)" ]]
test "$(cat "$FRONTEND_ROOT/current/index.html")" = B
if FAIL_BUILD=1 bash frontend/build.sh build; then exit 1; fi
reject_publish
echo "PASS frontend release provenance"
