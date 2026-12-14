"""Private addresses and device ids come from the environment (addresses.env), never from defaults in the code."""
import os
import unittest
from unittest import mock

import dialogstore
import yse


class PrivateAddressTests(unittest.TestCase):
    def test_the_station_id_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {"AISIS_DUID": "M0TEST000001"}, clear=True):
            self.assertEqual(dialogstore.default_station(), "M0TEST000001")

    def test_a_missing_station_id_fails_instead_of_writing_an_empty_station(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(RuntimeError, "AISIS_DUID"):
            dialogstore.default_station()

    def test_the_speaker_address_comes_from_the_environment_unless_the_caller_passes_one(self):
        with mock.patch.dict(os.environ, {"AISIS_SPEAKER_ADDR": "192.0.2.20"}, clear=True):
            self.assertEqual(yse.speaker_host(), "192.0.2.20")
            self.assertEqual(yse.speaker_host("192.0.2.30"), "192.0.2.30")

    def test_a_missing_speaker_address_fails_instead_of_probing_loopback(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "AISIS_SPEAKER_ADDR"):
                yse.speaker_host()
            with self.assertRaisesRegex(RuntimeError, "AISIS_SPEAKER_ADDR"):
                yse.panels_state()


if __name__ == "__main__":
    unittest.main()
