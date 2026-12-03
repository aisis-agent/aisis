"""The AISIS fast path accepts only prepared fixed announcements."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load_module():
    paths = [Path(__file__).resolve().parent / "announcement_cache.py",
        ROOT / "announcement_cache.py", ROOT / "services/yandex-station/code/announcement_cache.py",
        ROOT / "aisis_patch/services/yandex-station/code/announcement_cache.py"]
    path = next((path for path in paths if path.exists()), None)
    if path is None:
        raise AssertionError("AISIS cached speech path is not implemented")
    spec = importlib.util.spec_from_file_location("aisis_announcement_cache", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def populate(module, folder):
    manifest = {"voice_id": module.VOICE_ID, "clips": {}}
    for index, target in enumerate(sorted(module.TARGETS)):
        key = f"{index + 1:064x}"
        audio = b"OggS" + b"\x00" * 24 + b"OpusHead" + target.encode()
        info = {"key": key, "sha256": hashlib.sha256(audio).hexdigest(), "duration": 0.6}
        (folder / (key + ".ogg")).write_bytes(audio)
        (folder / (key + ".json")).write_text(json.dumps({**info, "voice": module.VOICE_ID}))
        manifest["clips"][target] = info
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return manifest


class CacheTests(unittest.TestCase):
    def test_normal_speech_does_not_enter_cache_path(self):
        module = load_module()
        self.assertFalse(module.is_marker("Обычная речь"))
        self.assertTrue(module.is_marker("[ha-remote:bad]"))

    def test_missing_or_malformed_markers_fail_without_tts_fallback(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as folder:
            for text in ["[ha-remote:../../secret]", "[ha-remote:" + "a" * 64 + "]"]:
                with self.subTest(text=text), self.assertRaises(module.CacheNotReady):
                    module.read_clip(text, Path(folder))

    def test_cached_audio_validated_and_returned_without_provider(self):
        module = load_module()
        key = "a" * 64
        audio = b"OggS" + b"\x00" * 24 + b"OpusHead" + b"fixed fixture"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / (key + ".ogg")).write_bytes(audio)
            (path / (key + ".json")).write_text(json.dumps({
                "sha256": hashlib.sha256(audio).hexdigest(), "duration": 0.6,
                "voice": module.VOICE_ID}))
            self.assertEqual(module.read_clip("[ha-remote:" + key + "]", path), audio)
            (path / (key + ".ogg")).write_bytes(audio + b"corrupt")
            with self.assertRaises(module.CacheNotReady):
                module.read_clip("[ha-remote:" + key + "]", path)

    def test_warm_readiness_rechecks_current_files(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            manifest = populate(module, path)
            self.assertTrue(module.status(path)["ready"])
            key = manifest["clips"]["tv"]["key"]
            (path / (key + ".ogg")).unlink()
            self.assertFalse(module.status(path)["ready"])

    def test_malformed_manifests_fail_closed(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            manifest = populate(module, path)
            invalid = [[], {"voice_id": module.VOICE_ID, "clips": sorted(module.TARGETS)}]
            for value in [None, [], "x", {"key": [], "sha256": "a" * 64, "duration": 0.5}]:
                invalid.append({**manifest, "clips": {**manifest["clips"], "tv": value}})
            for duration in [True, "0.5", float("nan"), float("inf"), 0, 3]:
                invalid.append({**manifest, "clips": {**manifest["clips"], "tv": {
                    **manifest["clips"]["tv"], "duration": duration}}})
            for value in invalid:
                with self.subTest(manifest=value):
                    (path / "manifest.json").write_text(json.dumps(value))
                    self.assertFalse(module.status(path)["ready"])

    def test_repeat_import_refreshes_changed_checksum_for_same_key(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            manifest = populate(module, path)
            self.assertTrue(module.status(path)["ready"])
            info = manifest["clips"]["tv"]
            changed = b"OggS" + b"\x00" * 24 + b"OpusHead" + b"replacement"
            info["sha256"] = hashlib.sha256(changed).hexdigest()
            responses = [io.BytesIO(json.dumps(manifest).encode()), io.BytesIO(changed)]
            with patch.object(module, "urlopen", side_effect=responses) as fetch:
                self.assertTrue(module.install("http://ha.example", path)["ready"])
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual((path / (info["key"] + ".ogg")).read_bytes(), changed)

    def test_atomic_writes_have_independent_temporary_files(self):
        module = load_module()
        barrier = threading.Barrier(2)
        original = Path.replace

        def synchronized_replace(source, destination):
            barrier.wait(timeout=3)
            return original(source, destination)

        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "clip.ogg"
            with patch.object(Path, "replace", synchronized_replace), ThreadPoolExecutor(2) as workers:
                writes = [workers.submit(module.atomic_write, target, content) for content in (b"one", b"two")]
                for result in writes:
                    result.result(timeout=4)
            self.assertIn(target.read_bytes(), (b"one", b"two"))
            self.assertEqual(list(Path(folder).iterdir()), [target])


if __name__ == "__main__":
    unittest.main()
