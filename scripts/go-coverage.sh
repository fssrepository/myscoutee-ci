#!/usr/bin/env bash
# Run from a Go module root using the caller's workspace and default build tags.
set -euo pipefail
tool="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/go-coverage.go"
out=build/sonar
mkdir -p "$out"
# Match Registry's release tests. Concurrent instrumented SQLite migrations
# can exceed the production startup deadline on a cold runner.
if [[ "$(go list -m -f '{{.Path}}')" == github.com/fssrepository/myscoutee-registry ]]; then
    export GOFLAGS="${GOFLAGS:-} -p=1"
fi
rm -f -- "$out/branches.xml" "$out/coverage.out"

# Keep one native Test event stream. A package block is covered if any test
# binary in the module exercised it.
if ! go test -mod=readonly -count=1 -covermode=set -coverpkg=./... \
    -coverprofile="$out/coverage.all" -json ./... >"$out/tests.json"; then
    cat "$out/tests.json" >&2
    exit 1
fi
awk 'NR == 1 {print "mode: set"; next}
     {key = $1 " " $2; hit[key] = hit[key] || $3}
     END {for (key in hit) print key, hit[key]}' "$out/coverage.all" >"$out/coverage.out"
go run "$tool"
go tool cover -func="$out/coverage.out" | tail -1
