"""Tests for aisis_main_sync.py: throwaway origin + clone; the rig checkpoint is replaced by a counting command."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "aisis_main_sync.py"
# The machine's global git hooks (review gate, pre-push) must not fire inside the throwaway repositories.
HOOKLESS = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/dev/null"}


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True, env={**os.environ, **HOOKLESS}).stdout


class MainSyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.origin, self.repo, self.pusher = root / "origin.git", root / "primary", root / "pusher"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True, env={**os.environ, **HOOKLESS})
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.pusher)], check=True, capture_output=True, env={**os.environ, **HOOKLESS})
        git(self.pusher, "checkout", "-qB", "main")
        self.push("a.txt", "a\n")
        self.push("b.txt", "b\n")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True, capture_output=True, env={**os.environ, **HOOKLESS})
        self.checkpoints = root / "checkpoints"
        self.env = {**os.environ, **HOOKLESS, "AISIS_SYNC_CHECKPOINT": f"touch {self.checkpoints}"}

    def push(self, name, text):
        (self.pusher / name).write_text(text)
        git(self.pusher, "add", ".")
        git(self.pusher, "commit", "-qm", name)
        git(self.pusher, "push", "-q", "origin", "main")

    def run_sync(self):
        return subprocess.run([sys.executable, str(SCRIPT), str(self.repo)], env=self.env, capture_output=True, text=True)

    def at_origin(self):
        return git(self.repo, "rev-parse", "HEAD") == git(self.repo, "rev-parse", "origin/main")

    def test_clean_primary_fast_forwards_without_a_checkpoint(self):
        self.push("c.txt", "c\n")
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertEqual((self.repo / "c.txt").read_text(), "c\n")
        self.assertFalse(self.checkpoints.exists())

    def test_dirty_primary_keeps_edits_and_untracked_files_drops_identical_ones_and_checkpoints(self):
        (self.repo / "b.txt").write_text("b local\n")
        (self.repo / "WATCHDOG.yml").write_text("advisor\n")
        (self.repo / "dup.py").write_text("same\n")
        self.push("dup.py", "same\n")
        self.push("c.txt", "c\n")
        r = self.run_sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.checkpoints.exists())
        self.assertTrue(self.at_origin())
        self.assertEqual((self.repo / "b.txt").read_text(), "b local\n")
        self.assertEqual((self.repo / "WATCHDOG.yml").read_text(), "advisor\n")
        self.assertEqual((self.repo / "dup.py").read_text(), "same\n")

    def test_staged_edit_in_a_file_the_update_does_not_touch_stays_staged(self):
        (self.repo / "b.txt").write_text("b local\n")
        git(self.repo, "add", "b.txt")
        self.push("c.txt", "c\n")
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertEqual(git(self.repo, "diff", "--cached", "--name-only").strip(), "b.txt")

    def test_overlapping_edit_blocks_changes_nothing_and_checkpoints_only_once(self):
        (self.repo / "a.txt").write_text("a local\n")
        self.push("a.txt", "a upstream\n")
        r = self.run_sync()
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.txt", r.stderr)
        self.assertFalse(self.at_origin())
        self.assertEqual((self.repo / "a.txt").read_text(), "a local\n")
        self.assertEqual(git(self.repo, "stash", "list"), "")
        self.checkpoints.unlink()
        self.assertEqual(self.run_sync().returncode, 1)
        self.assertFalse(self.checkpoints.exists())
        self.push("c.txt", "c\n")
        self.assertEqual(self.run_sync().returncode, 1)
        self.assertTrue(self.checkpoints.exists())

    def test_existing_stash_is_never_touched(self):
        (self.repo / "a.txt").write_text("old work\n")
        git(self.repo, "stash")
        (self.repo / "b.txt").write_text("b local\n")
        self.push("c.txt", "c\n")
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertEqual(len(git(self.repo, "stash", "list").splitlines()), 1)
        self.assertEqual((self.repo / "a.txt").read_text(), "a\n")

    def test_untracked_file_in_the_way_blocks_and_stays(self):
        (self.repo / "b.txt").write_text("b local\n")
        (self.repo / "новый файл.txt").write_text("mine\n")
        self.push("новый файл.txt", "theirs\n")
        self.assertEqual(self.run_sync().returncode, 1)
        self.assertEqual((self.repo / "новый файл.txt").read_text(), "mine\n")
        self.assertEqual((self.repo / "b.txt").read_text(), "b local\n")

    def test_identical_untracked_with_a_non_ascii_name_is_dropped(self):
        (self.repo / "b.txt").write_text("b local\n")
        (self.repo / "файл x.txt").write_text("same\n")
        self.push("файл x.txt", "same\n")
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertTrue(self.at_origin())

    def test_identical_untracked_file_comes_back_when_the_merge_refuses_and_an_untouched_one_is_kept(self):
        (self.repo / "a.txt").write_text("a local\n")
        (self.repo / "x.txt").write_text("same\n")
        (self.repo / "b.txt").write_text("b\n")
        git(self.repo, "rm", "-q", "--cached", "b.txt")
        self.push("x.txt", "same\n")
        self.push("a.txt", "a upstream\n")
        self.assertEqual(self.run_sync().returncode, 1)
        self.assertEqual((self.repo / "x.txt").read_text(), "same\n")
        self.assertFalse((self.repo / "x.txt.aisis-main-sync").exists())
        self.assertEqual((self.repo / "b.txt").read_text(), "b\n")

    def test_untracked_file_with_an_undecodable_name_does_not_stop_the_sync(self):
        (self.repo / "b.txt").write_text("b local\n")
        with open(os.path.join(os.fsencode(self.repo), b"bad-\xff-name"), "w") as f:
            f.write("x")
        self.push("c.txt", "c\n")
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertTrue(self.at_origin())

    def test_rename_onto_an_untracked_file_blocks(self):
        (self.repo / "moved.txt").write_text("mine\n")
        git(self.pusher, "mv", "a.txt", "moved.txt")
        git(self.pusher, "commit", "-qm", "rename")
        git(self.pusher, "push", "-q", "origin", "main")
        self.assertEqual(self.run_sync().returncode, 1)
        self.assertEqual((self.repo / "moved.txt").read_text(), "mine\n")

    def test_ignored_local_file_is_not_overwritten(self):
        (self.repo / ".git" / "info" / "exclude").write_text("secret.txt\n")
        (self.repo / "secret.txt").write_text("mine\n")
        self.push("secret.txt", "theirs\n")
        self.assertEqual(self.run_sync().returncode, 1)
        self.assertEqual((self.repo / "secret.txt").read_text(), "mine\n")

    def test_failed_checkpoint_touches_nothing(self):
        (self.repo / "dup.py").write_text("same\n")
        self.push("dup.py", "same\n")
        self.env["AISIS_SYNC_CHECKPOINT"] = "false"
        self.assertEqual(self.run_sync().returncode, 1)
        self.assertEqual((self.repo / "dup.py").read_text(), "same\n")
        self.assertFalse(self.at_origin())

    def test_local_commits_are_left_alone(self):
        (self.repo / "l.txt").write_text("l\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "local")
        self.push("c.txt", "c\n")
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertFalse((self.repo / "c.txt").exists())

    def test_other_branch_is_left_alone(self):
        git(self.repo, "checkout", "-qb", "feature")
        self.push("c.txt", "c\n")
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertFalse((self.repo / "c.txt").exists())
        self.assertEqual(git(self.repo, "branch", "--show-current").strip(), "feature")

    def test_merge_in_progress_is_left_alone(self):
        self.push("c.txt", "c\n")
        (self.repo / ".git" / "MERGE_HEAD").write_text(git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertFalse((self.repo / "c.txt").exists())


if __name__ == "__main__":
    unittest.main()
