"""Tests for aisis_secrets.py: run with `python3 -m unittest discover -s scripts`. Scratch config dir, scratch checkout, fake systemctl."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "aisis_secrets.py"
# every unit is "running" except the dashboard
FAKE_CTL = '#!/bin/sh\necho "$@" >> "$CTL_LOG"\n[ "$1" = is-active ] && [ "$3" = aisis-dashboard.service ] && exit 3\nexit 0\n'
# two prod colors; `docker inspect -f FORMAT ID` prints the environment file of that ID
FAKE_DOCKER = '#!/bin/sh\n[ "$1" = ps ] && echo "blue green" && exit 0\n[ "$1" = inspect ] && cat "$DOCKER_ENV.$4" && exit 0\nexit 1\n'
ALL_RUNTIME = ["restart aisis-station-adapter.service", "restart aisis-station-stt.service", "restart aisis-station-pm.service"]


class SecretsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / "cfg"
        self.cfg.mkdir()
        self.repo = self.root / "repo"
        ctl = self.root / "ctl"
        ctl.write_text(FAKE_CTL)
        ctl.chmod(0o755)
        self.log = self.root / "ctl.log"
        docker = self.root / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        self.docker_env = self.root / "docker.env"
        self.carry("blue", "PATH=/bin\n")
        self.carry("green", "PATH=/bin\n")
        self.env = {**os.environ, "AISIS_CONFIG_DIR": str(self.cfg), "AISIS_SYSTEMCTL": str(ctl), "CTL_LOG": str(self.log),
                    "AISIS_REPO": str(self.repo), "AISIS_DOCKER": str(docker), "DOCKER_ENV": str(self.docker_env)}

    def carry(self, color, text):
        Path(f"{self.docker_env}.{color}").write_text(text)

    def support(self, *keys):
        files = {"AISIS_ADAPTER_TOKEN": "services/yandex-station/bluegreen/compose.bluegreen.yaml",
                 "AISIS_DASHBOARD_ALLOWED": "services/yandex-station/code/dashboard.py"}
        for key in keys:
            path = self.repo / files[key]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"reads {key}\n")

    def run_cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env, input=stdin, capture_output=True, text=True)

    def restarts(self):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [c for c in lines if c.startswith("restart")]

    def test_token_rotation_is_private_keeps_other_lines_and_hides_value(self):
        self.support("AISIS_ADAPTER_TOKEN")
        (self.cfg / "runtime.env").write_text("A=1\nAISIS_ADAPTER_TOKEN=old\nB=2\n")
        r = self.run_cli("set", "AISIS_ADAPTER_TOKEN")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.cfg / "runtime.env").read_text()
        token = [l for l in text.splitlines() if l.startswith("AISIS_ADAPTER_TOKEN=")]
        self.assertEqual(len(token), 1)
        self.assertNotEqual(token[0], "AISIS_ADAPTER_TOKEN=old")
        self.assertTrue(text.startswith("A=1\nB=2\n"))
        self.assertEqual(stat.S_IMODE((self.cfg / "runtime.env").stat().st_mode), 0o600)
        self.assertNotIn(token[0].split("=", 1)[1], r.stdout + r.stderr)

    def test_adapter_waits_for_the_speaker_container_and_activate_restarts_it_once_it_carries_the_token(self):
        self.support("AISIS_ADAPTER_TOKEN")
        r = self.run_cli("init")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("activate", r.stdout)
        self.assertEqual(self.restarts(), [])
        self.assertEqual(self.run_cli("activate").returncode, 3)
        self.assertEqual(self.restarts(), [])
        token = (self.cfg / "runtime.env").read_text()
        self.carry("blue", token)
        self.assertEqual(self.run_cli("activate").returncode, 3)  # the green color still lacks it
        self.assertEqual(self.restarts(), [])
        self.carry("green", token)
        self.assertEqual(self.run_cli("activate").returncode, 0)
        self.assertEqual(self.restarts(), ALL_RUNTIME)

    def test_rotation_restarts_at_once_when_the_container_already_carries_the_token(self):
        self.support("AISIS_ADAPTER_TOKEN")
        for color in ("blue", "green"):
            self.carry(color, "AISIS_ADAPTER_TOKEN=samevalue\n")
        self.assertEqual(self.run_cli("set", "AISIS_ADAPTER_TOKEN=samevalue").returncode, 0)
        self.assertEqual(self.restarts(), ALL_RUNTIME)

    def test_other_runtime_keys_do_not_switch_on_a_token_that_is_still_waiting(self):
        (self.cfg / "runtime.env").write_text("AISIS_ADAPTER_TOKEN=waiting\n")
        r = self.run_cli("set", "AISIS_JEV=shadow")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("activate", r.stdout)
        self.assertEqual(self.restarts(), [])

    def test_token_is_refused_while_the_code_does_not_forward_it(self):
        r = self.run_cli("set", "AISIS_ADAPTER_TOKEN")
        self.assertEqual(r.returncode, 3)
        self.assertFalse((self.cfg / "runtime.env").exists())
        self.assertEqual(self.restarts(), [])

    def test_init_generates_token_and_skips_what_the_code_does_not_read(self):
        self.support("AISIS_ADAPTER_TOKEN")
        r = self.run_cli("init")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex((self.cfg / "runtime.env").read_text(), r"^AISIS_ADAPTER_TOKEN=[A-Za-z0-9_-]{40,}\n$")
        self.assertIn("AISIS_DASHBOARD_ALLOWED skipped", r.stdout)
        self.assertFalse((self.cfg / "ha-dashboard.env").exists())
        self.assertEqual(self.restarts(), [])

    def test_init_keeps_an_existing_token_and_restarts_nothing(self):
        self.support("AISIS_ADAPTER_TOKEN", "AISIS_DASHBOARD_ALLOWED")
        (self.cfg / "runtime.env").write_text("AISIS_ADAPTER_TOKEN=keep\n")
        (self.cfg / "ha-dashboard.env").write_text("AISIS_DASHBOARD_ALLOWED=10.0.0.0/8\n")
        self.assertEqual(self.run_cli("init").returncode, 0)
        self.assertEqual((self.cfg / "runtime.env").read_text(), "AISIS_ADAPTER_TOKEN=keep\n")
        self.assertEqual(self.restarts(), [])

    def test_dashboard_keys_go_to_the_dashboard_file_and_a_stopped_unit_is_not_started(self):
        self.support("AISIS_DASHBOARD_ALLOWED")
        for arg in ("AISIS_DASHBOARD_ALLOWED=192.168.1.0/24", "AISIS_DASHBOARD_PORT=8782"):
            self.assertEqual(self.run_cli("set", arg).returncode, 0)
        self.assertEqual((self.cfg / "ha-dashboard.env").read_text(), "AISIS_DASHBOARD_ALLOWED=192.168.1.0/24\nAISIS_DASHBOARD_PORT=8782\n")
        self.assertFalse((self.cfg / "runtime.env").exists())
        self.assertEqual(self.restarts(), [])

    def test_unchanged_value_restarts_nothing_and_fixes_a_loose_mode(self):
        self.assertEqual(self.run_cli("--no-restart", "set", "X_KEY=v").returncode, 0)
        (self.cfg / "runtime.env").chmod(0o644)
        self.assertEqual(self.run_cli("set", "X_KEY=v").returncode, 0)
        self.assertEqual(self.restarts(), [])
        self.assertEqual(stat.S_IMODE((self.cfg / "runtime.env").stat().st_mode), 0o600)

    def test_other_key_from_stdin_goes_to_runtime_env(self):
        self.assertEqual(self.run_cli("--no-restart", "set", "VERCEL_JEV_KEY", stdin="s3cret\n").returncode, 0)
        self.assertEqual((self.cfg / "runtime.env").read_text(), "VERCEL_JEV_KEY=s3cret\n")

    def test_bad_input_is_refused_without_echoing_the_value_or_writing(self):
        cases = [(["set", "Y"], ""), (["set", "bad key"], "v"), (["set", "A=1", "extra"], ""), (["set", "A"], "a\\b"),
                 (["set", "A"], "it's"), (["set", "A"], "x$y"), (["set", "A"], "two words"), (["set", "A"], "sk-secret one")]
        for args, stdin in cases:
            r = self.run_cli("--no-restart", *args, stdin=stdin + "\n")
            self.assertEqual(r.returncode, 2, args)
            self.assertTrue(len(stdin) < 4 or stdin not in r.stdout + r.stderr)
        r = self.run_cli("--no-restart", "set", "sk-secret-in-key-position", stdin="v\n")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("sk-secret", r.stdout + r.stderr)
        self.assertFalse((self.cfg / "runtime.env").exists())


if __name__ == "__main__":
    unittest.main()
