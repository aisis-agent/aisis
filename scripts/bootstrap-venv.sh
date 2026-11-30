#!/usr/bin/env bash
# Provisions the Python dependencies the repository gates need into <repo>/.venv of THIS checkout (a fresh `rig worktree create`
# has none): CPython 3.12 like CI, the hash-pinned CI set plus the station runtime set. Idempotent: a second run with unchanged
# requirement files does nothing. Run it once per worktree, then use .venv/bin/python for the station tests.
#
#   scripts/bootstrap-venv.sh
set -euo pipefail
repo=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
venv="$repo/.venv"
ci="$repo/scripts/requirements-ci.txt"
runtime="$repo/services/yandex-station/code/requirements.txt"
command -v uv >/dev/null || { echo "bootstrap-venv: uv is required (https://docs.astral.sh/uv/)" >&2; exit 1; }
stamp=$(cat "$ci" "$runtime" | sha256sum | cut -d' ' -f1)
if [ -x "$venv/bin/python" ] && [ "$(cat "$venv/.requirements-stamp" 2>/dev/null)" = "$stamp" ]; then
  echo "ok: $venv is current"
  exit 0
fi
[ -x "$venv/bin/python" ] || uv venv --quiet --python 3.12 "$venv"
uv pip install --quiet --python "$venv/bin/python" --require-hashes -r "$ci"
uv pip install --quiet --python "$venv/bin/python" -r "$runtime"
printf '%s\n' "$stamp" > "$venv/.requirements-stamp"
echo "installed: $venv"
