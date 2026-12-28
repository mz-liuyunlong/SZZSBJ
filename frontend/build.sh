#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
root=${FRONTEND_ROOT:-/opt/szzsbj/frontend}
releases="$root/releases"

clean_frontend() {
    if [[ -n $(git status --porcelain -- .) ]]; then
        echo "前端工作区有未提交改动；请先提交再构建" >&2
        exit 1
    fi
}

# The receipt and lock belong to this checkout, outside the published tree.
receipt=$(git rev-parse --path-format=absolute --git-path frontend-build.receipt)
digest() (
    cd -- "$1" || exit 1
    [[ -z $(find . ! -type d ! -type f -print -quit) ]] || exit 1
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum --zero -- | sha256sum | cut -d' ' -f1
)

build() {
    rm -f -- "$receipt"
    local commit hash
    commit=$(git rev-parse HEAD)
    clean_frontend
    [[ $(node -p 'process.versions.node.split(".")[0]') == 24 ]] || {
        echo "需要 Node.js 24" >&2
        exit 1
    }
    # Vite embeds VITE_* in public JS. Keep local preview credentials out.
    if [[ -n ${VITE_PRODUCT_MANAGEMENT_PREVIEW_TOKEN:-} ]] ||
        grep -Eq 'VITE_PRODUCT_MANAGEMENT_PREVIEW_TOKEN' .env{,.local,.production,.production.local} 2>/dev/null; then
        echo "请移除预览 Token 后再构建" >&2
        exit 1
    fi
    npm ci --include=dev
    npm run build
    test -s dist/index.html
    clean_frontend
    [[ $(git rev-parse HEAD) == "$commit" ]] || exit 1
    hash=$(digest dist)
    printf '%s %s\n' "$commit" "$hash" > "$receipt.tmp"
    mv -f -- "$receipt.tmp" "$receipt"
    printf 'FRONTEND_RECEIPT=%s:%s\n' "$commit" "$hash"
}

versions() {
    find "$releases" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' |
        LC_ALL=C grep -E '^[0-9]{23}-[0-9a-f]+$' | LC_ALL=C sort -r
}

activate() {
    test -s "$releases/$1/index.html"
    ln -s "releases/$1" "$root/.next-$$"
    mv -Tf "$root/.next-$$" "$root/current"
    echo "前端版本 $1"
}

publish() {
    test -s dist/index.html
    mkdir -p "$releases"
    local commit expected actual id
    read -r commit expected < "$receipt"
    [[ $commit == "$(git rev-parse HEAD)" ]] || { echo "构建版本与当前提交不一致" >&2; return 1; }
    id="$(date -u +%Y%m%d%H%M%S%N)-$commit"
    temp=$(mktemp -d "$releases/.stage-XXXXXXXX")
    trap 'rm -rf -- "$temp"' EXIT
    cp -R dist/. "$temp/"
    actual=$(digest "$temp")
    [[ $actual == "$expected" ]] || { echo "前端产物与构建记录不一致" >&2; return 1; }
    chmod -R u=rwX,go=rX "$temp"
    mv -T "$temp" "$releases/$id"
    trap - EXIT
    activate "$id"
    mapfile -t list < <(versions)
    for old in "${list[@]:5}"; do
        [[ $old == "$id" ]] || rm -rf -- "$releases/$old"
    done
}

case ${1:-build} in
    build|deploy|publish)
        exec 9>"$receipt.lock"
        flock 9
        case ${1:-build} in
            build) build ;;
            publish) publish ;;
            deploy) build; publish ;;
        esac
        ;;
    versions) readlink "$root/current"; versions ;;
    rollback)
        current=$(basename "$(readlink "$root/current")")
        mapfile -t list < <(versions)
        for id in "${list[@]}"; do
            if [[ $id < $current ]]; then activate "$id"; exit 0; fi
        done
        echo "无更早的前端版本" >&2
        exit 1
        ;;
    *) exit 2 ;;
esac
