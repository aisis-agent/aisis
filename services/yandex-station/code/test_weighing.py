"""The weighted-answer policy (weighing.py, spec 150 §6) over fake alternatives: pooling, the regime table cell by cell, the coherence
rule, the risky thresholds, and that no regime runs anything (the module has no way to: it is given a classifier and nothing else)."""
import unittest
from dataclasses import dataclass, replace

import weighing
from intent_grammar import Decision


@dataclass(frozen=True)
class Hyp:
    text: str
    posterior: float
    fit: float | None = 0.9


@dataclass(frozen=True)
class NB:
    hypotheses: tuple


@dataclass(frozen=True)
class Policy:
    ask_floor: float = 0.30
    primary_weak: float = 0.60
    margin_max: float = 0.35
    garbled_fit: float = 0.35
    cue_floor: float = 0.05
    max_words: int = 8


def read(intent, executor, args=None, tier="execute"):
    return Decision(intent=intent, tier=tier, slots={}, action={"executor": executor, "args": args or {}}, reply=None, labels=(),
                    confidence=1.0, fuzzy=False, pattern=1, text="")


STATUS = read("home.climate_status", "ha.climate_status")
AC_ON = read("climate.set", "ha.climate", {"power": "on"})
AC_OFF = read("climate.set", "ha.climate", {"power": "off"})
LIGHT_ON = read("light.on", "ha.light", {"state": "on"})
LIGHT_OFF = read("light.off", "ha.light", {"state": "off"})
WEATHER = read("skill.weather", "skill.weather", {"mode": "today"})
WEATHER_TOMORROW = read("skill.weather", "skill.weather", {"mode": "tomorrow"})
TIMER_5 = read("timer.start", "timer.start", {"seconds": 300})
TIMER_15 = read("timer.start", "timer.start", {"seconds": 900})
CHAT = read("smalltalk.hello", "dialog.say", tier="canned")

PHRASES = {
    "какой кондиционер включён": STATUS, "кондиционер на втором этаже": STATUS,
    "включи кондиционер": AC_ON, "выключи кондиционер": AC_OFF,
    "включи свет": LIGHT_ON, "выключи свет": LIGHT_OFF,
    "какая погода": WEATHER, "какая погода завтра": WEATHER_TOMORROW,
    "поставь таймер на пять минут": TIMER_5, "поставь таймер на пятнадцать минут": TIMER_15,
    "привет": CHAT,
}


def classify(text):
    return PHRASES.get(text.lower().strip(" .?!"))


def run(primary, *pairs, policy=Policy()):
    return weighing.weigh(primary, NB(tuple(Hyp(t, p) for t, p in pairs)), classify, policy)


class PoolingTests(unittest.TestCase):
    def test_wordings_of_one_action_are_one_reading_with_the_summed_weight(self):
        verdict = weighing.weigh("включи свет", NB((Hyp("включи свет", 0.4), Hyp("Включи свет.", 0.3), Hyp("выключи свет", 0.3))), classify, Policy())
        self.assertEqual([(r.key.split("|")[0], round(r.weight, 2)) for r in verdict.readings], [("ha.light", 0.7), ("ha.light", 0.3)])
        self.assertEqual(verdict.top.text, "включи свет")

    def test_a_garbled_alternative_is_dropped_from_the_pool(self):
        nbest = NB((Hyp("включи свет", 0.5), Hyp("выключи свет", 0.5, fit=0.1)))
        verdict = weighing.weigh("включи свет", nbest, classify, Policy())
        self.assertEqual(len(verdict.readings), 1)

    def test_text_nobody_reads_is_an_other_reading_that_does_not_pool_with_other_noise(self):
        verdict = run("кхм", ("абв", 0.3), ("где", 0.3), ("включи свет", 0.4))
        self.assertEqual([r.kind for r in verdict.readings].count("other"), 3)   # the primary and two noise wordings
        self.assertEqual(verdict.top.kind, "act")

    def test_no_evidence_is_the_none_regime(self):
        self.assertEqual(weighing.weigh("включи свет", None, classify, Policy()).regime, "none")
        self.assertEqual(weighing.weigh("включи свет", NB(()), classify, Policy()).regime, "none")

    def test_kinds_and_subjects(self):
        verdict = run("x", ("какой кондиционер включён", 0.3), ("включи кондиционер", 0.2), ("включи свет", 0.2), ("привет", 0.3))
        by = {r.text: (r.kind, r.subject, r.risky) for r in verdict.readings}
        self.assertEqual(by["какой кондиционер включён"], ("inform", "climate", False))
        self.assertEqual(by["включи кондиционер"], ("act", "climate", True))
        self.assertEqual(by["включи свет"], ("act", "light", False))
        self.assertEqual(by["привет"][0], "other")


class RegimeTableTests(unittest.TestCase):
    """One case per cell of spec §6.4 (top reading by kind x weight band)."""

    def test_inform_high_answers(self):
        verdict = run("какой кондиционер включён", ("какой кондиционер включён", 0.8), ("включи кондиционер", 0.2))
        self.assertEqual(verdict.regime, "answer")

    def test_inform_middle_coherent_answers(self):
        verdict = run("x", ("какой кондиционер включён", 0.31), ("включи кондиционер", 0.2), ("какой-то шум", 0.1))
        self.assertEqual((verdict.regime, verdict.top.kind), ("answer", "inform"))

    def test_inform_middle_incoherent_asks(self):
        verdict = run("x", ("какой кондиционер включён", 0.4), ("какая погода", 0.35))
        self.assertEqual(verdict.regime, "ask")

    def test_inform_low_relistens(self):
        verdict = run("x", ("какой кондиционер включён", 0.2), ("шум", 0.1))
        self.assertEqual(verdict.regime, "relisten")

    def test_act_high_proceeds(self):
        verdict = run("включи свет", ("включи свет", 0.8), ("выключи свет", 0.2))
        self.assertEqual(verdict.regime, "proceed")

    def test_act_middle_with_a_rival_act_asks(self):
        verdict = run("включи свет", ("включи свет", 0.5), ("выключи свет", 0.4))
        self.assertEqual(verdict.regime, "ask")

    def test_act_middle_without_a_rival_confirms(self):
        verdict = run("включи свет", ("включи свет", 0.5), ("шум", 0.3), ("гул", 0.2))
        self.assertEqual(verdict.regime, "confirm")
        self.assertEqual(verdict.top.text, "включи свет")

    def test_act_low_relistens(self):
        verdict = run("включи свет", ("включи свет", 0.25), ("шум", 0.4), ("гул", 0.35))
        self.assertEqual(verdict.regime, "relisten")

    def test_other_is_the_brains_in_every_band(self):
        for weight in (0.8, 0.5, 0.1):
            self.assertEqual(run("привет", ("привет", weight), ("включи свет", 0.05)).regime, "proceed", weight)

    def test_the_primary_without_evidence_weight_is_not_the_top(self):
        verdict = run("включи свет", ("выключи свет", 0.9), ("включи свет", 0.1))
        self.assertEqual((verdict.regime, verdict.top.text), ("proceed", "выключи свет"))   # the engine still confirms a top that is not the primary
        self.assertIn("not the primary", verdict.reason)


class CoherenceTests(unittest.TestCase):
    def test_same_key_pooled_answers(self):
        verdict = run("x", ("какой кондиционер включён", 0.35), ("какой кондиционер включён?", 0.3), ("шум", 0.2))
        self.assertEqual(verdict.regime, "answer")

    def test_same_subject_act_is_coherent_with_the_status(self):
        verdict = run("x", ("какой кондиционер включён", 0.45), ("выключи кондиционер", 0.4))
        self.assertEqual(verdict.regime, "answer")

    def test_different_subject_is_incoherent(self):
        verdict = run("x", ("какой кондиционер включён", 0.45), ("включи свет", 0.4))
        self.assertEqual(verdict.regime, "ask")
        self.assertIn("incoherent", verdict.reason)

    def test_same_executor_with_other_arguments_is_incoherent(self):
        verdict = run("x", ("какая погода", 0.5), ("какая погода завтра", 0.4))
        self.assertEqual(verdict.regime, "ask")

    def test_an_other_reading_is_harmless(self):
        verdict = run("x", ("какой кондиционер включён", 0.4), ("привет", 0.35))
        self.assertEqual(verdict.regime, "answer")

    def test_a_weak_reading_below_the_floor_does_not_matter(self):
        verdict = run("x", ("какой кондиционер включён", 0.4), ("включи свет", 0.1), ("шум", 0.5))
        self.assertEqual(verdict.regime, "answer")


class RiskyTests(unittest.TestCase):
    def test_risky_act_asks_on_any_doubt(self):
        verdict = run("включи кондиционер", ("включи кондиционер", 0.9), ("шум", 0.1))
        self.assertEqual((verdict.regime, verdict.high), ("confirm", 1.0))

    def test_risky_act_with_a_small_rival_asks(self):
        verdict = run("включи кондиционер", ("включи кондиционер", 0.9), ("выключи кондиционер", 0.06))
        self.assertEqual(verdict.regime, "ask")

    def test_risky_act_certain_proceeds(self):
        self.assertEqual(run("включи кондиционер", ("включи кондиционер", 1.0)).regime, "proceed")

    def test_risky_act_below_the_cue_floor_relistens(self):
        self.assertEqual(run("включи кондиционер", ("включи кондиционер", 0.04), ("шум", 0.96)).regime, "relisten")

    def test_a_safe_act_keeps_the_base_thresholds(self):
        verdict = run("включи свет", ("включи свет", 0.75), ("шум", 0.25))
        self.assertEqual((verdict.regime, verdict.high), ("proceed", 0.7))

    def test_timers_are_risky(self):
        verdict = run("поставь таймер на пять минут", ("поставь таймер на пять минут", 0.5), ("поставь таймер на пятнадцать минут", 0.4))
        self.assertEqual((verdict.regime, verdict.top.risky), ("ask", True))

    def test_high_is_derived_from_the_policy(self):
        self.assertAlmostEqual(weighing.high_of(Policy()), 0.7)
        self.assertAlmostEqual(weighing.high_of(replace(Policy(), primary_weak=0.9)), 0.9)


class TraceTests(unittest.TestCase):
    def test_the_record_has_variants_regime_and_no_decision_objects(self):
        record = run("x", ("какой кондиционер включён", 0.31), ("включи кондиционер", 0.54)).as_trace()
        self.assertEqual(set(record), {"regime", "reason", "high", "variants"})
        self.assertEqual(record["variants"][0], {"text": "включи кондиционер", "percent": 54, "kind": "act"})


if __name__ == "__main__":
    unittest.main()
