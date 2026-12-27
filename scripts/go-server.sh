#!/usr/bin/env bash
# Share one native build between standalone servers and embedded applications.
set -euo pipefail
coverage=false
if [[ "${1:-}" == --coverage ]]; then
    coverage=true
    shift
fi
scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
module="$(realpath "${1:?Go application module}")"
version="$(sed -nE 's|^\s*github.com/fssrepository/myscoutee-base/server/go v([0-9]+\.[0-9]+\.[0-9]+)-go$|\1|p' "$module/go.mod")"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
work="$(realpath "$(mktemp -d)")"
trap 'rm -rf -- "$work"' EXIT
if [[ -n "${2:-}" ]]; then
    base="$(realpath "$2")"
else
    # The standalone GitLab source checkout has no embedded Base dependency.
    git -c credential.helper= clone --quiet --sparse --depth=1 --branch "v$version" \
        -- https://github.com/fssrepository/myscoutee-base.git "$work/checkout"
    git -C "$work/checkout" sparse-checkout set server/go
    base="$work/checkout/server/go"
fi
test "$(git -C "$base" rev-parse HEAD)" = "$(git -C "$base" rev-parse "refs/tags/v$version^{commit}")"
cd "$module"
# Go records replacement paths in the executable even with -trimpath.
# Resolve Base relative to a private workspace in every checkout layout.
export GOWORK="$work/go.work" CGO_ENABLED=0 GOOS=linux GOARCH=amd64
ln -s "$base" "$work/base"
(cd "$work" && go work init "$module")
go work edit -replace=github.com/fssrepository/myscoutee-base/server/go=./base
if [[ "$coverage" == true ]]; then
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
mkdir -p build/libs
go build -mod=readonly -trimpath -buildvcs=false -o build/libs/server .
