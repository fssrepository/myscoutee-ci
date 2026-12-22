#!/usr/bin/env bash
# A release tag starts the owner's workflow. GitLab has already pushed the tag.
set -euo pipefail
repo="${1:?owner/repository}"
version="${2:?release version}"
revision="${3:?source commit}"
action="${4:-wait}"
[[ "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
[[ "$revision" =~ ^[0-9a-f]{40}$ && ( "$action" == push || "$action" == wait ) ]]
tag="v$version"
spec="$(git show "$revision:config/ci/project.json")"
test "$(jq -er .project <<<"$spec")" = "${repo##*/}"
workflow="$(jq -er '
  if .type == "frontend" or (.type == "application" and .frontend == null) then "frontend.yml"
  elif .type == "source" then "server.yml"
  else error("This project delegates its release inputs") end' <<<"$spec")"
git cat-file -e "$revision:.github/workflows/$workflow"
if [[ $action == push ]]; then
  git push "https://github.com/$repo.git" "$revision:refs/tags/$tag"
fi
test "$(gh api "repos/$repo/commits/$tag" --jq .sha)" = "$revision"
for attempt in {1..30}; do
  run=$(gh run list -R "$repo" --workflow "$workflow" --event push --commit "$revision" \
    --json headBranch,databaseId --jq "map(select(.headBranch == \"$tag\"))[0].databaseId // empty")
  if [[ -n "$run" ]]; then
    gh run watch "$run" -R "$repo" --exit-status --interval 15 --compact
    test "$(gh api "repos/$repo/commits/$tag" --jq .sha)" = "$revision"
    gh release view "$tag" -R "$repo" --json url --jq .url
    exit 0
  fi
  sleep 4
done
echo "No $workflow run for $repo at $tag ($revision)" >&2
exit 1
