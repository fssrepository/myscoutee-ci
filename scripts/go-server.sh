#!/usr/bin/env bash
# Share one native build between standalone servers and embedded applications.
set -euo pipefail
module="$(realpath "${1:?Go application module}")"
base="$(realpath "${2:?Base Go module}")"
version="$(sed -nE 's|^\s*github.com/fssrepository/myscoutee-base/server/go v([0-9]+\.[0-9]+\.[0-9]+)-go$|\1|p' "$module/go.mod")"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
test "$(git -C "$base" rev-parse HEAD)" = "$(git -C "$base" rev-parse "refs/tags/v$version^{commit}")"
cd "$module"
work="$(realpath "$(mktemp -d)")"
trap 'rm -rf -- "$work"' EXIT
# Go records replacement paths in the executable even with -trimpath.
# Resolve Base relative to a private workspace in every checkout layout.
export GOWORK="$work/go.work" CGO_ENABLED=0 GOOS=linux GOARCH=amd64
ln -s "$base" "$work/base"
(cd "$work" && go work init "$module")
go work edit -replace=github.com/fssrepository/myscoutee-base/server/go=./base
go test -mod=readonly -count=1 ./...
mkdir -p build/libs
go build -mod=readonly -trimpath -buildvcs=false -o build/libs/server .
