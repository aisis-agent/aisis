"""A transcript that is only the recogniser's own prompt read back is not a request (ticket #258, the family of #158 and #59).

Whisper treats its initial prompt as the text that came just before the audio, so on room noise it sometimes continues the prompt
instead of hearing anything: clip 20261120T133321-8c9f82 (owner verdict «шум», tg#31304) was «Комнаты, гирлянда, люстра.»: the label of
one prompt list and the last two items of another. The adapter answered it with the «Не расслышал. Повтори» reprompt and opened the
microphone. Before the prompt was rewritten without one-word imperatives (#93) the same thing came back as «Громкость.» and
«Пауза. Дальше.»; the stored archive has 13 of those among the 59 utterances sent in 2026-11-09 .. 11-15.

What tells it from a request: every comma- or full-stop-separated piece of it is a prompt LIST entry (a list label such as «Комнаты», or one
item of a list: a room, a device, an artist) and it is a list read, not a command: at least two pieces, with a label among them or at
least three items. A request has a verb; «кухня, студия» (two rooms, the answer to «где?») stays a request. The prompt's example commands
(«Включи свет на кухне») and its climate sentence are NOT list entries: a recogniser that echoes them still answers with what could be a
real command, and the station's own spotter transcribes exactly those words (the archive's 15 spotter clips, «включи свет»), so the rule
never looks at them. The audio's level does not tell the two apart either (the owner's noise verdict and two real verdicts have the same
rms and contrast), so the rule reads the text only.

The prompt is the one the recogniser was given: the wyoming-whisper unit's `WHISPER_INITIAL_PROMPT` env file (refresh-whisper-prompt.sh
writes it; a stock Wyoming server takes it as `--initial-prompt`, so the gateway never sees it on the wire), re-read when the file
changes, plus the `context` prompt the gateway sends to an stt-cli recogniser. Pure functions and a small file reader, standard library
only.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from voice_vocab import PROMPT_LISTS

DEFAULT_MODE = "shadow"   # log what would be dropped, drop nothing: a request that is only list words is measured before it can be lost
REJECTED = "hint_echo"    # the gate reason of a dropped transcript
PROMPT_ENV_NAME = "whisper-prompt.env"
LOG = logging.getLogger("aisis.stt")
MIN_PIECES = 2
MIN_ITEMS_WITHOUT_LABEL = 3
_PIECE_SEPARATORS = re.compile(r"[,.;:!?…]+")
_ENV_ASSIGNMENT = re.compile(r"^(?:export\s+)?WHISPER_INITIAL_PROMPT=(.*)$", re.MULTILINE)
_ENV_QUOTED = re.compile(r'"(.*)"')   # what refresh-whisper-prompt.sh writes: the value in double quotes, nothing after it
_ITEM_SEPARATORS = re.compile(r"[,;]+")
_NEXT_LIST = r"(?=\s[A-ZА-ЯЁ][\w-]*:|$)"   # a list runs to the next «Label:» or the prompt's end: an item may hold a full stop («Dr. Dre», «лампа 2.0»)


def fold(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-zа-я0-9 ]+", " ", text.lower().replace("ё", "е"))).strip()


@dataclass(frozen=True)
class Hint:
    """The list part of a recogniser prompt: the list labels and the items listed under them, folded."""
    labels: frozenset[str] = frozenset()
    items: frozenset[str] = frozenset()

    @classmethod
    def of(cls, prompts) -> "Hint":
        """The lists of every prompt in `prompts`, labels as voice_vocab.PROMPT_LISTS names them («Комнаты: гостиная, кухня.»)."""
        labels, items = set(), set()
        for prompt in prompts:
            for label, _ in PROMPT_LISTS:
                for match in re.finditer(re.escape(label) + r":\s*(.*?)" + _NEXT_LIST, prompt):
                    labels.add(fold(label))
                    items.update(filter(None, (fold(item) for item in _ITEM_SEPARATORS.split(match.group(1)))))   # an item keeps its full stop: «Dr. Dre», «лампа 2.0»
        return cls(frozenset(labels), frozenset(items))


def _readings(pieces: list[str], hint: Hint) -> set[tuple[int, bool]]:
    """Every way to read `pieces` (the transcript cut at commas and full stops) as consecutive list entries, an entry being one piece or several
    joined («dr» + «dre» is the item «Dr. Dre»): the distinct (entries, a label among them) pairs; empty when a piece belongs to no entry.
    Memoized per start piece: entries that concatenate other entries («кухня», «кухня свет») must not make the walk exponential."""
    memo: dict[int, set[tuple[int, bool]]] = {len(pieces): {(0, False)}}

    def from_(start: int) -> set[tuple[int, bool]]:
        if start not in memo:
            found: set[tuple[int, bool]] = set()
            for end in range(start + 1, len(pieces) + 1):
                entry = " ".join(pieces[start:end])
                if entry in hint.labels or entry in hint.items:
                    found |= {(count + 1, labelled or entry in hint.labels) for count, labelled in from_(end)}
            memo[start] = found
        return memo[start]

    return from_(0)


def is_echo(text: str, hint: Hint) -> bool:
    """True when `text` is the prompt's lists read back: only label and item entries, at least two, a label among them or at least three of them,
    under every way the entries can be read (an echo is only dropped when no reading of it is a request)."""
    pieces = [piece for piece in (fold(part) for part in _PIECE_SEPARATORS.split(text)) if piece]
    readings = _readings(pieces, hint)
    return bool(readings) and all(count >= MIN_PIECES and (labelled or count >= MIN_ITEMS_WITHOUT_LABEL) for count, labelled in readings)


def default_prompt_env() -> Path:
    """Next to the other runtime files, so a suite that isolates AISIS_CONFIG_DIR never reads the live prompt."""
    return Path(os.environ.get("AISIS_CONFIG_DIR", str(Path.home() / ".config" / "aisis"))) / PROMPT_ENV_NAME


class PromptFile:
    """The initial prompt the wyoming-whisper unit starts with, read from its EnvironmentFile; re-read when the file changes.
    Each change logs one `stt_prompt_env state=...` line (ok, missing, unreadable, no_variable, unsupported_format), so a prompt the guard cannot
    use is visible instead of a guard that quietly never fires."""

    def __init__(self, path: str | None = None):
        self.path = Path(os.path.expanduser(path)) if path else default_prompt_env()
        self.stamp: tuple[int, int] | None = None
        self.state: str | None = None
        self.prompt = ""

    def read(self) -> str:
        """The prompt, or "" when the file is missing or holds none (the guard then has nothing to compare with and never fires)."""
        try:
            status = self.path.stat()
            stamp = (status.st_mtime_ns, status.st_size)
            if stamp != self.stamp:
                self.prompt, state = self._parse(self.path.read_text(encoding="utf-8"))
                self.stamp = stamp
                self._note(state, changed=True)
        except FileNotFoundError:
            self.stamp, self.prompt = None, ""
            self._note("missing")
        except (OSError, UnicodeDecodeError):
            self.stamp, self.prompt = None, ""
            self._note("unreadable")
        return self.prompt

    @staticmethod
    def _parse(text: str) -> tuple[str, str]:
        assignments = _ENV_ASSIGNMENT.findall(text)
        if not assignments:
            return "", "no_variable"
        quoted = _ENV_QUOTED.fullmatch(assignments[-1].strip())   # the last assignment wins, as in the unit's environment
        if quoted is None:
            return "", "unsupported_format"   # unquoted, single-quoted or text after the closing quote: refresh-whisper-prompt.sh writes none of these
        return re.sub(r'\\(["\\])', r"\1", quoted.group(1)), "ok"   # refresh-whisper-prompt.sh escapes \ and "

    def _note(self, state: str, changed: bool = False) -> None:
        if changed or state != self.state:
            self.state = state
            LOG.log(logging.INFO if state == "ok" else logging.WARNING, "stt_prompt_env state=%s", state)
