"""The fast tier in the adapter: shadow never changes or delays a reply, `on` acts only for the classes the owner named, a follow-up of a
strong-brain exchange or a brain question stays with the brain, any failure costs nothing."""
import asyncio
import sqlite3
import time
import tempfile
import unittest
from unittest.mock import AsyncMock

import fast_tier
import jev
from adapter import Adapter

GARBLED_PHRASE = "ляля тополя ляля ляля ляля"
GARBLED_LINE = f"Прозвучало «{GARBLED_PHRASE}», но что сделать, не ясно."
BANTER_PHRASE = "ты мне нравишься"
COMMAND_PHRASE = "зажгите люстру"   # a command word that names nothing the deterministic layer or the clarifier can offer
KEY = "csk-test-only-secret"


class Scripted:
    def __init__(self, answers=None, raises=None, delay=0.0):
        self.answers, self.raises, self.delay, self.calls = list(answers or []), raises, delay, []

    async def __call__(self, url, headers, body):
        self.calls.append(body["messages"][1]["content"])
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises is not None:
            raise self.raises
        return 200, {"choices": [{"message": {"content": self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]}}]}


class AdapterFastTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.shadow_db = self.dir.name + "/fast-shadow.sqlite3"
        self.env = {"AISIS_ALLOWED_STATIONS": "st1", "AISIS_STATE_DB": self.dir.name + "/adapter.sqlite3", "AISIS_MEMORY": "0",
                    "AISIS_UTTERANCE_TRACE": "off", "AISIS_CHATGPT_COMMAND": "[]", "AISIS_ADAPTER_TOKEN": "test-only-token",
                    "AISIS_HA_ACTIONS": "off", "AISIS_FAST_SHADOW_DB": self.shadow_db}

    async def adapter(self, mode="on", act="garbled,banter", post=None, **extra):
        adapter = Adapter({**self.env, "AISIS_FAST_TIER": mode, "AISIS_FAST_ACT": act, **extra})
        adapter.turn = AsyncMock(return_value="ответ мозга")
        adapter.skills = AsyncMock()
        adapter.skills.answer.return_value = None
        if adapter.intents is not None:
            adapter.intents.skills = None
        if post is not None:
            adapter.fast = fast_tier.FastTier(post, KEY)
        return adapter

    async def sent(self, adapter, text, station="st1"):
        ws = AsyncMock()
        ws.closed = False
        await adapter._process_turn(ws, {"text": text, "metadata": {"stationId": station}})
        await asyncio.gather(*adapter.fast_pending)   # the shadow log's write
        return ws.send_json.await_args.args[0]["data"]

    async def spoken(self, adapter, text, station="st1"):
        return (await self.sent(adapter, text, station))["text"]

    def rows(self):
        return sqlite3.connect(self.shadow_db).execute("SELECT text,kind,reason,candidate,brain_reply,brain_unheard FROM fast_shadow").fetchall()

    async def test_off_by_default_and_without_a_key_nothing_changes(self):
        adapter = await self.adapter(mode="off")
        self.assertIsNone(adapter.fast)
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")
        keyless = Adapter({**self.env, "AISIS_FAST_TIER": "on"})
        self.assertEqual((keyless.fast, keyless.fast_settings.mode), (None, "on"))   # no key: never active, whatever the mode says

    async def test_shadow_decides_beside_the_brain_and_logs_both_texts_privately(self):
        post = Scripted(["Отлично, а у тебя?"])
        adapter = await self.adapter(mode="shadow", post=post)
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")
        adapter.turn.assert_awaited_once()
        self.assertEqual(self.rows(), [(BANTER_PHRASE, "banter", "model", "Отлично, а у тебя?", "ответ мозга", 0)])

    async def test_shadow_records_that_the_brain_gave_up_when_the_model_said_garbled(self):
        adapter = await self.adapter(mode="shadow", post=Scripted(["GARBLED"]))
        adapter.turn.return_value = "Повтори?"
        await self.sent(adapter, GARBLED_PHRASE)
        self.assertEqual(self.rows()[0][1:3] + self.rows()[0][5:], ("garbled", "model", 1))

    async def test_shadow_waits_for_nobody_a_slow_model_does_not_delay_the_reply(self):
        adapter = await self.adapter(mode="shadow", post=Scripted(["Привет!"], delay=5.0))
        adapter.fast.timeout = 10
        started = asyncio.get_running_loop().time()
        ws = AsyncMock()
        ws.closed = False
        await adapter._process_turn(ws, {"text": BANTER_PHRASE, "metadata": {"stationId": "st1"}})
        self.assertLess(asyncio.get_running_loop().time() - started, 1.0)
        self.assertEqual(ws.send_json.await_args.args[0]["data"]["text"], "ответ мозга")
        for task in adapter.fast_pending:
            task.cancel()
        await asyncio.gather(*adapter.fast_pending, return_exceptions=True)

    async def test_on_with_no_class_named_is_shadow(self):
        adapter = await self.adapter(mode="on", act="", post=Scripted(["Привет!"]))
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")
        self.assertFalse(adapter.fast_settings.acts)
        self.assertEqual(sqlite3.connect(self.shadow_db).execute("SELECT mode FROM fast_shadow").fetchall(), [("shadow",)])   # the label is what the tier did

    async def test_a_garbled_phrase_gets_the_clarifier_and_the_brain_is_not_called(self):
        adapter = await self.adapter(post=Scripted(["GARBLED"]))
        sent = await self.sent(adapter, GARBLED_PHRASE)
        self.assertEqual((sent["text"], sent["shouldListen"]), (GARBLED_LINE, True))
        adapter.turn.assert_not_awaited()
        self.assertEqual(self.rows()[0][:3], (GARBLED_PHRASE, "garbled", "model"))

    async def test_a_second_garbled_phrase_within_the_minute_goes_to_the_brain(self):
        adapter = await self.adapter(post=Scripted(["GARBLED"]))
        await self.sent(adapter, GARBLED_PHRASE)
        self.assertEqual(await self.spoken(adapter, GARBLED_PHRASE), "ответ мозга")   # the grammar's one reprompt a minute (cooldown)

    async def test_banter_is_spoken_from_the_model_and_the_brain_is_not_called(self):
        adapter = await self.adapter(post=Scripted(["Бодро, а у тебя?"]))
        sent = await self.sent(adapter, BANTER_PHRASE)
        self.assertEqual((sent["text"], sent["shouldListen"]), ("Бодро, а у тебя?", False))
        adapter.turn.assert_not_awaited()
        self.assertTrue(adapter.intents.asked_a_question("st1"))   # the question it asked is answered by the brain next

    async def test_the_classes_are_separate_switches(self):
        adapter = await self.adapter(act="garbled", post=Scripted(["Привет!"]))
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")   # banter decided, not acted on
        adapter = await self.adapter(act="banter", post=Scripted(["GARBLED"]))
        self.assertEqual(await self.spoken(adapter, GARBLED_PHRASE), "ответ мозга")

    async def test_a_command_nobody_implements_gets_the_clarifier_and_the_brain_is_not_called(self):
        adapter = await self.adapter(act="command", post=Scripted(["COMMAND"]))
        sent = await self.sent(adapter, COMMAND_PHRASE)
        self.assertTrue(sent["text"].startswith(f"Прозвучало «{COMMAND_PHRASE}»"))
        adapter.turn.assert_not_awaited()
        self.assertEqual(self.rows()[0][1], "command")

    async def test_escalate_goes_to_the_brain(self):
        adapter = await self.adapter(post=Scripted(["ESCALATE"]))
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")
        adapter.turn.assert_awaited_once()

    async def test_after_a_strong_brain_answer_banter_stays_with_the_brain_for_two_minutes(self):
        adapter = await self.adapter(post=Scripted(["Привет!"]))
        adapter.fast_strong_at["st1"] = time.monotonic() - 30
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")
        adapter.fast_strong_at["st1"] = time.monotonic() - fast_tier.STICKY_S - 1
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "Привет!")

    async def test_a_brain_answer_starts_the_sticky_window(self):
        adapter = await self.adapter(post=Scripted(["ESCALATE", "Привет!"]))
        await self.spoken(adapter, "расскажи шутку")
        self.assertIn("st1", adapter.fast_strong_at)
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")

    async def test_a_short_answer_to_a_brain_question_is_not_the_fast_tiers(self):
        adapter = await self.adapter(post=Scripted(["GARBLED"]))
        adapter.intents.brain_asked["st1"] = adapter.intents.monotonic()
        self.assertEqual(await self.spoken(adapter, "про собак"), "ответ мозга")

    async def test_a_follow_up_within_two_minutes_of_a_brain_answer_stays_with_the_brain_whatever_class_the_model_names(self):
        for token in ("GARBLED", "COMMAND"):
            with self.subTest(token):
                adapter = await self.adapter(act="garbled,command,banter", post=Scripted([token]))
                adapter.fast_strong_at["st1"] = time.monotonic() - 30
                phrase = COMMAND_PHRASE if token == "COMMAND" else GARBLED_PHRASE
                self.assertEqual(await self.spoken(adapter, phrase), "ответ мозга")
                adapter.turn.assert_awaited_once()
                adapter.fast_strong_at["st1"] = time.monotonic() - fast_tier.STICKY_S - 1
                self.assertNotEqual(await self.spoken(adapter, phrase), "ответ мозга")

    async def test_a_brain_that_gave_up_does_not_start_the_sticky_window(self):
        adapter = await self.adapter(post=Scripted(["ESCALATE"]))
        adapter.turn.return_value = "Повтори?"
        await self.spoken(adapter, "расскажи шутку")
        self.assertNotIn("st1", adapter.fast_strong_at)

    async def test_on_does_not_wait_for_the_model_on_a_turn_no_class_may_act(self):
        for setup in ("question", "sticky"):
            with self.subTest(setup):
                adapter = await self.adapter(post=Scripted(["Привет!"], delay=5.0))
                adapter.fast.timeout = 10
                if setup == "question":
                    adapter.intents.brain_asked["st1"] = adapter.intents.monotonic()
                else:
                    adapter.fast_strong_at["st1"] = time.monotonic()
                started = asyncio.get_running_loop().time()
                ws = AsyncMock()
                ws.closed = False
                await adapter._process_turn(ws, {"text": BANTER_PHRASE, "metadata": {"stationId": "st1"}})
                self.assertLess(asyncio.get_running_loop().time() - started, 1.0)
                self.assertEqual(ws.send_json.await_args.args[0]["data"]["text"], "ответ мозга")
                for task in adapter.fast_pending:
                    task.cancel()
                await asyncio.gather(*adapter.fast_pending, return_exceptions=True)

    async def test_the_shadow_file_tells_an_acted_turn_from_a_brain_answer_and_a_brain_failure(self):
        adapter = await self.adapter(act="garbled", post=Scripted(["GARBLED"]))
        await self.sent(adapter, GARBLED_PHRASE)   # acted: the brain never ran
        adapter = await self.adapter(mode="shadow", post=Scripted(["Привет!"]))
        adapter.turn.side_effect = RuntimeError("boom")   # the brain failed
        await self.sent(adapter, BANTER_PHRASE)
        adapter = await self.adapter(mode="shadow", post=Scripted(["Привет!"]))
        await self.sent(adapter, BANTER_PHRASE)   # the brain answered
        found = sqlite3.connect(self.shadow_db).execute("SELECT mode,acted,brain_reply,brain_unheard FROM fast_shadow ORDER BY id").fetchall()
        self.assertEqual(found, [("on", 1, None, None), ("shadow", 0, None, None), ("shadow", 0, "ответ мозга", 0)])

    async def test_a_gated_turn_is_marked_in_the_shadow_file(self):
        adapter = await self.adapter(mode="shadow", post=Scripted(["GARBLED"]))
        adapter.fast_strong_at["st1"] = time.monotonic()
        await self.sent(adapter, GARBLED_PHRASE)
        adapter = await self.adapter(mode="shadow", post=Scripted(["GARBLED"]))
        await self.sent(adapter, GARBLED_PHRASE)
        found = sqlite3.connect(self.shadow_db).execute("SELECT gated FROM fast_shadow ORDER BY id").fetchall()
        self.assertEqual(found, [(1,), (0,)])

    async def test_the_trace_note_is_written_before_the_spawned_record_task_runs(self):
        adapter = await self.adapter(post=Scripted(["Привет!"]))
        noted = []
        adapter._fast_trace = lambda decision, mode, acted: noted.append((decision.kind, mode, acted))
        route, _ = await adapter._fast_reply("st1", BANTER_PHRASE)
        self.assertIsNotNone(route)
        self.assertEqual(noted, [("banter", "on", True)])   # no task has been awaited since
        await asyncio.gather(*adapter.fast_pending)

    async def test_an_emergency_phrase_never_reaches_the_model(self):
        post = Scripted(["Привет!"])
        adapter = await self.adapter(post=post, AISIS_INTENT_GRAMMAR="off")
        for phrase in ("Мне плохо, вызови скорую", "Позвони в полицию"):
            self.assertEqual(await self.spoken(adapter, phrase), "ответ мозга")
        self.assertEqual(post.calls, [])

    async def test_a_broken_provider_costs_the_brain_path_nothing(self):
        adapter = await self.adapter(post=Scripted(raises=ConnectionResetError()))
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")
        self.assertEqual(self.rows()[0][1:3], ("escalate", "ConnectionResetError"))

    async def test_a_bug_in_the_layer_sends_the_turn_to_the_brain(self):
        adapter = await self.adapter(post=Scripted(["Привет!"]))
        adapter.fast.decide = AsyncMock(side_effect=RuntimeError("boom"))
        self.assertEqual(await self.spoken(adapter, BANTER_PHRASE), "ответ мозга")

    async def test_the_phrase_and_the_key_stay_out_of_the_log(self):
        adapter = await self.adapter(mode="shadow", post=Scripted(["Привет!"]))
        with self.assertLogs("aisis.yandex", level="DEBUG") as yandex, self.assertLogs("aisis.fast", level="DEBUG") as fast:
            import logging
            logging.getLogger("aisis.fast").info("probe")
            await self.sent(adapter, BANTER_PHRASE)
        joined = "\n".join(yandex.output + fast.output)
        self.assertIn("kind=banter", joined)
        self.assertNotIn("нравишься", joined)
        self.assertNotIn(KEY, joined)

    async def test_healthz_reports_the_mode_classes_and_counters(self):
        adapter = await self.adapter(mode="shadow", act="banter", post=Scripted(["Привет!"]))
        await self.spoken(adapter, BANTER_PHRASE)
        response = await adapter.health(None)
        block = __import__("json").loads(response.text)["fast"]
        self.assertEqual((block["mode"], block["active"], block["acting"], block["act"], block["model"]),
                         ("shadow", True, False, ["banter"], "qwen-3.8-27b"))
        self.assertEqual((block["stats"]["calls"], block["stats"]["banter"], block["breaker_open"]), (1, 1, False))

    async def test_the_trace_carries_the_decision_and_never_the_candidate(self):
        adapter = await self.adapter(post=Scripted(["Бодро, а у тебя?"]), AISIS_UTTERANCE_TRACE="on", AISIS_DIALOGS_DB=self.dir.name + "/dialogs.sqlite3")
        await self.sent(adapter, BANTER_PHRASE)
        await adapter.flush_traces()
        import json
        rows = sqlite3.connect(self.dir.name + "/dialogs.sqlite3").execute("SELECT trace FROM utterance_traces").fetchall()
        trace = json.loads(rows[0][0])
        self.assertEqual(trace["layer"], "fast")
        self.assertEqual((trace["fast"]["kind"], trace["fast"]["acted"]), ("banter", True))
        self.assertNotIn("candidate", trace["fast"])
        self.assertIn("fast", trace["stages_ms"])

    async def test_the_corrector_runs_on_the_fast_provider_only_when_asked_and_keyed(self):
        claude = Adapter({**self.env})
        self.assertFalse(claude._fast_corrector_wanted())
        unkeyed = Adapter({**self.env, "AISIS_ASR_CORRECT_PROVIDER": "cerebras"})
        self.assertFalse(unkeyed._fast_corrector_wanted())
        adapter = Adapter({**self.env, "AISIS_ASR_CORRECT_PROVIDER": "Cerebras", "CEREBRAS_KEY": KEY, "AISIS_LAYA_FALLBACK": "haiku"})
        corrector = adapter._asr_corrector()
        self.assertIsNotNone(corrector)
        self.assertEqual([c.fingerprint for c in corrector._load()], ["cerebras"])
        self.assertEqual(corrector._settings()["model"], fast_tier.DEFAULT_MODEL)
        self.assertEqual(adapter._laya_haiku_missing(), "missing_config:asr_correct_provider_is_cerebras")
        adapter.warm_task.cancel()
        await asyncio.gather(adapter.warm_task, return_exceptions=True)
        await adapter.corrector_http.close()


if __name__ == "__main__":
    unittest.main()
