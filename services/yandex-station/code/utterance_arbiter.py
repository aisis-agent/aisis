"""One utterance heard by several speakers is answered once.

Why: two speakers in earshot of each other open a speech session for the same «Алиса, …». The STT gateway
turns both into text and the stack acts on both, or on the one the owner did not mean. The gateway cannot
tell speakers apart (a session is an anonymous websocket from the quasar), so the unit here is the session,
and two sessions are the same utterance only when ALL of these hold:

  * their open intervals overlap (one speaker never has two sessions open at once, so a person who repeats a
    command on one speaker is never mistaken for two speakers),
  * they opened within `window` seconds of each other (the wake word reached both at the same moment), and
  * their transcripts say the same thing (`same_utterance`). Two different commands given at the same moment in
    two rooms are both executed: when in doubt the action goes through.

Among same-utterance sessions exactly one wins: the loudest voice (the speaker closest to the person); levels
within `LEVEL_TIE_DB` tie, then the session opened first wins, then the smaller id. A session that has its
transcript while an overlapping partner is still recognizing waits for it, at most `grace` seconds; a lone
speaker has no partner and never waits. A partner whose transcript arrives after the winner acted loses
whatever its level.

The winner acts only once its final has gone out (`commit`): a partner that arrives meanwhile waits for it, and
a winner whose final failed to send (`release`, or its session closing first) gives the answer back, so a
partner still answers. A winner that neither commits nor releases within `2 * grace` is not waited for any longer.

Single-threaded by design: everything runs on the gateway's event loop, no locks.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import itertools
import math
import re
import time
from typing import Callable

WINDOW_S = 2.0
GRACE_S = 1.2
LEVEL_TIE_DB = 3.0
SIMILARITY = 0.7
# A closed session stays in the ledger so a slow partner still finds that the winner acted: the gateway's longest
# utterance is 30 s, the rest covers recognizer latency.
RETAIN_S = 45.0

ACT = "act"
DUPLICATE = "duplicate"

_WAKE = re.compile(r"^(алиса|алис|лиса)\b\s*")


def _words(text: str) -> list[str]:
    folded = " ".join(re.sub(r"[^a-zа-я0-9 ]+", " ", text.lower().replace("ё", "е")).split())
    return _WAKE.sub("", folded).split()


# Pairs of opposite actions, as word-start patterns (plus, minus): two words from opposite sides of one pair are never one word
# heard twice, however alike they sound (добавь / убавь, включи / выключи). An action missing here is only held apart by `SIMILARITY`.
_OPPOSITES = (
    (r"включ|вкл$|вруб|запуст|зажг|зажиг", r"выключ|выкл$|отключ|вырубь|вырубай|погас|потуш|затуш"),
    (r"добав|прибав|увелич|громч|погромч|повыс|подним|ярче|поярч|теплее|потепл|жарче|быстрее|больше|выше",
     r"убав|убер|уменьш|тише|потише|понизь|пониж|опуст|приглуш|затемн|холоднее|похолод|прохладн|медленнее|меньше|ниже"),
    (r"откр", r"закр|прикр"),
    (r"следующ|дальше|вперед", r"предыдущ|назад|верн"),
)
_SIDES = tuple((re.compile("^(?:%s)" % plus), re.compile("^(?:%s)" % minus)) for plus, minus in _OPPOSITES)

# Numerals in every form the recognizer writes them (digits, cardinals, ordinals, fractions): a number is the part of a command that
# changes what it does, so two different numeral words are different commands.
_NUMBER = re.compile(
    r"^(?:\d|нол|нул|один|одн|дв(?:а|е|у|ух|ум|умя|ое|ою)$|обе$|три$|тре(?:х|м|мя)$|четыр|пят|шест|сем(?:ь|и|ью)$|восем|девят|десят"
    r"|\w*надцат|\w*дцат|сорок|девяност|сто$|ста$|сот|двест|трист|пятьсот|шестьсот|семьсот|восемьсот|девятьсот|тысяч"
    r"|пол(?:овин|ов|час|тор)|перв|втор|трет|четверт|седьм|восьм)")


def _polarity(word: str) -> tuple[int, int] | None:
    """(pair, +1 / -1) when `word` is one side of an `_OPPOSITES` pair."""
    for pair, (plus, minus) in enumerate(_SIDES):
        if plus.match(word):
            return pair, 1
        if minus.match(word):
            return pair, -1
    return None


def _protected(word: str) -> bool:
    """An action or a number: what makes a command a different command when it is the only thing one transcript has extra."""
    return _polarity(word) is not None or _NUMBER.match(word) is not None


def _misheard(a: str, b: str) -> bool:
    """Could two different words be one word heard twice? Never for different actions of one kind (opposite sides of an
    `_OPPOSITES` pair) or when either is a number: those are different commands, however alike they look."""
    first, second = _polarity(a), _polarity(b)
    if first is not None and second is not None and first != second:
        return False
    if _NUMBER.match(a) or _NUMBER.match(b):
        return False
    return SequenceMatcher(None, a, b).ratio() >= SIMILARITY


def same_utterance(a: str, b: str) -> bool:
    """True when two transcripts are one sentence as two microphones heard it: the same words in the same order, the wake word or
    the head or tail cut off in one transcript, or single words misheard (`_misheard`). Conservative: any other difference
    (the words in another order, another action, target or number, an action or a number only one transcript has) makes
    them different commands."""
    first, second = _words(a), _words(b)
    if not first or not second:
        return False
    short, long = sorted((first, second), key=len)
    for start in range(len(long) - len(short) + 1):
        if all(x == y or _misheard(x, y) for x, y in zip(short, long[start:])):
            extra = long[:start] + long[start + len(short):]
            if not any(_protected(word) for word in extra):
                return True
    return False


@dataclass(eq=False)
class Session:
    id: int
    opened: float
    closed: float | None = None
    text: str | None = None     # None: still listening or recognizing; "": nothing to act on (so far)
    level: float = 0.0          # voiced RMS of the raw audio: the closer the speaker, the larger
    verdict: str | None = None  # ACT / DUPLICATE once claimed
    committed: bool = False     # the winner's final has gone out: partners that hear the same words are duplicates
    winner: int | None = None   # the session that acted instead, for the log

    def overlaps(self, other: "Session") -> bool:
        return (other.opened < (math.inf if self.closed is None else self.closed)
                and self.opened < (math.inf if other.closed is None else other.closed))

    @property
    def pending(self) -> bool:
        return self.text is None and self.closed is None


@dataclass
class Arbiter:
    window: float = WINDOW_S
    grace: float = GRACE_S
    clock: Callable[[], float] = time.monotonic
    sessions: list[Session] = field(default_factory=list)
    _ids: "itertools.count[int]" = field(default_factory=lambda: itertools.count(1))
    _changed: asyncio.Condition | None = None

    def _cond(self) -> asyncio.Condition:
        if self._changed is None:
            self._changed = asyncio.Condition()
        return self._changed

    def open(self) -> Session:
        now = self.clock()
        self.sessions = [s for s in self.sessions if s.closed is None or now - s.closed < RETAIN_S]
        session = Session(next(self._ids), now)
        self.sessions.append(session)
        return session

    async def _notify(self) -> None:
        async with self._cond():
            self._cond().notify_all()

    async def close(self, session: Session) -> None:
        """The session is over. A winner that never committed gives the answer back first."""
        if session.verdict == ACT and not session.committed:
            self._give_back(session)
        session.closed = self.clock()
        await self._notify()

    async def abstain(self, session: Session) -> None:
        """The session's transcript was rejected or empty: partners stop waiting for it."""
        session.text = ""
        await self._notify()

    def listen(self, session: Session) -> None:
        """The session recognizes another cut (after a rejected one made it abstain): partners wait for its transcript again."""
        if session.verdict is None:
            session.text = None

    async def commit(self, session: Session) -> None:
        """The winner's final has gone out: the utterance is answered."""
        session.committed = True
        await self._notify()

    async def release(self, session: Session) -> None:
        """The winner's final could not go out: the utterance is not answered, a partner may take it."""
        self._give_back(session)
        await self._notify()

    @staticmethod
    def _give_back(session: Session) -> None:
        session.verdict, session.text, session.winner = None, "", None

    def partners(self, me: Session) -> list[Session]:
        return [s for s in self.sessions if s is not me and abs(s.opened - me.opened) <= self.window and me.overlaps(s)]

    @staticmethod
    def _best(sessions: list[Session]) -> Session:
        """The earliest-opened session whose voice is within LEVEL_TIE_DB of the loudest one."""
        def db(session: Session) -> float:
            return 20 * math.log10(max(session.level, 1.0))
        loudest = max(db(session) for session in sessions)
        return min((s for s in sessions if db(s) >= loudest - LEVEL_TIE_DB), key=lambda s: (s.opened, s.id))

    def _verdict(self, me: Session, pending_over: bool, commit_over: bool) -> str | None:
        """ACT / DUPLICATE once certain, None while the outcome may still change. DUPLICATE only once another session has
        committed to act: while the chosen winner has not, waiting is safe, giving up the answer is not."""
        partners = self.partners(me)
        acting = False
        for other in partners:
            if other.verdict == ACT and same_utterance(me.text, other.text):
                if other.committed:
                    me.winner = other.id
                    return DUPLICATE
                acting = True       # its final is on the way: it may still fail to go out
        if acting:
            return ACT if commit_over else None
        if not pending_over and any(other.pending for other in partners):
            return None
        # A rival is a session that may still act: one that is closed, or already decided, cannot take the answer from me.
        rivals = [other for other in partners if other.text and other.verdict is None and other.closed is None
                  and same_utterance(me.text, other.text)]
        best = self._best(rivals + [me])
        if best is me:
            return ACT
        me.winner = best.id
        return ACT if commit_over else None  # acting twice beats acting never

    async def claim(self, session: Session, text: str, level: float) -> str:
        """The session has a transcript to act on: ACT or DUPLICATE (another session answers the same utterance). Waits at
        most `grace` for a partner still recognizing and at most twice that for the chosen winner to commit. An ACT is
        followed by `commit` (the final went out) or `release` (it did not)."""
        session.text, session.level = text, level
        cond = self._cond()
        try:
            async with cond:
                cond.notify_all()
                began = self.clock()
                verdict = self._verdict(session, pending_over=False, commit_over=False)
                while verdict is None:
                    elapsed = self.clock() - began
                    # Wake at the grace deadline too: a partner that never reports must not cost the commit wait on top of the grace.
                    deadline = self.grace if elapsed < self.grace else 2 * self.grace
                    remaining = began + deadline - self.clock()
                    if remaining > 0:
                        try:
                            await asyncio.wait_for(cond.wait(), remaining)
                        except asyncio.TimeoutError:
                            pass
                    elapsed = self.clock() - began
                    verdict = self._verdict(session, pending_over=elapsed >= self.grace, commit_over=elapsed >= 2 * self.grace)
                session.verdict = verdict
                cond.notify_all()
        except BaseException:
            session.text = ""   # cancelled or failed before it could act: no partner may defer to this session
            raise
        return verdict
