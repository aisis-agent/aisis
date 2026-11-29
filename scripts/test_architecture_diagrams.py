"""The Mermaid blocks of docs/architecture/voice-stack-layers.md are exact copies of their .mmd sources, and no diagram claims the fast-intent layer is outside git."""
import unittest

import sync_architecture_diagrams as sync


class ArchitectureDiagrams(unittest.TestCase):
    def test_embedded_blocks_equal_their_sources(self):
        blocks = sync.embedded(sync.DOC.read_text(encoding="utf-8"))
        sources = [(sync.ARCH / name).read_text(encoding="utf-8").rstrip("\n") + "\n" for name in sync.SOURCES]
        self.assertEqual(blocks, sources)

    def test_no_diagram_says_the_fast_intent_layer_is_not_in_git(self):
        for path in sync.ARCH.glob("voice-stack-*"):
            if path.suffix in {".md", ".mmd", ".py", ".svg"}:
                self.assertNotIn("not in git", path.read_text(encoding="utf-8").lower(), path.name)

    def test_the_generator_has_no_disabled_layout_experiments(self):
        self.assertNotIn("if False", (sync.ARCH / "voice-stack-layers.gen.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
