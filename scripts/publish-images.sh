#!/usr/bin/env bash
set -euo pipefail
# GHCR can report an unknown blob immediately after accepting layers.
# Retry the same local images only for that registry response.
# A multi-layer push can still be uploading its last blob on the third attempt.
# Give GHCR time to index it before committing the manifest again.
max_attempts=6
for ((attempt=1; attempt<=max_attempts; attempt++)); do
  if bash "$PACKAGING/release/build/publish-images.sh" \
      2>&1 | tee "$RUNNER_TEMP/partial-publish.log"; then
    break
  fi
  ((attempt < max_attempts)) && grep -Fxq 'unknown blob' "$RUNNER_TEMP/partial-publish.log" || exit 1
  sleep "$((attempt * 10))"
done
