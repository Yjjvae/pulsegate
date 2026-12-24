#!/usr/bin/env bash
# Only skip builds when the entire change is known to be documentation.
set -euo pipefail

full() {
  echo "docs_only=false"
  exit 0
}

case "${GITHUB_EVENT_NAME:-}" in
  pull_request) range="${BASE_SHA:?}...${HEAD_SHA:?}" ;;
  push) range="${BEFORE_SHA:?}..${GITHUB_SHA:?}" ;;
  *) full ;;
esac

paths=$(mktemp)
trap 'rm -f "$paths"' EXIT
# Include both sides of renames and avoid line-based parsing of filenames.
git diff --no-renames --name-only -z "$range" -- >"$paths" || full
[[ -s "$paths" ]] || full
while IFS= read -r -d '' path; do
  case "$path" in
    docs/*.md|benchmarks/README.md|tests/fuzz/README.md|.github/pull_request_template.md|deploy/compose/README.md|deploy/monitoring/README.md) ;;
    */*) full ;;
    *.md) ;;
    *) full ;;
  esac
done <"$paths"

echo "docs_only=true"
git diff --check "$range" -- >&2
