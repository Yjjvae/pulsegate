#!/usr/bin/env bash
set -euo pipefail

script=$(realpath "$(dirname "$0")/ci-scope.sh")
repo=$(mktemp -d)
trap 'rm -rf "$repo"' EXIT
cd "$repo"
git init -q
git config user.name 'CI test'
git config user.email 'ci@example.invalid'

commit() {
  git add -A
  git -c commit.gpgsign=false commit -qm test
  git rev-parse HEAD
}

expect() {
  local expected=$1
  shift
  local result
  result=$(env "$@" bash "$script")
  if [[ "$result" != "docs_only=$expected" ]]; then
    echo "Expected docs_only=$expected, got $result for $*" >&2
    exit 1
  fi
}

mkdir -p docs tests
echo code > source.cpp
echo old > README.md
base=$(commit)
echo new > README.md
echo example > "docs/with spaces.md"
docs=$(commit)
expect true GITHUB_EVENT_NAME=pull_request BASE_SHA="$base" HEAD_SHA="$docs"
expect true GITHUB_EVENT_NAME=push BEFORE_SHA="$base" GITHUB_SHA="$docs"
expect false GITHUB_EVENT_NAME=schedule
expect false GITHUB_EVENT_NAME=workflow_dispatch
expect false GITHUB_EVENT_NAME=push BEFORE_SHA="$base" GITHUB_SHA="$base"

mv source.cpp docs/source.md
renamed=$(commit)
expect false GITHUB_EVENT_NAME=push BEFORE_SHA="$docs" GITHUB_SHA="$renamed"
echo more >> README.md
latest=$(commit)
# The last commit alone is documentation, but the PR also removed source.cpp.
expect false GITHUB_EVENT_NAME=pull_request BASE_SHA="$base" HEAD_SHA="$latest"
echo fixture > tests/input.md
fixture=$(commit)
expect false GITHUB_EVENT_NAME=push BEFORE_SHA="$latest" GITHUB_SHA="$fixture"
echo 'trailing space ' >> README.md
bad=$(commit)
if GITHUB_EVENT_NAME=push BEFORE_SHA="$fixture" GITHUB_SHA="$bad" bash "$script" >result 2>diagnostics; then
  exit 1
fi
grep -q README.md diagnostics
# Do not include the captured test output in the next temporary commit.
rm -- result diagnostics

# Deployment guides are known documentation; other deploy paths remain full CI.
mkdir -p deploy/compose deploy/monitoring
echo guide > deploy/compose/README.md
compose_docs=$(commit)
expect true GITHUB_EVENT_NAME=push BEFORE_SHA="$bad" GITHUB_SHA="$compose_docs"
expect true GITHUB_EVENT_NAME=pull_request BASE_SHA="$bad" HEAD_SHA="$compose_docs"
echo guide > deploy/monitoring/README.md
monitoring_docs=$(commit)
expect true GITHUB_EVENT_NAME=push BEFORE_SHA="$compose_docs" GITHUB_SHA="$monitoring_docs"
expect true GITHUB_EVENT_NAME=pull_request BASE_SHA="$compose_docs" HEAD_SHA="$monitoring_docs"
expect true GITHUB_EVENT_NAME=push BEFORE_SHA="$bad" GITHUB_SHA="$monitoring_docs"
expect true GITHUB_EVENT_NAME=pull_request BASE_SHA="$bad" HEAD_SHA="$monitoring_docs"
echo guide > docs/deployment.md
combined_docs=$(commit)
expect true GITHUB_EVENT_NAME=push BEFORE_SHA="$bad" GITHUB_SHA="$combined_docs"
expect true GITHUB_EVENT_NAME=pull_request BASE_SHA="$bad" HEAD_SHA="$combined_docs"

echo config > deploy/monitoring/compose.yaml
config=$(commit)
expect false GITHUB_EVENT_NAME=push BEFORE_SHA="$combined_docs" GITHUB_SHA="$config"
expect false GITHUB_EVENT_NAME=pull_request BASE_SHA="$bad" HEAD_SHA="$config"
echo script > deploy/compose/activate
script_change=$(commit)
expect false GITHUB_EVENT_NAME=push BEFORE_SHA="$config" GITHUB_SHA="$script_change"
expect false GITHUB_EVENT_NAME=pull_request BASE_SHA="$config" HEAD_SHA="$script_change"
echo notes > deploy/compose/notes.md
other_docs=$(commit)
expect false GITHUB_EVENT_NAME=push BEFORE_SHA="$script_change" GITHUB_SHA="$other_docs"
expect false GITHUB_EVENT_NAME=pull_request BASE_SHA="$script_change" HEAD_SHA="$other_docs"
