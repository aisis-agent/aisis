"""The weighing layer through the router (#277, #276): AISIS_INFORM off / shadow / on over fake alternatives and the fake core of
test_correction. Pins that `off` leaves every question and run byte for byte as it was, that `shadow` traces `weights` and the question it
would ask and speaks nothing, and that with `on` a doubtful action is confirmed (nothing runs without a spoken «да») and a read-only
reading is answered without a question."""
import utterance_trace
import test_correction as tc

AC = "включи кондиционер"
STATUS = "какой кондиционер включён"


class InformSetup(tc.Setup):
    inform = "on"

    def setUp(self):
        super().setUp()
        self.router.inform_mode = self.inform

    def doubtful_ac(self):
        """The spotter heard «включи кондиционер»; the second opinion gives it half the mass, the rest is nobody's words."""
        self.store.put("st1", AC, (AC, 0.5), ("шум шум шум", 0.3), ("гул гул", 0.2))

    async def traced(self, text, path="hook"):
        trace = utterance_trace.start("hook" if path == "hook" else "turn", text, "st1")
        try:
            route = await (self.hook if path == "hook" else self.turn)(text)
        finally:
            utterance_trace.end(trace)
        return route, trace.data

    def ac_calls(self):
        return [c for c in self.ha.calls if c[0] == "ha.climate"]


class OffTests(InformSetup):
    inform = "off"

    async def test_off_runs_the_doubtful_phrase_as_before_and_writes_no_weights(self):
        self.doubtful_ac()
        route, data = await self.traced(AC, "turn")
        self.assertEqual(len(self.ac_calls()), 1)
        self.assertNotIn("weights", data)
        self.assertEqual(route.intent, "climate.set")

    async def test_off_leaves_the_engines_question_unchanged(self):
        self.light()
        route = await self.hook("включи свет")
        self.assertEqual(route.text, "Мне послышалось «включи свет». Вы имели в виду «выключи свет»?")


class ShadowTests(InformSetup):
    inform = "shadow"

    async def test_shadow_traces_weights_and_the_question_and_runs_the_phrase_as_before(self):
        self.doubtful_ac()
        route, data = await self.traced(AC, "turn")
        self.assertEqual(len(self.ac_calls()), 1)               # speaks nothing new: the old path ran it
        self.assertEqual(route.intent, "climate.set")
        self.assertEqual(data["weights"]["regime"], "confirm")
        self.assertEqual(data["weights"]["mode"], "shadow")
        self.assertEqual(data["weights"]["variants"][0], {"text": AC, "percent": 50, "kind": "act"})
        self.assertEqual(data["weights"]["question"], "Включить кондиционер?")
        self.assertIsNone(self.state())

    async def test_shadow_with_the_engine_in_shadow_also_speaks_nothing_in_on(self):
        self.mode = "shadow"
        self.setUp()
        self.router.inform_mode = "on"
        self.doubtful_ac()
        route, data = await self.traced(AC, "turn")
        self.assertEqual(len(self.ac_calls()), 1)
        self.assertIsNone(self.state())
        self.assertEqual(data["weights"]["regime"], "confirm")

    async def test_shadow_answers_nothing_for_a_status_reading(self):
        self.store.put("st1", "кхм кондиционер", (STATUS, 0.45), ("кхм кондиционер", 0.3), ("шум", 0.25))
        route, data = await self.traced("кхм кондиционер", "turn")
        self.assertEqual(data["weights"]["regime"], "answer")
        self.assertEqual(self.ha.calls, [])

    async def test_no_evidence_writes_no_weights(self):
        route, data = await self.traced(AC)
        self.assertNotIn("weights", data)


class OnTests(InformSetup):
    async def test_a_doubtful_act_is_confirmed_and_nothing_runs_without_a_yes(self):
        for path in tc.PATHS:
            self.setUp()
            self.doubtful_ac()
            route = await (self.hook if path == "hook" else self.turn)(AC)
            self.assertEqual((route.text, route.listen, route.context, route.intent), ("Включить кондиционер?", True, True, "repair.ask"), path)
            self.assertEqual((self.state(), self.ac_calls()), ("awaiting_confirm", []), path)

    async def test_yes_runs_the_heard_phrase_through_the_normal_route(self):
        self.doubtful_ac()
        await self.turn(AC)
        self.store.put("st1", "да", ("да", 0.95), ("ага", 0.05))
        route = await self.turn("да")
        self.assertEqual(len(self.ac_calls()), 1)
        self.assertTrue(route.text.startswith("Хорошо, включи кондиционер"), route.text)
        self.assertIsNone(self.state())

    async def test_no_asks_what_to_do_instead_and_never_a_bare_repeat(self):
        self.doubtful_ac()
        await self.turn(AC)
        route = await self.turn("нет")
        self.assertEqual(self.ac_calls(), [])
        self.assertEqual(route.text, "Тогда что сделать?")
        self.assertNotIn("повтор", route.text.lower())
        self.assertEqual(self.state(), "awaiting_repeat")

    async def test_a_sure_phrase_is_not_asked_about(self):
        self.store.put("st1", AC, (AC, 1.0))
        route = await self.turn(AC)
        self.assertEqual(len(self.ac_calls()), 1)
        self.assertIsNone(self.state())

    async def test_a_risky_act_with_a_rival_reading_is_left_to_the_engines_own_question(self):
        self.store.put("st1", AC, (AC, 0.6), ("включи свет", 0.4))
        route = await self.turn(AC)
        self.assertNotEqual(route.text, "Включить кондиционер?")
        self.assertEqual(self.ac_calls(), [])

    async def test_an_emergency_alternative_vetoes_the_confirmation(self):
        self.store.put("st1", AC, (AC, 0.5), ("помогите пожар", 0.5))
        route = await self.turn(AC)
        self.assertIsNone(self.state())

    async def test_a_status_reading_on_top_is_answered_without_a_question(self):
        self.store.put("st1", "кхм кондиционер", (STATUS, 0.45), ("кхм кондиционер", 0.3), ("шум", 0.25))
        route, data = await self.traced("кхм кондиционер", "turn")
        self.assertEqual(route.text, "Готово.")
        self.assertEqual([c[0] for c in self.ha.calls], ["ha.climate_status"])
        self.assertIsNone(self.state())
        self.assertEqual(data["weights"]["regime"], "answer")

    async def test_an_incoherent_status_answer_is_not_spoken(self):
        self.store.put("st1", "кхм кондиционер", (STATUS, 0.45), ("включи свет", 0.4), ("шум", 0.15))
        route = await self.turn("кхм кондиционер")
        self.assertEqual(self.ha.calls, [])
        self.assertNotEqual(route.text, "Готово.")

    async def test_an_answer_is_not_a_percentage(self):
        self.store.put("st1", "кхм кондиционер", (STATUS, 0.45), ("кхм кондиционер", 0.3), ("шум", 0.25))
        route = await self.turn("кхм кондиционер")
        self.assertNotRegex(route.text, r"\d|%")
