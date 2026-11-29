"""prepare_overlay: the original production source is patched, the exact already-patched source is kept, anything else is refused."""
import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

import prepare_overlay as overlay

NAME = "backend/thing.ts"
BEFORE = "one\ntwo\nthree\n"
AFTER = "one\n2\nthree\n"
NEW = "backend/added.ts"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.patch_dir = self.root / "patches"
        self.new_dir = self.root / "src"
        (self.new_dir / "backend").mkdir(parents=True)
        self.patch_dir.mkdir()
        (self.new_dir / NEW).write_text("added\n", encoding="utf-8")
        old, new = self.root / "a" / NAME, self.root / "b" / NAME
        for path, text in ((old, BEFORE), (new, AFTER)):
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding="utf-8")
        diff = subprocess.run(["diff", "-u", "a/" + NAME, "b/" + NAME], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(diff.returncode, 1)
        (self.patch_dir / "thing.patch").write_text(diff.stdout, encoding="utf-8")
        self.patched = {NAME: (sha(BEFORE), "thing.patch", sha(AFTER))}

    def baseline(self, text):
        base = self.root / "baseline"
        (base / "backend").mkdir(parents=True, exist_ok=True)
        (base / NAME).write_text(text, encoding="utf-8")
        return base

    def build(self, base):
        return overlay.build(base, self.root / "out", self.patched, (NEW,), self.patch_dir, self.new_dir)

    def test_the_production_original_is_patched(self):
        self.assertEqual(self.build(self.baseline(BEFORE)), sorted([NAME, NEW]))
        self.assertEqual((self.root / "out" / NAME).read_text(encoding="utf-8"), AFTER)

    def test_an_already_patched_baseline_is_kept_as_it_is(self):
        self.build(self.baseline(AFTER))
        self.assertEqual((self.root / "out" / NAME).read_text(encoding="utf-8"), AFTER)
        self.assertTrue((self.root / "out" / NEW).is_file())

    def test_any_other_source_is_refused(self):
        with self.assertRaises(SystemExit) as caught:
            self.build(self.baseline(BEFORE + "extra\n"))
        self.assertIn("baseline_mismatch", str(caught.exception))
        self.assertFalse((self.root / "out").exists())


if __name__ == "__main__":
    unittest.main()
