#!/usr/bin/env bash
# Print the build version for a git ref (default HEAD), or just the short sha with --sha.
# See SPEC §13 "Version string". No -dirty suffix: deploys export a commit.
set -euo pipefail

want_sha=0
if [[ "${1:-}" == "--sha" ]]; then
  want_sha=1
  shift
fi
ref="${1:-HEAD}"

sha="$(git rev-parse --short "${ref}^{commit}")"  # peel annotated tags to the commit
if [[ "$want_sha" -eq 1 ]]; then
  echo "$sha"
  exit 0
fi

if tag="$(git describe --tags --exact-match --match 'v*' "$ref" 2>/dev/null)"; then
  echo "$tag"
elif tag="$(git describe --tags --abbrev=0 --match 'v*' "$ref" 2>/dev/null)"; then
  echo "${tag}-${sha}"
else
  echo "v0.0.0-${sha}"
fi
