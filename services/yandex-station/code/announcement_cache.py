"""Prepared Bracho speech on the existing Quasar TTS channel.

Normal speech never enters this path. Missing or invalid cache markers fail closed
instead of being spoken or sent to a synthesis provider.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

VOICE_ID = "5cd1ffa5dbb4419cb5766435139c6d92"
PREFIX = "[ha-remote:"
MARKER = re.compile(r"^\[ha-remote:([0-9a-f]{64})\]$")
KEY = re.compile(r"^[0-9a-f]{64}$")
TARGETS = {"chromecast", "tv", "kodi", "projector", "speaker"}
DEFAULT_FOLDER = Path.home() / ".cache/aisis/remote-announcements"


class CacheNotReady(Exception):
    pass


def is_marker(text: str) -> bool:
    return text.startswith(PREFIX)


def valid_hash(value) -> bool:
    return isinstance(value, str) and KEY.fullmatch(value) is not None


def validate_metadata(info, *, key_required=False):
    if not isinstance(info, dict) or not valid_hash(info.get("sha256")):
        raise ValueError("Invalid clip checksum metadata")
    if key_required and not valid_hash(info.get("key")):
        raise ValueError("Invalid clip key")
    duration = info.get("duration")
    if (type(duration) not in (int, float) or not math.isfinite(duration)
            or not 0 < duration <= 2):
        raise ValueError("Invalid clip duration")
    return info


def manifest_clips(manifest):
    if not isinstance(manifest, dict) or manifest.get("voice_id") != VOICE_ID:
        raise ValueError("Only the configured Bracho voice is supported")
    clips = manifest.get("clips")
    if not isinstance(clips, dict) or set(clips) != TARGETS:
        raise ValueError("Only the configured five announcements are supported")
    for info in clips.values():
        validate_metadata(info, key_required=True)
    if len({info["key"] for info in clips.values()}) != len(TARGETS):
        raise ValueError("Announcement keys must be distinct")
    return clips


def read_clip(text: str, folder: Path | None = None, *, expected_sha=None) -> bytes:
    folder = DEFAULT_FOLDER if folder is None else Path(folder)
    match = MARKER.fullmatch(text)
    if not match:
        raise CacheNotReady("invalid announcement marker")
    key = match.group(1)
    try:
        metadata = validate_metadata(json.loads((folder / (key + ".json")).read_text()))
        path = folder / (key + ".ogg")
        with path.open("rb") as stream:
            audio = stream.read(65537)
        if len(audio) > 65536:
            raise CacheNotReady("announcement exceeds size limit")
        if (metadata["voice"] != VOICE_ID
                or (expected_sha is not None and metadata["sha256"] != expected_sha)
                or hashlib.sha256(audio).hexdigest() != metadata["sha256"]
                or not audio.startswith(b"OggS") or b"OpusHead" not in audio[:256]):
            raise CacheNotReady("announcement cache validation failed")
        return audio
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise CacheNotReady("announcement cache unavailable") from error


def status(folder: Path | None = None) -> dict:
    """Only nonprivate capability metadata for a read-only deployment check."""
    folder = DEFAULT_FOLDER if folder is None else Path(folder)
    try:
        manifest = json.loads((folder / "manifest.json").read_text())
        clips = manifest_clips(manifest)
        for clip in clips.values():
            read_clip(PREFIX + clip["key"] + "]", folder, expected_sha=clip["sha256"])
        return {"installed": True, "ready": True, "voice_id": VOICE_ID,
            "keys": sorted(clip["key"] for clip in clips.values())}
    except (OSError, KeyError, TypeError, ValueError, CacheNotReady):
        return {"installed": True, "ready": False, "voice_id": VOICE_ID, "keys": []}


def atomic_write(path: Path, content: bytes):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".part", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def install(source: str, folder: Path | None = None) -> dict:
    folder = DEFAULT_FOLDER if folder is None else Path(folder)
    parsed = urlsplit(source)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("Use a Home Assistant base URL without credentials or query")
    base = source.rstrip("/")
    with urlopen(base + "/api/remote_announcements/manifest", timeout=10) as response:
        manifest = json.loads(response.read(16384))
    clips = manifest_clips(manifest)
    for info in clips.values():
        key = info["key"]
        try:
            read_clip(PREFIX + key + "]", folder, expected_sha=info["sha256"])
        except CacheNotReady:
            with urlopen(base + "/api/remote_announcements/audio/" + key + ".ogg", timeout=10) as response:
                audio = response.read(65537)
            if len(audio) > 65536 or hashlib.sha256(audio).hexdigest() != info["sha256"]:
                raise ValueError("Clip checksum failed")
            atomic_write(folder / (key + ".ogg"), audio)
            atomic_write(folder / (key + ".json"), json.dumps({**info, "voice": VOICE_ID}).encode())
            read_clip(PREFIX + key + "]", folder, expected_sha=info["sha256"])
    atomic_write(folder / "manifest.json", json.dumps(manifest).encode())
    return status(folder)


def main():
    parser = argparse.ArgumentParser(description="Import prepared HA clips without playback or synthesis")
    parser.add_argument("--source", required=True, help="Reachable Home Assistant base URL")
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    args = parser.parse_args()
    os.umask(0o077)
    fd, log_name = tempfile.mkstemp(prefix="aisis-announcements-import-", suffix=".log")
    os.close(fd)
    started = time.monotonic()
    print(f"Log: {log_name}", flush=True)
    try:
        result = install(args.source, args.folder)
        output = json.dumps(result)
        print(output)
        Path(log_name).write_text(f"{time.time():.3f} Import complete in {time.monotonic()-started:.3f}s\n" + output + "\n")
    except Exception as error:
        output = "Import failed: " + type(error).__name__
        Path(log_name).write_text(f"{time.time():.3f} {output}\n")
        print(output)
        raise SystemExit(1) from None
    finally:
        print(f"Log: {log_name}")


if __name__ == "__main__":
    main()
