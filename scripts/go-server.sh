#!/usr/bin/env bash
# Share one native build between standalone servers and embedded applications.
set -euo pipefail
module="$(realpath "${1:?Go application module}")"
base="$(realpath "${2:?Base Go module}")"
version="$(sed -nE 's|^\s*github.com/fssrepository/myscoutee-base/server/go v([0-9]+\.[0-9]+\.[0-9]+)-go$|\1|p' "$module/go.mod")"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
test "$(git -C "$base" rev-parse HEAD)" = "$(git -C "$base" rev-parse "refs/tags/v$version^{commit}")"
cd "$module"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
# The module's development replace is relative to the standalone checkout.
# Keep the release checkout clean even when the server is embedded.
cp go.mod go.sum "$work/"
export GOWORK=off CGO_ENABLED=0 GOOS=linux GOARCH=amd64
go mod edit -modfile="$work/go.mod" -replace="github.com/fssrepository/myscoutee-base/server/go=$base"
go test -mod=readonly -modfile="$work/go.mod" -count=1 ./...
mkdir -p build/libs
go build -mod=readonly -modfile="$work/go.mod" -trimpath -buildvcs=false -o build/libs/server .
