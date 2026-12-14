"""Private addresses come from the environment (addresses.env): without them the watchdog skips what it cannot address
instead of probing a made-up host."""
import importlib
import os
import unittest
from unittest import mock

import failover
import speaker_clock


class PrivateAddressTests(unittest.TestCase):
    def tearDown(self):
        importlib.reload(failover)
        importlib.reload(speaker_clock)

    def components(self, env):
        with mock.patch.dict(os.environ, env, clear=True):
            return {comp.name: comp for comp in importlib.reload(failover).COMPONENTS}

    def test_the_kit_probe_targets_the_configured_host_address(self):
        comps = self.components({"AISIS_HOST_ADDR": "192.0.2.10"})
        self.assertTrue(comps["kit"].target.startswith("http://192.0.2.10:18080/get_sync_info"))
        self.assertEqual(comps["kit"].unit, "aisis-station-kit.service")

    def test_without_a_host_address_there_is_no_kit_probe_and_the_rest_stay(self):
        comps = self.components({})
        self.assertNotIn("kit", comps)
        self.assertIn("lan-proxy", comps)
        self.assertIn("adapter", comps)

    def test_the_speaker_clock_adb_target_follows_the_speaker_address(self):
        with mock.patch.dict(os.environ, {"AISIS_SPEAKER_ADDR": "192.0.2.20"}, clear=True):
            self.assertEqual(importlib.reload(speaker_clock).ADB_TARGET, "192.0.2.20:5555")
        with mock.patch.dict(os.environ, {"AISIS_SPEAKER_ADDR": "192.0.2.20", "AISIS_ADB": "192.0.2.21:5556"}, clear=True):
            self.assertEqual(importlib.reload(speaker_clock).ADB_TARGET, "192.0.2.21:5556")

    def test_the_speaker_clock_gives_no_verdict_without_a_speaker(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(speaker_clock.subprocess, "run") as run:
            verdict, detail = importlib.reload(speaker_clock).probe()
        self.assertIsNone(verdict)
        self.assertIn("AISIS_SPEAKER_ADDR", detail)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
