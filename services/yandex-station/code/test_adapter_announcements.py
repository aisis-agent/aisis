"""Exercise the actual authenticated Adapter handlers without runtime startup."""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import announcement_cache
from adapter import Adapter


class AdapterAnnouncementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        self.folder_patch = patch.object(announcement_cache, "DEFAULT_FOLDER", self.path)
        self.folder_patch.start()
        self.addCleanup(self.folder_patch.stop)
        self.adapter = Adapter.__new__(Adapter)
        self.adapter.env = {"AISIS_ADAPTER_TOKEN": "test-only-token"}
        self.adapter.tts_limit = asyncio.Semaphore(1)
        self.adapter.fish_key = Mock(return_value="test-only-key")
        self.adapter._fish_audio = AsyncMock(side_effect=AssertionError("unexpected synthesis"))
        self.adapter._alice_audio = AsyncMock(side_effect=AssertionError("unexpected synthesis"))
        app = web.Application()
        app.router.add_post("/v1/audio/speech", self.adapter.speech)
        app.router.add_get("/v1/remote-announcements/status", self.adapter.announcement_status)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer test-only-token"}

    async def test_valid_marker_returns_cached_opus_without_any_synthesis(self):
        key = "a" * 64
        audio = b"OggS" + b"\x00" * 24 + b"OpusHead" + b"cached"
        (self.path / (key + ".ogg")).write_bytes(audio)
        (self.path / (key + ".json")).write_text(json.dumps({
            "voice": announcement_cache.VOICE_ID, "duration": 0.5,
            "sha256": hashlib.sha256(audio).hexdigest()}))
        response = await self.client.post("/v1/audio/speech", headers=self.headers,
            json={"input": announcement_cache.PREFIX + key + "]"})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "audio/ogg")
        self.assertEqual(await response.read(), audio)
        self.adapter._fish_audio.assert_not_awaited()
        self.adapter._alice_audio.assert_not_awaited()

    async def test_missing_and_malformed_markers_never_fall_back(self):
        for marker in ["[ha-remote:../../secret]", "[ha-remote:" + "b" * 64 + "]"]:
            with self.subTest(marker=marker):
                response = await self.client.post("/v1/audio/speech", headers=self.headers,
                    json={"input": marker})
                self.assertEqual(response.status, 503)
                await response.read()
        self.adapter._fish_audio.assert_not_awaited()
        self.adapter._alice_audio.assert_not_awaited()

    async def test_speech_and_status_keep_authorization(self):
        speech = await self.client.post("/v1/audio/speech", json={"input": "[ha-remote:bad]"})
        status = await self.client.get("/v1/remote-announcements/status")
        self.assertEqual(speech.status, 401)
        self.assertEqual(status.status, 401)
        await speech.read()
        await status.read()

    async def test_malformed_manifest_is_not_ready_instead_of_http_500(self):
        (self.path / "manifest.json").write_text(json.dumps({
            "voice_id": announcement_cache.VOICE_ID, "clips": sorted(announcement_cache.TARGETS)}))
        response = await self.client.get("/v1/remote-announcements/status", headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertFalse((await response.json())["ready"])


if __name__ == "__main__":
    unittest.main()
