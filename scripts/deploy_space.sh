#!/usr/bin/env bash
# Export a clean tree of a commit/tag and force-push it to the private HF Docker Space.
# See SPEC §13 "Deploy". Usage: [TAG=<tag>] scripts/deploy_space.sh [--dry-run]
#   --dry-run (or DRY_RUN=1): build the export only (no network, no token), print and keep its path.
# HF_SPACE_ID comes from the environment, else the local env file (parsed by scripts/smoke.py).
# The token never appears in argv, output or the throwaway repo's .git/config.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${CALLINTELLIGENCE_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
PY="${DEPLOY_PYTHON:-$ROOT/.venv/bin/python}"
[[ -x "$PY" ]] || PY="$(command -v python3)"

dry_run="${DRY_RUN:-0}"
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry_run=1 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

# data/samples is not exported: HF rejects binaries in a plain git push (ADR-009)
ALLOW=(src app.py pyproject.toml requirements.lock README.md LICENSE Dockerfile .dockerignore)

cd "$ROOT"
ref="${TAG:-HEAD}"
git rev-parse --verify --quiet "${ref}^{commit}" >/dev/null || { echo "unknown ref: $ref" >&2; exit 2; }

export_dir="$(mktemp -d "${TMPDIR:-/tmp}/callintelligence-space.XXXXXX")"
cleanup() { [[ "$dry_run" == "1" ]] || rm -rf "$export_dir"; }
trap cleanup EXIT

version="$("$SCRIPT_DIR/version.sh" "$ref")"
sha="$("$SCRIPT_DIR/version.sh" --sha "$ref")"

# 1. export only the allowlisted paths that exist at this ref
present=()
for p in "${ALLOW[@]}"; do
  if git cat-file -e "${ref}:${p}" 2>/dev/null; then present+=("$p"); else echo "skip (absent at $ref): $p" >&2; fi
done
git archive "$ref" -- "${present[@]}" | tar -x -C "$export_dir"
printf 'APP_VERSION=%s\nGIT_SHA=%s\n' "$version" "$sha" > "$export_dir/BUILD_INFO"
if [[ -f docs/progress/progress.json ]]; then
  # P11/SPEC 21.4: the deploy copy is untracked, so scan it explicitly before it ships
  if ! "$PY" "$SCRIPT_DIR/public_check.py" --files docs/progress/progress.json; then
    echo "public-check failed on docs/progress/progress.json; not deploying" >&2
    exit 1
  fi
  mkdir -p "$export_dir/docs/progress"
  cp docs/progress/progress.json "$export_dir/docs/progress/progress.json"
fi

# 2. Space front matter on the exported README
if [[ -f "$export_dir/README.md" ]]; then
  { printf -- '---\ntitle: CallIntelligence\nsdk: docker\napp_port: 7860\n---\n'; cat "$export_dir/README.md"; } \
    > "$export_dir/README.md.new"
  mv "$export_dir/README.md.new" "$export_dir/README.md"
fi

if [[ "$dry_run" == "1" ]]; then
  echo "dry run: version $version, export dir:"
  echo "$export_dir"
  exit 0
fi

# Reminder only: this script never reads, checks or prints any secret value.
cat >&2 <<'MSG'
REMINDER: from v0.6.0 the Space needs the SESSION_ID_SALT secret (at least 32 random characters,
set once in the Space settings and kept stable) or the app will not start. Set it before this push.
MSG

# 3. confirm the Space is private (creating it if needed), then force-push a throwaway repo
rc=0
prepared="$("$PY" "$SCRIPT_DIR/smoke.py" --prepare-deploy)" || rc=$?
if [[ "$rc" -ne 0 ]]; then exit "$rc"; fi
space_id="$(sed -n 1p <<<"$prepared")"
auth_header="$(sed -n 2p <<<"$prepared")"
url="$(sed -n 3p <<<"$prepared")"

cd "$export_dir"
git init -q -b main
git -c user.name=deploy -c user.email=deploy@localhost -c commit.gpgsign=false \
  add -A
git -c user.name=deploy -c user.email=deploy@localhost -c commit.gpgsign=false \
  commit -q -m "deploy $version"
GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 \
  GIT_CONFIG_KEY_0="http.https://huggingface.co/.extraHeader" GIT_CONFIG_VALUE_0="$auth_header" \
  git -c credential.helper= push --force --quiet "https://huggingface.co/spaces/${space_id}" HEAD:main

echo "deployed $version"
echo "space: $url"
