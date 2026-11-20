"""bin/asr-switch.sh: the recogniser switch and its rollback change one setting, AISIS_WYOMING_URI, and leave the old unit restorable.

systemctl, curl and sleep are shims first on PATH that record what the script asked for; both recogniser ports are real listeners."""
import os
import socket
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "asr-switch.sh"
WHISPER_URI = "tcp://127.0.0.1:10300"


class AsrSwitchTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.calls = self.dir / "calls.log"
        self.env_file = self.dir / "runtime.env"
        self.env_file.write_text(f"OTHER=1\nAISIS_WYOMING_URI={WHISPER_URI}\nLAST=2\n")
        self.state = self.dir / "previous-uri"
        self.shim("systemctl", f'echo "systemctl $*" >> {self.calls}\n[ "$2" = is-active ] && echo active\nexit 0\n')
        self.shim("sleep", "exit 0\n")
        self.http_code("200")
        for port in (10300, 10301):
            listener = socket.socket()
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.addCleanup(listener.close)
            try:
                listener.bind(("127.0.0.1", port))
            except OSError:
                self.skipTest(f"port {port} is in use on this machine")
            listener.listen(8)

    def shim(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def http_code(self, code):
        self.shim("curl", f"printf %s {code}\n")

    def run_script(self, *args):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", AISIS_RUNTIME_ENV=str(self.env_file),
                   AISIS_ASR_SWITCH_STATE=str(self.state), HOME=str(self.dir))
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)

    def uri(self):
        return [line for line in self.env_file.read_text().splitlines() if line.startswith("AISIS_WYOMING_URI=")]

    def asked(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_switch_changes_only_the_uri_and_stops_the_old_unit_after_the_gateway_is_healthy(self):
        done = self.run_script("gigaam")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.uri(), ["AISIS_WYOMING_URI=tcp://127.0.0.1:10301"])
        self.assertEqual(self.env_file.read_text().splitlines()[0::2], ["OTHER=1", "LAST=2"])
        self.assertEqual(self.state.read_text().strip(), WHISPER_URI)
        calls = self.asked()
        self.assertLess(calls.index("systemctl --user start wyoming-gigaam.service"), calls.index("systemctl --user restart aisis-station-stt.service"))
        self.assertLess(calls.index("systemctl --user restart aisis-station-stt.service"), calls.index("systemctl --user stop wyoming-whisper.service"))
        self.assertFalse(any("disable" in call or "mask" in call for call in calls))

    def test_keep_whisper_leaves_the_incumbent_running(self):
        self.assertEqual(self.run_script("gigaam", "--keep-whisper").returncode, 0)
        self.assertNotIn("systemctl --user stop wyoming-whisper.service", self.asked())

    def test_rollback_restores_the_previous_uri_and_stops_the_new_unit(self):
        self.assertEqual(self.run_script("gigaam").returncode, 0)
        self.calls.unlink()
        done = self.run_script("whisper")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.uri(), [f"AISIS_WYOMING_URI={WHISPER_URI}"])
        self.assertIn("systemctl --user start wyoming-whisper.service", self.asked())
        self.assertIn("systemctl --user stop wyoming-gigaam.service", self.asked())

    def test_an_unhealthy_gateway_puts_the_old_uri_back_and_keeps_the_old_unit_running(self):
        self.http_code("503")
        done = self.run_script("gigaam")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.uri(), [f"AISIS_WYOMING_URI={WHISPER_URI}"])
        self.assertNotIn("systemctl --user stop wyoming-whisper.service", self.asked())

    def test_rollback_without_a_saved_uri_refuses(self):
        done = self.run_script("whisper")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.uri(), [f"AISIS_WYOMING_URI={WHISPER_URI}"])

    def test_status_reports_the_unit_that_serves_the_uri(self):
        done = self.run_script("status")
        self.assertEqual(done.returncode, 0)
        self.assertIn("unit=wyoming-whisper.service", done.stdout)
        self.assertIn("/healthz/asr=200", done.stdout)


if __name__ == "__main__":
    unittest.main()
