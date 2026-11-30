#!/usr/bin/env python3
"""The .mmd files in docs/architecture are the sources of the Mermaid diagrams; voice-stack-layers.md embeds copies.

    sync_architecture_diagrams.py          rewrite the embedded blocks from the .mmd files
    sync_architecture_diagrams.py --check  exit 1 when a block differs from its source
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ARCH = Path(__file__).resolve().parent.parent / "docs" / "architecture"
DOC = ARCH / "voice-stack-layers.md"
SOURCES = ("voice-stack-layers.mmd", "voice-stack-decision.mmd")   # in the order of the document's ```mermaid blocks
BLOCK = re.compile(r"```mermaid\n(.*?)```", re.S)


def embedded(doc_text: str) -> list[str]:
    return BLOCK.findall(doc_text)


def synced(doc_text: str) -> str:
    texts = [(ARCH / name).read_text(encoding="utf-8") for name in SOURCES]
    if len(embedded(doc_text)) != len(texts):
        raise SystemExit("%s has %d mermaid blocks, expected %d" % (DOC.name, len(embedded(doc_text)), len(texts)))
    pending = iter(texts)
    return BLOCK.sub(lambda _: "```mermaid\n" + next(pending).rstrip("\n") + "\n```", doc_text)


def main(argv: list[str]) -> int:
    current = DOC.read_text(encoding="utf-8")
    wanted = synced(current)
    if argv == ["--check"]:
        if wanted != current:
            print("%s differs from its .mmd sources: run scripts/sync_architecture_diagrams.py" % DOC.name, file=sys.stderr)
            return 1
        return 0
    DOC.write_text(wanted, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
