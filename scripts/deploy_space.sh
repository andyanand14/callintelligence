#!/usr/bin/env bash
# Export a clean tree of a commit/tag and ship it to the private HF Docker Space as ONE
# HfApi.upload_folder(..., delete_patterns="*") commit (the Space becomes an exact copy).
# See SPEC §13 "Deploy". Usage: [TAG=<tag>] scripts/deploy_space.sh [--dry-run]
#   --dry-run (or DRY_RUN=1): build the export only (no network, no token), print and keep its path.
# HF_SPACE_ID comes from the environment, else the local env file (parsed by scripts/smoke.py).
# The token comes from huggingface_hub (get_token) inside smoke.py; it never appears in argv or output.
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

# data/samples/*.mp3 are added below: upload_folder (Xet) takes binaries, a plain git remote push does not
# (ADR-009 addendum, SPEC §13 Deploy). Nothing else under data/ is exported.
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
samples=()
while IFS= read -r f; do [[ "$f" == data/samples/*.mp3 ]] && samples+=("$f"); done \
  < <(git ls-tree -r --name-only "$ref" -- data/samples)
if [[ ${#samples[@]} -gt 0 ]]; then
  git archive "$ref" -- "${samples[@]}" | tar -x -C "$export_dir"
else
  echo "skip (absent at $ref): data/samples/*.mp3" >&2
fi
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

# Reminder only: a marker file under the git-ignored .queue/ stores a short checksum of the reminder
# text, so it prints again whenever the text (e.g. the variable list) changes, or the marker is
# deleted. The checksum covers fixed text only; this script never reads, checks or prints a secret.
salt_marker="$ROOT/.queue/salt-reminder-shown"
read -r -d '' reminder <<'MSG' || true
REMINDER: the Space needs the SESSION_ID_SALT secret (at least 32 random characters, set once in
the Space settings and kept stable) or the app will not start. Set it before this push.
Also check the Space variables DAILY_CALL_CAP (real-LLM analyses per UTC day, under the provider's
daily limit) and RATE_LIMIT_GLOBAL_PER_MIN (analyses per minute across all visitors); unset, they
default to 100 and 30.
(Shown again only when this text changes; delete .queue/salt-reminder-shown to see it again.)
MSG
reminder_sum="$(printf '%s' "$reminder" | cksum | cut -d' ' -f1)"
if [[ ! -e "$salt_marker" || "$(cat "$salt_marker")" != "$reminder_sum" ]]; then
  printf '%s\n' "$reminder" >&2
  mkdir -p "$ROOT/.queue" && printf '%s' "$reminder_sum" > "$salt_marker"
fi

# 3. confirm the Space is private (creating it if needed), then upload the export as one commit
rc=0
url="$("$PY" "$SCRIPT_DIR/smoke.py" --upload-deploy "$export_dir" --message "deploy $version")" || rc=$?
if [[ "$rc" -ne 0 ]]; then exit "$rc"; fi

echo "deployed $version"
echo "space: $url"
