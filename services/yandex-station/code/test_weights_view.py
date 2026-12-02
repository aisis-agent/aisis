"""How `trace.weights` (weighing.py, #277) reads in diagnostics (#278): the variants and the regime in the compact style of the correction
lines, through the one renderer that the Telegram clip post (clipfeed.trace_caption_lines) and the session page (trace_view.lines) share.

Every weight below is a FIXTURE shaped like weighing.Verdict.as_trace(), with invented phrases."""
import unittest

import clipfeed
import trace_view

STATUS = "какой кондиционер включён"
WEIGHTS = {"regime": "answer", "reason": "inform middle, coherent", "high": 0.7, "mode": "on",
           "variants": [{"text": "включи кондиционер", "percent": 54, "kind": "act"}, {"text": STATUS, "percent": 31, "kind": "inform"},
                        {"text": "какой кондиционер включил", "percent": 9, "kind": "inform"}, {"text": "шум", "percent": 6, "kind": "other"}]}


def trace(weights, **extra):
    return {"v": 1, "via": "turn", "text": "x", "layer": "grammar", "intent": "home.climate_status", "weights": weights, **extra}


def weights_text(weights):
    return [line for _, line in trace_view.weights_lines(weights)]


class WeightsLinesTests(unittest.TestCase):
    def test_a_consulted_record_shows_variants_through_the_alternatives_renderer_and_the_decision(self):
        lines = weights_text(WEIGHTS)
        self.assertEqual(lines[0], "🎚 варианты: «включи кондиционер» 54% · «какой кондиционер включён» 31%")
        self.assertEqual(lines[1], "ещё варианты: «какой кондиционер включил» 9% · «шум» 6%")
        self.assertEqual(lines[-1], "🎚 решение: ответ без вопроса · высокий вес от 70%")

    def test_a_very_high_single_reading_is_hidden(self):
        record = {"regime": "proceed", "reason": "act high", "high": 0.7, "variants": [{"text": "включи свет", "percent": 96, "kind": "act"},
                                                                                     {"text": "шум", "percent": 4, "kind": "other"}]}
        self.assertEqual(trace_view.weights_lines(record), [])

    def test_a_proceed_below_high_is_shown(self):
        record = {"regime": "proceed", "reason": "other: the brain", "high": 0.7, "variants": [{"text": "привет", "percent": 55, "kind": "other"}]}
        self.assertTrue(weights_text(record)[0].startswith("🎚 варианты: «привет» 55%"))

    def test_a_shadow_question_is_marked_as_not_asked(self):
        record = {**WEIGHTS, "regime": "confirm", "mode": "shadow", "question": "Включить кондиционер?"}
        lines = weights_text(record)
        self.assertIn("❓ вопрос не задан (теневой режим): «Включить кондиционер?»", lines)
        self.assertIn("🎚 решение: подтверждение · высокий вес от 70% (теневой режим)", lines)

    def test_malformed_records_never_raise(self):
        for bad in (None, "x", [], {"variants": "x"}, {"regime": 3, "variants": [None, {"text": 5}]}, {"regime": "answer", "high": "a", "variants": [{"text": "а", "percent": "много"}]}):
            trace_view.weights_lines(bad)

    def test_no_line_is_spoken_text_or_blames_an_actor(self):
        for line in weights_text(WEIGHTS):
            self.assertNotRegex(line.lower(), r"колонк|я не|не умею")


class OneRendererTests(unittest.TestCase):
    def test_the_trace_lines_carry_the_weights_and_the_clip_post_reuses_them(self):
        record = trace(WEIGHTS)
        self.assertIn("🎚 варианты: «включи кондиционер» 54% · «какой кондиционер включён» 31%", trace_view.lines(record))
        clip = {"status": "sent", "transcript": "x"}
        ranked = clipfeed.trace_caption_lines(clip, [record])
        self.assertIn("🎚 варианты: «включи кондиционер» 54% · «какой кондиционер включён» 31%", [line for _, line in ranked])

    def test_the_correction_alternatives_are_not_printed_twice(self):
        correction = {"decision": "none", "reason": "agree", "heard": "x", "nbest": [{"text": "включи свет", "percent": 90}, {"text": "шум", "percent": 10}]}
        shown = trace_view.lines(trace(WEIGHTS, correction=correction))
        self.assertEqual([line for line in shown if line.lstrip("🎚 ").startswith("варианты")].__len__(), 1)
        hidden = trace_view.lines(trace({**WEIGHTS, "regime": "proceed", "variants": [{"text": "включи свет", "percent": 96, "kind": "act"}]}, correction=correction))
        self.assertTrue(any(line.startswith("варианты: «включи свет» 90%") for line in hidden))


if __name__ == "__main__":
    unittest.main()
