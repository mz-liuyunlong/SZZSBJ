#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
root=${FRONTEND_ROOT:-/opt/szzsbj/frontend}
releases="$root/releases"

build() {
    if [[ -n $(git status --porcelain -- .) ]]; then
        echo "前端工作区有未提交改动；请先提交再构建" >&2
        exit 1
    fi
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

case ${1:-build} in
    build) build ;;
    deploy) build; bash ./build.sh publish ;;
    publish)
        test -s dist/index.html
        mkdir -p "$releases"
        id="$(date -u +%Y%m%d%H%M%S%N)-$(git rev-parse --short HEAD)"
        temp=$(mktemp -d "$releases/.stage-XXXXXXXX")
        cp -R dist/. "$temp/"
        chmod -R u=rwX,go=rX "$temp"
        mv -T "$temp" "$releases/$id"
        activate "$id"
        mapfile -t list < <(versions)
        for old in "${list[@]:5}"; do
            [[ $old == "$id" ]] || rm -rf -- "$releases/$old"
        done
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
