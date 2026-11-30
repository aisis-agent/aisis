"""Spec 140: a voice that matches no enrollment is served with household defaults, so the speaker check is a hint, never a gate (#181)."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import speakerid


class SpeakerModes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "voiceprint.json"
        previous = os.environ.get("AISIS_VOICEPRINT_SETTINGS")
        os.environ["AISIS_VOICEPRINT_SETTINGS"] = str(self.path)
        self.addCleanup(lambda: os.environ.pop("AISIS_VOICEPRINT_SETTINGS", None) if previous is None
                        else os.environ.__setitem__("AISIS_VOICEPRINT_SETTINGS", previous))

    def test_no_mode_rejects_a_voice(self):
        self.assertEqual(speakerid.MODES, ("off", "shadow"))
        with self.assertRaises(ValueError):
            speakerid.update_settings({"mode": "enforce"})

    def test_a_settings_file_that_says_enforce_runs_as_shadow(self):
        self.path.write_text(json.dumps({"mode": "enforce", "threshold": 0.5}))
        settings = speakerid.load_settings()
        self.assertEqual((settings["mode"], settings["threshold"]), ("shadow", 0.5))


if __name__ == "__main__":
    unittest.main()
