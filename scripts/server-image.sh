#!/usr/bin/env bash
# The owner builds the same native runtime used in the product Compose file.
set -euo pipefail
packaging="$(realpath "${PACKAGING:?Select the pinned packaging checkout}")"
version="${MYSCOUTEE_VERSION:?Select a release version}"
source "$packaging/release/lib/release-config.sh"
source "$packaging/release/lib/release-project.sh"
release_image_compatibility "$PWD"
release_project_load "$PWD/config/packaging" "$(id -u)"
RELEASE_PROJECT_LANGUAGE=go
image="$(release_project_images "$version" | jq -er --arg repo "${GITHUB_REPOSITORY##*/}" '
  select(length == 1) | .[0] | select(.service == "server" and .repository == $repo) | .reference')"
test -x go/build/libs/server
docker build --file docker/native/prod/Dockerfile --tag "$image" \
  --build-arg "MYSCOUTEE_API_UID=$RELEASE_PROJECT_UID" --build-arg "MYSCOUTEE_API_GID=$RELEASE_PROJECT_GID" \
  --label "org.opencontainers.image.source=https://github.com/$GITHUB_REPOSITORY" \
  --label "org.opencontainers.image.revision=${GITHUB_SHA:?Select the tested server revision}" \
  --label io.myscoutee.service=server --label io.myscoutee.server-language=go \
  --label "io.myscoutee.package-version=$version" \
  --label "io.myscoutee.compatible-package-versions=$MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS" \
  go/build/libs
