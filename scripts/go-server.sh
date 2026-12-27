#!/usr/bin/env bash
# Share one native build between standalone servers and embedded applications.
set -euo pipefail
mode=build
if [[ "${1:-}" == --ref || "${1:-}" == --coverage || "${1:-}" == --test ]]; then
    mode="$1"
    shift
fi
scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
module="$(realpath "${1:?Go application module}")"
version="$(sed -nE 's|^\s*github.com/fssrepository/myscoutee-base/server/go v([0-9]+\.[0-9]+\.[0-9]+(-snapshot)?)-go$|\1|p' "$module/go.mod")"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-snapshot)?$ ]]
ref="refs/tags/v$version"
if [[ "$version" == *-snapshot ]]; then
    [[ "${GITHUB_REF_TYPE:-}" != tag && -z "${CI_COMMIT_TAG:-}" ]] || { echo 'Cannot release a Base snapshot' >&2; exit 1; }
    root="$(git -C "$module" rev-parse --show-toplevel)"
    ref="$(jq -er '.base_snapshot | select(test("^[a-f0-9]{40}$"))' "$root/config/ci/project.json")"
fi
if [[ "$mode" == --ref ]]; then printf '%s\n' "$ref"; exit 0; fi
work="$(realpath "$(mktemp -d)")"
trap 'rm -rf -- "$work"' EXIT
if [[ -n "${2:-}" ]]; then
    base="$(realpath "$2")"
else
    # The standalone GitLab source checkout has no embedded Base dependency.
    git init --quiet "$work/checkout"
    git -C "$work/checkout" sparse-checkout set server/go
    git -C "$work/checkout" -c credential.helper= fetch -q --depth=1 \
        https://github.com/fssrepository/myscoutee-base.git "$ref"
    git -C "$work/checkout" checkout -q --detach FETCH_HEAD
    ref=FETCH_HEAD
    base="$work/checkout/server/go"
fi
test "$(git -C "$base" rev-parse HEAD)" = "$(git -C "$base" rev-parse "$ref^{commit}")"
cd "$module"
# Go records replacement paths in the executable even with -trimpath.
# Resolve Base relative to a private workspace in every checkout layout.
export GOWORK="$work/go.work" CGO_ENABLED=0 GOOS=linux GOARCH=amd64
ln -s "$base" "$work/base"
(cd "$work" && go work init "$module")
go work edit -replace=github.com/fssrepository/myscoutee-base/server/go=./base
if [[ "$mode" == --coverage ]]; then
    bash "$scripts/go-coverage.sh"
    exit 0
fi
go test -mod=readonly -count=1 ./...
# Only the standalone server workflow provisions these disposable services.
if [[ -n "${MYSCOUTEE_TEST_MONGO_PORT:-}" || -n "${MYSCOUTEE_TEST_REDIS_PORT:-}" ]]; then
    : "${MYSCOUTEE_TEST_MONGO_PORT:?Missing test MongoDB port}"
    : "${MYSCOUTEE_TEST_REDIS_PORT:?Missing test Redis port}"
    go test -mod=readonly -count=1 -tags=integration ./...
fi
if [[ "$mode" == --test ]]; then exit 0; fi
mkdir -p build/libs
go build -mod=readonly -trimpath -buildvcs=false -o build/libs/server .
