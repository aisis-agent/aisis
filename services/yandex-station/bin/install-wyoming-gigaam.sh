#!/usr/bin/env bash
# Prepare the GigaAM v3 recogniser behind Wyoming (systemd/wyoming-gigaam.service): its own venv with exact pins and the model snapshot
# pinned by commit and checked by hash. Nothing is installed into the service venvs and no service is started or restarted here.
#
#   install-wyoming-gigaam.sh     idempotent; downloads the model only when the pinned snapshot is missing (about 0.9 GB)
#
# Next: scripts/install-systemd-units.sh --no-start, then bin/asr-switch.sh gigaam (starts the unit, flips the gateway), or
# bin/asr-switch.sh whisper to go back.
set -euo pipefail
repo=$(cd "$(dirname "$(readlink -f "$0")")/../../.." && pwd)
reqs="$repo/services/yandex-station/code/requirements-wyoming-gigaam.txt"
venv="${AISIS_GIGAAM_VENV:-$HOME/.local/share/aisis/wyoming-gigaam-venv}"
models="${AISIS_GIGAAM_MODELS:-$HOME/.local/share/aisis/models/gigaam}"
repo_id="istupakov/gigaam-v3-onnx"
revision="322c3b29492673eb7d0b434bfa9dfb8653e34d02"
ctc_sha256="1fb978d4f41e1334003fae9d29f2d9844d4132315a90553a4b986839051ba9d3"
[[ -f "$reqs" ]] || { echo "missing $reqs" >&2; exit 1; }
command -v uv >/dev/null || { echo "uv is required" >&2; exit 1; }
install -d -m700 "$(dirname "$venv")" "$models"
[[ -x "$venv/bin/python" ]] || uv venv "$venv" --python 3.12
nice -n 19 uv pip install --python "$venv/bin/python" -r "$reqs"
# Download exactly the files the CTC model needs at the pinned commit, then point refs/main at it: the service runs offline and
# onnx-asr resolves the snapshot through refs/main.
REPO_ID="$repo_id" REVISION="$revision" MODELS="$models" "$venv/bin/python" - <<'PY'
import os
from pathlib import Path
from huggingface_hub import snapshot_download
cache = Path(os.environ["MODELS"])
revision = os.environ["REVISION"]
path = snapshot_download(os.environ["REPO_ID"], revision=revision, cache_dir=str(cache),
                         allow_patterns=["config.json", "v3_ctc.onnx", "v3_vocab.txt"])
refs = cache / ("models--" + os.environ["REPO_ID"].replace("/", "--")) / "refs"
refs.mkdir(parents=True, exist_ok=True)
(refs / "main").write_text(revision)
print("model snapshot:", Path(path).name)
PY
actual=$(sha256sum "$models/models--${repo_id//\//--}/snapshots/$revision/v3_ctc.onnx" | cut -d' ' -f1)
[[ "$actual" == "$ctc_sha256" ]] || { echo "v3_ctc.onnx hash mismatch: $actual" >&2; exit 1; }
echo "GigaAM v3 CTC ready: $venv, model $revision (sha256 verified)."
