"""auto_cd.sh and cd_plan.py against throw-away git repositories, a fake gh/docker and a recording stand-in for deploy.sh:
nothing touches systemd, docker, the real checkouts or the quasar."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import cd_plan

HERE = Path(__file__).resolve().parent
STATION = "services/yandex-station"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
IMAGE = "sha256:" + "ab" * 32


def git(cwd, *args):
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env={**os.environ, **GIT_ENV}).stdout.strip()


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        code = self.root / STATION / "code"
        (self.root / STATION / "bluegreen").mkdir(parents=True)
        (code / "pkg").mkdir(parents=True)
        (code / "adapter.py").write_text("import shared\nimport pkg\n")
        (code / "dashboard.py").write_text("import shared\ndef f():\n    import lazy\n")
        (code / "stt_wyoming.py").write_text("import stt_only\n")
        (code / "clipfeed.py").write_text("print(1)\n")
        for name in ("shared", "lazy", "stt_only", "bench_x"):
            (code / f"{name}.py").write_text("")
        (code / "pkg" / "__init__.py").write_text("from . import inner\n")
        (code / "pkg" / "inner.py").write_text("")
        (self.root / STATION / "bluegreen" / "failover.py").write_text("import bgctl\n")
        (self.root / STATION / "bluegreen" / "bgctl.py").write_text("")

    def plan(self, *paths):
        return cd_plan.plan(self.root, [f"{STATION}/{p}" for p in paths])

    def test_a_shared_module_plans_every_unit_that_imports_it_in_restart_order(self):
        self.assertEqual(self.plan("code/shared.py"), ["dashboard", "adapter"])

    def test_lazy_imports_packages_and_the_watchdogs_siblings_count(self):
        self.assertEqual(self.plan("code/lazy.py"), ["dashboard"])
        self.assertEqual(self.plan("code/pkg/inner.py"), ["adapter"])
        self.assertEqual(self.plan("bluegreen/bgctl.py"), ["failover"])
        self.assertEqual(self.plan("code/stt_only.py"), ["stt"])

    def test_tests_docs_benchmarks_and_unrelated_files_plan_nothing(self):
        self.assertEqual(self.plan("code/test_shared.py", "README.md", "code/bench_x.py", "corpus-runner/x.py", "overlays/a/b.ts"), [])

    def test_a_data_file_beside_the_code_plans_every_code_unit_and_the_settings_file_none(self):
        self.assertEqual(self.plan("code/extra_dict_ru.json"), ["dashboard", "clipfeed", "stt", "adapter"])
        self.assertEqual(self.plan("fast-act.settings"), [])   # installed by auto_cd.sh itself, which restarts the adapter when the file changes

    def test_a_changed_unit_file_or_drop_in_restarts_its_service(self):
        self.assertEqual(self.plan("systemd/aisis-station-adapter.service.d/fast-tier.conf", "systemd/aisis-dashboard.service"), ["dashboard", "adapter"])
        self.assertEqual(self.plan("systemd/aisis-auto-cd.timer", "systemd/aisis-intent-nightly.service"), [])

    def test_the_pm_bridge_and_the_lan_proxy_are_restarted_for_their_own_files(self):
        (self.root / STATION / "code" / "pm_cdp_server.py").write_text("")
        (self.root / STATION / "code" / "quasar_lan_proxy.py").write_text("")
        self.assertEqual(self.plan("code/quasar_lan_proxy.py", "code/pm_cdp_server.py"), ["pm", "lan-proxy"])


class AutoCdTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.origin, self.work, self.deploy = self.root / "origin.git", self.root / "work", self.root / "deploy"
        self.state, self.conf, self.bg, self.bin = self.root / "state", self.root / "conf", self.root / "bg", self.root / "bin"
        for folder in (self.conf, self.bg, self.bin):
            folder.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        git(self.work, "remote", "add", "origin", str(self.origin))
        self.write("code/adapter.py", "import shared\n")
        self.write("code/dashboard.py", "import shared\n")
        self.write("code/stt_wyoming.py", "")
        self.write("code/clipfeed.py", "")
        self.write("code/shared.py", "V = 1\n")
        self.write("bluegreen/failover.py", "")
        self.write("fast-act.settings", "AISIS_FAST_TIER=on\nAISIS_FAST_ACT=garbled,command\n")
        self.write("bluegreen/deploy.sh", '#!/bin/sh\necho "release $*" >> "$TEST_CALLS"\n', mode=0o755)
        scripts = self.work / "scripts"
        scripts.mkdir()
        (scripts / "install-systemd-units.sh").write_text('#!/bin/sh\necho installer >> "$TEST_CALLS"\n')
        (scripts / "install-systemd-units.sh").chmod(0o755)
        self.commit("one")
        git(self.work, "push", "-q", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.deploy)], check=True)
        # the copies the timer would run, with a recording stand-in for deploy.sh and bgctl.py next to them
        for name in ("auto_cd.sh", "cd_plan.py"):
            shutil.copy(HERE / name, self.bg / name)
        (self.bg / "deploy.sh").write_text('#!/bin/sh\necho "$*" >> "$TEST_CALLS"\n[ "$2" = "$TEST_FAIL_UNIT" ] && [ ! -e "$TEST_FAIL_ONCE" ] && { touch "$TEST_FAIL_ONCE"; exit 1; }\nexit 0\n')
        (self.bg / "deploy.sh").chmod(0o755)
        (self.bg / "bgctl.py").write_text("import os, sys\nargs = sys.argv[1:]\n"
            "if args[:2] == ['get', 'prod']:\n    print('blue' if args[2] == 'active' else 'old-tag')\n"
            "if args[0] == 'health':\n    sys.exit(int(os.environ.get('TEST_UNHEALTHY', '0')))\n")
        (self.bin / "gh").write_text('#!/bin/sh\necho "$TEST_CI"\n')
        (self.bin / "systemctl").write_text('#!/bin/sh\n[ "$2" = is-active ] && echo "${TEST_ACTIVE:-active}"\nexit 0\n')   # the aisis-auto-* timers are enabled through it
        (self.bin / "docker").write_text('#!/bin/sh\n[ "$3" = "--format" ] && echo "sha256:old" ; exit 0\n')
        for tool in self.bin.iterdir():
            tool.chmod(0o755)
        (self.root / ".config/systemd/user").mkdir(parents=True)
        (self.root / ".config/systemd/user/aisis-auto-cd.timer").write_text("")   # installed: no installer run unless a test wants one
        self.calls = self.root / "calls"
        self.env = {**os.environ, **GIT_ENV, "HOME": str(self.root), "PATH": f"{self.bin}:{os.environ['PATH']}", "AISIS_BG_STATE": str(self.state),
                    "AISIS_DEPLOY_DIR": str(self.deploy), "AISIS_PRIMARY_DIR": str(self.root / "no-primary"), "AISIS_CONF_DIR": str(self.conf),
                    "TEST_CALLS": str(self.calls), "TEST_CI": "completed:success", "TEST_FAIL_UNIT": "", "TEST_FAIL_ONCE": str(self.root / "once"),
                    "AISIS_QUASAR_PENDING": str(self.root / "pending.env")}
        self.run_cd("sync")   # first run: records the checkout as deployed, installs fast-act.env, restarts the adapter for it
        self.calls.unlink(missing_ok=True)

    def write(self, rel, text, mode=None):
        path = self.work / STATION / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if mode:
            path.chmod(mode)

    def commit(self, message):
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", message)
        return git(self.work, "rev-parse", "HEAD")

    def push(self, message="change"):
        sha = self.commit(message)
        git(self.work, "push", "-q", "origin", "main")
        return sha

    def run_cd(self, *args, **env):
        return subprocess.run(["bash", str(self.bg / "auto_cd.sh"), *args], env={**self.env, **env}, capture_output=True, text=True, timeout=60)

    def made(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_first_run_installed_the_fast_act_switch_for_the_adapter_only(self):
        self.assertEqual((self.conf / "fast-act.env").read_text(), "AISIS_FAST_TIER=on\nAISIS_FAST_ACT=garbled,command\n")
        self.assertEqual(self.run_cd("sync").returncode, 0)
        self.assertEqual(self.made(), [])

    def test_a_merge_restarts_exactly_the_services_that_import_the_changed_file_in_order(self):
        self.write("code/shared.py", "V = 2\n")
        sha = self.push()
        result = self.run_cd("sync")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.made(), ["unit dashboard", "unit adapter"])
        self.assertEqual(git(self.deploy, "rev-parse", "HEAD"), sha)
        self.assertEqual((self.state / "auto-cd/deployed-sha").read_text().strip(), sha)
        self.calls.unlink()
        self.run_cd("sync")
        self.assertEqual(self.made(), [])

    def test_a_change_no_service_imports_restarts_nothing_but_moves_the_checkout(self):
        (self.work / STATION / "README.md").write_text("docs\n")
        sha = self.push()
        self.assertEqual(self.run_cd("sync").returncode, 0)
        self.assertEqual((self.made(), git(self.deploy, "rev-parse", "HEAD")), ([], sha))

    def test_red_or_missing_ci_deploys_nothing(self):
        self.write("code/shared.py", "V = 3\n")
        before = git(self.deploy, "rev-parse", "HEAD")
        self.push()
        for verdict in ("completed:failure", "", "in_progress:"):
            with self.subTest(verdict):
                self.run_cd("sync", TEST_CI=verdict)
                self.assertEqual((self.made(), git(self.deploy, "rev-parse", "HEAD")), ([], before))

    def test_dry_run_plans_and_changes_nothing(self):
        self.write("code/shared.py", "V = 4\n")
        before = git(self.deploy, "rev-parse", "HEAD")
        self.push()
        result = self.run_cd("sync", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("units: dashboard", result.stderr)
        self.assertEqual((self.made(), git(self.deploy, "rev-parse", "HEAD")), ([], before))

    def test_a_unit_that_does_not_come_up_puts_the_checkout_back_and_is_not_retried_on_the_same_commit(self):
        self.write("code/shared.py", "V = 5\n")
        before = git(self.deploy, "rev-parse", "HEAD")
        sha = self.push()
        result = self.run_cd("sync", TEST_FAIL_UNIT="adapter")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(git(self.deploy, "rev-parse", "HEAD"), before)
        self.assertEqual(self.made(), ["unit dashboard", "unit adapter", "unit dashboard", "unit adapter"])
        self.assertEqual((self.state / "auto-cd/failed-sha").read_text().strip(), sha)
        self.calls.unlink()
        self.run_cd("sync")
        self.assertEqual(self.made(), [])
        self.write("code/shared.py", "V = 6\n")   # a newer main is tried again
        self.push()
        self.assertEqual(self.run_cd("sync").returncode, 0)
        self.assertEqual(self.made(), ["unit dashboard", "unit adapter"])

    def test_the_rollback_flag_works_whatever_else_is_stuck(self):
        (self.conf / "fast-act.off").write_text("")
        self.write("code/shared.py", "V = 7\n")
        self.push()
        self.run_cd("sync", TEST_CI="completed:failure")   # red CI: nothing deploys, the switch still flips
        self.assertEqual(self.made(), ["unit adapter"])
        self.assertEqual((self.conf / "fast-act.env").read_text(), "AISIS_FAST_TIER=off\nAISIS_FAST_ACT=\n")
        (self.conf / "fast-act.off").unlink()
        self.calls.unlink()
        self.run_cd("sync", TEST_CI="completed:failure")
        self.assertEqual(self.made(), ["unit adapter"])
        self.assertIn("garbled,command", (self.conf / "fast-act.env").read_text())

    def test_a_deferred_adapter_restart_is_retried_until_it_succeeds(self):
        (self.conf / "fast-act.off").write_text("")
        deploy = (self.bg / "deploy.sh").read_text()
        (self.bg / "deploy.sh").write_text('#!/bin/sh\necho "unrecognized maintenance owner" >&2\nexit 1\n')
        self.run_cd("sync")
        self.assertTrue((self.state / "auto-cd/adapter-restart-pending").exists())
        (self.bg / "deploy.sh").write_text(deploy)
        self.run_cd("sync")
        self.assertEqual(self.made(), ["unit adapter"])
        self.assertFalse((self.state / "auto-cd/adapter-restart-pending").exists())

    def test_removing_the_committed_settings_switches_the_tier_back_to_shadow(self):
        git(self.work, "rm", "-q", f"{STATION}/fast-act.settings")
        self.push("revert the fast tier decision")
        self.run_cd("sync")
        self.assertEqual((self.conf / "fast-act.env").read_text(), "AISIS_FAST_TIER=shadow\nAISIS_FAST_ACT=\n")
        self.assertIn("unit adapter", self.made())

    def test_a_failure_with_the_checkout_already_at_the_target_goes_back_to_the_deployed_commit(self):
        deployed = git(self.deploy, "rev-parse", "HEAD")
        self.write("code/shared.py", "V = 8\n")
        sha = self.push()
        git(self.deploy, "pull", "-q", "--ff-only")   # somebody moved the checkout by hand, deployed-sha stayed behind
        self.assertEqual(git(self.deploy, "rev-parse", "HEAD"), sha)
        result = self.run_cd("sync", TEST_FAIL_UNIT="adapter")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(git(self.deploy, "rev-parse", "HEAD"), deployed)

    def test_a_planned_service_that_is_not_running_is_skipped_and_never_blocks_the_others(self):
        self.write("code/shared.py", "V = 12\n")
        sha = self.push()
        (self.bin / "systemctl").write_text('#!/bin/sh\n[ "$2" = is-active ] && { [ "$3" = aisis-dashboard.service ] && echo inactive || echo active; }\nexit 0\n')
        result = self.run_cd("sync")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dashboard is not running", result.stderr)
        self.assertEqual((self.made(), (self.state / "auto-cd/deployed-sha").read_text().strip()), (["unit adapter"], sha))

    def test_a_leftover_deploy_marker_does_not_stop_the_job_but_an_operators_marker_does(self):
        self.state.mkdir(exist_ok=True)
        self.write("code/shared.py", "V = 13\n")
        self.push()
        (self.state / "maintenance").write_text("operator: doing something by hand\n")
        self.run_cd("sync")
        self.assertEqual(self.made(), [])
        (self.state / "maintenance").write_text("aisis-deployment-lock-v1:123:.maintenance.abc123\n")
        self.run_cd("sync")
        self.assertEqual(self.made(), ["unit dashboard", "unit adapter"])

    def test_runtime_units_wait_for_the_token_to_reach_the_speaker_and_follow_once_it_does(self):
        primary = self.root / "primary"
        (primary / "scripts").mkdir(parents=True)
        (primary / "scripts/aisis_secrets.py").write_text(
            "import os\nfrom pathlib import Path\nRUNTIME = ('runtime.env', [])\n"
            "def config_dir(): return Path(os.environ['TEST_CONF'])\n"
            "def read_env(p): return p.read_text() if p.exists() else ''\n"
            "def read_value(text, key): return 'tok' if key in text else None\n"
            "def token_reaches_speaker(d): return os.path.exists(os.environ['TEST_REACHED'])\n")
        (self.conf / "runtime.env").write_text("AISIS_ADAPTER_TOKEN=x\n")
        reached = self.root / "reached"
        self.env.update(AISIS_PRIMARY_DIR=str(primary), TEST_CONF=str(self.conf), TEST_REACHED=str(reached))
        self.write("code/shared.py", "V = 14\n")
        self.push()
        self.run_cd("sync")
        self.assertEqual(self.made(), ["unit dashboard"])   # adapter held, not blamed
        self.assertEqual((self.state / "auto-cd/held-units").read_text().split(), ["adapter"])
        self.run_cd("sync")
        self.assertEqual(self.made(), ["unit dashboard"])
        reached.write_text("")
        self.run_cd("sync")
        self.assertEqual(self.made(), ["unit dashboard", "unit adapter"])
        self.assertFalse((self.state / "auto-cd/held-units").exists())

    def test_a_held_maintenance_marker_defers_the_restart_without_blaming_the_commit(self):
        self.write("code/shared.py", "V = 9\n")
        self.push()
        (self.bg / "deploy.sh").write_text('#!/bin/sh\necho "unrecognized maintenance owner; preserve it" >&2\nexit 1\n')
        self.assertEqual(self.run_cd("sync").returncode, 0)
        self.assertFalse((self.state / "auto-cd/failed-sha").exists())

    def test_the_primary_checkout_follows_only_green_main_and_never_loses_edits(self):
        primary = self.root / "primary"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(primary)], check=True)
        self.env["AISIS_PRIMARY_DIR"] = str(primary)
        self.write("code/shared.py", "V = 10\n")
        sha = self.push()
        self.run_cd("sync", TEST_CI="completed:failure")
        self.assertNotEqual(git(primary, "rev-parse", "HEAD"), sha)
        (primary / STATION / "code/shared.py").write_text("local edit\n")
        self.assertEqual(self.run_cd("sync").returncode, 0)
        self.assertEqual(git(primary, "rev-parse", "HEAD"), sha)
        self.assertIn("uncommitted edits", git(primary, "stash", "list"))
        self.assertEqual((primary / STATION / "code/shared.py").read_text(), "V = 10\n")

    def test_a_primary_checkout_with_local_commits_is_left_alone_and_nothing_is_stashed(self):
        primary = self.root / "primary"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(primary)], check=True)
        self.env["AISIS_PRIMARY_DIR"] = str(primary)
        (primary / "local.txt").write_text("x")
        git(primary, "add", "-A")
        git(primary, "commit", "-q", "-m", "local")
        local = git(primary, "rev-parse", "HEAD")
        (primary / STATION / "code/shared.py").write_text("local edit\n")
        self.write("code/shared.py", "V = 11\n")
        self.push()
        self.run_cd("sync")
        self.assertEqual((git(primary, "rev-parse", "HEAD"), git(primary, "stash", "list")), (local, ""))

    def test_changed_units_run_the_installer_and_a_missing_timer_does_too(self):
        (self.root / ".config/systemd/user/aisis-auto-cd.timer").unlink()
        (self.root / ".config/systemd/user/aisis-main-sync.timer").write_text("")   # the retired ungated timer of an earlier install
        self.run_cd("sync")
        self.assertFalse((self.root / ".config/systemd/user/aisis-main-sync.timer").exists())
        self.assertEqual(self.made(), ["installer"])

    def pending(self, receipt_commit):
        receipt = self.root / "receipt.json"
        receipt.write_text(json.dumps({"actions": {"aisis_commit": receipt_commit}}))
        (self.root / "pending.env").write_text(f"IMAGE={IMAGE}\nRECEIPT={receipt}\n")
        return receipt

    def test_the_prepared_image_is_deployed_only_inside_the_night_window_from_the_receipts_commit(self):
        commit = git(self.deploy, "rev-parse", "HEAD")
        receipt = self.pending(commit)
        for clock in ("00:59", "05:30", "14:00", "23:00"):
            with self.subTest(clock):
                result = self.run_cd("image", AISIS_CD_NOW=clock)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("outside the night window", result.stderr)
        self.assertEqual(self.made(), [])
        dry = self.run_cd("image", "--dry-run", AISIS_CD_NOW="02:00")
        self.assertIn("dry-run: would deploy", dry.stderr)
        self.assertEqual(self.made(), [])
        # the stand-in docker answers an old id for every image, so the pending image is not the active one
        result = self.run_cd("image", AISIS_CD_NOW="01:00")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.made(), [f"release deploy --image {IMAGE} --corpus-receipt {receipt}"])
        self.assertEqual(self.run_cd("image", AISIS_CD_NOW="02:00").returncode, 0)
        self.assertEqual(len(self.made()), 1)
        self.assertEqual(subprocess.run(["git", "-C", str(self.deploy), "worktree", "list"], capture_output=True, text=True).stdout.count("\n"), 1)

    def test_a_failed_image_deploy_is_left_to_deploy_sh_to_roll_back_and_not_retried_that_night(self):
        self.write("bluegreen/deploy.sh", '#!/bin/sh\necho "release $*" >> "$TEST_CALLS"\n[ "$1" = deploy ] && exit 1\nexit 0\n', mode=0o755)
        self.push()
        git(self.deploy, "pull", "-q", "--ff-only")
        self.pending(git(self.deploy, "rev-parse", "HEAD"))
        result = self.run_cd("image", AISIS_CD_NOW="03:00", TEST_UNHEALTHY="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual([line.split()[1] for line in self.made()], ["deploy"])   # no blind second rollback onto the rejected image
        self.run_cd("image", AISIS_CD_NOW="03:30")
        self.assertEqual(len(self.made()), 1)

    def test_a_receipt_for_a_commit_that_is_not_on_main_is_never_deployed(self):
        (self.work / "branch-only.txt").write_text("x")
        self.pending(self.commit("only on a branch"))
        git(self.work, "push", "-q", "origin", "HEAD:refs/heads/some-branch")
        result = self.run_cd("image", AISIS_CD_NOW="02:00")
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not on origin/main", result.stderr)
        self.assertEqual(self.made(), [])

    def test_no_pending_image_is_nothing_to_do(self):
        self.assertEqual(self.run_cd("image", AISIS_CD_NOW="02:00").returncode, 0)
        self.assertEqual(self.made(), [])


if __name__ == "__main__":
    unittest.main()
