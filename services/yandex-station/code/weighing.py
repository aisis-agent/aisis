"""The weighted-answer policy of the speaker (spec 150 §6, #277): from the alternatives of one utterance, what to do with the top reading.

Pure and deterministic: no I/O, no clock, and no way to run an action. The caller hands in the primary text, the gateway's second opinion
(`NBest`: text, `posterior`, `fit` per listed reading), the grammar's classifier and the core's `Policy`; the answer is a `Verdict` the router
traces and, in mode `on`, acts on: `answer` (a read-only reading, spoken without a question), `confirm` (an act reading with a low weight and
no rival: «Включить кондиционер?»), or the engine's own `ask` / `relisten`; `proceed` and `none` leave the normal route alone.

Readings are the grammar's reading of each alternative (and of the primary), pooled by `correction.action_key` with their posteriors summed.
Text that no grammar rule reads is noise: it stays in the variants of the debug line but never competes for the top (unless it is the
primary itself, which the brain answers). Thresholds come from the core's policy, nothing is invented here: `HIGH = max(primary_weak,
1 - ask_floor)`, and a reading that is a risky act (outside `correction.SAFE_EXECUTORS`) switches the whole utterance to the engine's
any-doubt thresholds. No percentage is ever spoken; they exist for the trace.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import Any, Callable

from correction import SAFE_EXECUTORS, action_key, executors_of
from intent_grammar import Decision

MODES = ("off", "shadow", "on")
EPS = 1e-9

# Read-only executors: answering them changes nothing, so a doubtful hearing may be answered instead of asked about.
INFORM_EXECUTORS = frozenset(("ha.climate_status", "ha.state_report", "clock.say", "clock.date", "timer.remaining", "skill.weather",
                              "skill.math", "skill.capabilities", "speaker.volume_query"))

INFORM, ACT, OTHER = "inform", "act", "other"
PROCEED, ANSWER, ASK, CONFIRM, RELISTEN, NONE = "proceed", "answer", "ask", "confirm", "relisten", "none"

_SUBJECT_PREFIXES = (("ha.climate", "climate"), ("ha.light", "light"), ("timer.", "time"), ("alarm.", "time"), ("reminder.", "time"),
                     ("clock.", "clock"), ("skill.weather", "weather"), ("skill.math", "math"), ("skill.capabilities", "capabilities"),
                     ("speaker.volume", "volume"), ("ha.state_report", "home"))


@dataclass(frozen=True)
class Reading:
    text: str                       # the wording (the best-weighted one of the pooled alternatives)
    key: str                        # correction.action_key(decision); "other:<text>" for a text that is no action
    kind: str                       # inform | act | other
    subject: str | None             # climate, time, weather, light, ...
    weight: float                   # pooled posterior, 0..1
    risky: bool                     # an act outside correction.SAFE_EXECUTORS
    decision: Decision | None


@dataclass(frozen=True)
class Verdict:
    regime: str                     # proceed | answer | ask | confirm | relisten | none
    top: Reading | None
    readings: tuple[Reading, ...]   # all, by weight descending: the debug line
    high: float                     # the HIGH of §6.3 for this utterance (risky: 1.0)
    reason: str                     # why this regime (trace)

    def as_trace(self) -> dict[str, Any]:
        """`trace.weights`: the regime, its reason, the threshold and the variants (percent is for diagnostics, never spoken)."""
        return {"regime": self.regime, "reason": self.reason, "high": round(self.high, 2),
                "variants": [{"text": r.text, "percent": round(100 * r.weight), "kind": r.kind} for r in self.readings]}


def high_of(policy: Any) -> float:
    """A top reading with at least this weight leaves less than `ask_floor` to every other reading together: the engine could never have asked."""
    return max(policy.primary_weak, 1.0 - policy.ask_floor)


def risky_policy(policy: Any) -> Any:
    """The engine's thresholds for a risky action: every doubt is a question."""
    return dataclasses.replace(policy, ask_floor=policy.cue_floor, primary_weak=1.0, margin_max=1.0)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]|_", " ", text.lower().replace("ё", "е")).split())


def _readable(decision: Decision | None) -> bool:
    """The decision is an action or a query the normal route would carry out (not a guess, a canned line, a reprompt or the dialog's own reply)."""
    return (decision is not None and not decision.fuzzy and decision.tier in ("execute", "query") and action_key(decision) is not None
            and not any(e.startswith("repair.") for e in executors_of(decision)))


def _subject(executor: str) -> str:
    return next((name for prefix, name in _SUBJECT_PREFIXES if executor.startswith(prefix)), executor.partition(".")[0])


def _kind_of(decision: Decision) -> tuple[str, str | None, bool]:
    executors = executors_of(decision)
    subjects = {_subject(e) for e in executors}
    subject = next(iter(subjects)) if len(subjects) == 1 else "mixed"
    if executors <= INFORM_EXECUTORS:
        return INFORM, subject, False
    return ACT, subject, not executors <= SAFE_EXECUTORS


def _alternatives(primary: str, nbest: Any, garbled_fit: float) -> list[tuple[str, float]]:
    """(text, posterior) of the listed readings that are not garbled, the primary first (weight 0 when the second opinion did not list it)."""
    listed = [(h.text, float(h.posterior)) for h in nbest.hypotheses if h.fit is None or h.fit >= garbled_fit]
    own = sum(weight for text, weight in listed if _norm(text) == _norm(primary))
    return [(primary, own)] + [(text, weight) for text, weight in listed if _norm(text) != _norm(primary)]


def _pool(primary: str, nbest: Any, classify: Callable[[str], Decision | None], policy: Any) -> tuple[list[Reading], set[str]]:
    """Readings by weight descending and the keys that may be the top (a text the grammar reads, or the primary itself)."""
    pooled: dict[str, list[Any]] = {}   # key -> [text, best single weight, summed weight, decision, eligible]
    for index, (text, weight) in enumerate(_alternatives(primary, nbest, policy.garbled_fit)):
        decision = classify(text)
        readable = _readable(decision)
        key = action_key(decision) if readable else "other:" + _norm(text)
        slot = pooled.setdefault(key, [text, -1.0, 0.0, decision if readable else None, readable or index == 0])
        slot[2] += weight
        if weight > slot[1]:
            slot[0], slot[1] = text, weight
    readings = []
    for key, (text, _best, weight, decision, _eligible) in pooled.items():
        kind, subject, risky = _kind_of(decision) if decision is not None else (OTHER, None, False)
        readings.append(Reading(text, key, kind, subject, min(weight, 1.0), risky, decision))
    readings.sort(key=lambda r: -r.weight)   # stable: the primary, inserted first, wins a tie
    return readings, {key for key, slot in pooled.items() if slot[4]}


def weigh(primary: str, nbest: Any | None, classify: Callable[[str], Decision | None], policy: Any) -> Verdict:
    """The regime for the utterance. `none`: no second opinion, nothing to weigh. Never executes anything."""
    if nbest is None or not nbest.hypotheses:
        return Verdict(NONE, None, (), high_of(policy), "no evidence")
    readings, eligible = _pool(primary, nbest, classify, policy)
    risky = any(r.risky and r.weight >= policy.cue_floor - EPS for r in readings)
    used = risky_policy(policy) if risky else policy
    high, floor = high_of(used), used.ask_floor
    contenders = [r for r in readings if r.key in eligible]
    top = contenders[0]
    if top.kind == OTHER:
        return Verdict(PROCEED, top, tuple(readings), high, "other: the brain")
    if top.weight < floor - EPS:
        return Verdict(RELISTEN, top, tuple(readings), high, f"{top.kind} below the floor")
    if top.weight >= high - EPS:
        note = "" if top.text == primary or _norm(top.text) == _norm(primary) else ", not the primary: the engine confirms"
        return Verdict(ANSWER if top.kind == INFORM else PROCEED, top, tuple(readings), high, f"{top.kind} high{note}")
    plausible = [r for r in contenders[1:] if r.weight >= floor - EPS]
    if top.kind == ACT:
        rivals = [r for r in plausible if r.kind in (ACT, INFORM)]
        return Verdict(ASK if rivals else CONFIRM, top, tuple(readings), high, "act middle, rival reading" if rivals else "act middle, no rival")
    clash = next((r for r in plausible if not _coherent(top, r)), None)
    if clash is not None:
        return Verdict(ASK, top, tuple(readings), high, f"inform middle, incoherent with «{clash.text}»")
    return Verdict(ANSWER, top, tuple(readings), high, "inform middle, coherent")


def _coherent(top: Reading, other: Reading) -> bool:
    """The informative answer for `top` cannot mislead under the plausible reading `other` (spec §6.4): no action in it, or the same subject
    asked for by another executor (a state answer is useful there). The same executor with other arguments is another answer."""
    if other.kind == OTHER:
        return True
    return other.subject == top.subject and other.key.partition("|")[0] != top.key.partition("|")[0]
