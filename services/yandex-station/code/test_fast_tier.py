"""The fast tier's decision: banter only after code gates, garbled from the model's token, everything else (and every failure) escalates;
the key and the phrase never reach a log line."""
import asyncio
import logging
import os
import sqlite3
import tempfile
import unittest

import fast_tier
import jev

KEY = "csk-test-only-secret"


def reply(content):
    return 200, {"choices": [{"message": {"content": content}}]}


class Scripted:
    """A fake `Post`: answers a fixed (status, body), raises, or hangs; remembers what it was asked."""

    def __init__(self, answer=None, raises=None, delay=0.0):
        self.answer, self.raises, self.delay, self.calls = answer, raises, delay, []

    async def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises is not None:
            raise self.raises
        return self.answer


def tier(post, **kwargs):
    return fast_tier.FastTier(post, KEY, **kwargs)


class DecideTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_validated_banter_reply_is_spoken(self):
        post = Scripted(reply("Отлично, а у тебя?"))
        decision = await tier(post).decide("Как тебе дела?")
        self.assertEqual((decision.kind, decision.reply, decision.reason), ("banter", "Отлично, а у тебя?", "model"))
        url, headers, body = post.calls[0]
        self.assertEqual(url, fast_tier.DEFAULT_URL)
        self.assertEqual(headers["Authorization"], "Bearer " + KEY)
        self.assertEqual((body["model"], body["reasoning_effort"]), ("qwen-3.8-27b", "none"))
        self.assertIn("«Как тебе дела?»", body["messages"][1]["content"])

    async def test_escalate_and_garbled_tokens_are_read_through_punctuation_and_case(self):
        for content, kind in (("ESCALATE", "escalate"), (" escalate. ", "escalate"), ("GARBLED", "garbled"), ("Garbled!", "garbled")):
            with self.subTest(content):
                self.assertEqual((await tier(Scripted(reply(content))).decide("привет")).kind, kind)

    async def test_a_phrase_with_a_fact_action_or_advice_word_never_gets_a_fast_reply_whatever_the_model_says(self):
        for phrase in ("что такое фабула", "включи свет на кухне", "как приготовить борщ", "посоветуй фильм", "кто такой Дуров",
                       "расскажи про космос", "у меня 5 кошек", "сколько будет два плюс два", "как дела у Дурова"):
            with self.subTest(phrase):
                decision = await tier(Scripted(reply("Конечно, сейчас всё будет."))).decide(phrase)
                self.assertEqual((decision.kind, decision.reason), ("escalate", "deny"))
                self.assertIsNone(decision.reply)

    async def test_small_talk_phrases_pass_the_deny_gate(self):
        for phrase in ("привет", "спасибо", "расскажи шутку", "как дела", "как тебе дела", "как тебя зовут", "ты тут", "спокойной ночи"):
            with self.subTest(phrase):
                self.assertEqual((await tier(Scripted(reply("Привет!"))).decide(phrase)).kind, "banter")

    async def test_a_command_needs_a_command_word_and_a_mixed_phrase_stays_with_the_brain(self):
        fast = tier(Scripted(reply("COMMAND")))
        for phrase, kind, reason in (("Предыдущий трек", "command", "model"), ("Прибавь гирлянду", "command", "model"),
                                     ("Расскажи шутку", "escalate", "command_no_stem"), ("Отмена", "escalate", "command_no_stem"),
                                     ("Включи свет и расскажи новости", "escalate", "command_no_stem")):
            with self.subTest(phrase):
                decision = await fast.decide(phrase)
                self.assertEqual((decision.kind, decision.reason), (kind, reason))

    async def test_an_indefinite_pronoun_or_a_comparative_chem_is_not_a_question(self):
        fast = tier(Scripted(reply("COMMAND")))
        for phrase in ("Включи что-нибудь", "поставь что-то спокойное", "сделай громче чем сейчас", "сделай тише чем было"):
            with self.subTest(phrase):
                self.assertEqual((await fast.decide(phrase)).kind, "command")
        for phrase in ("включи что играло", "поставь чем занимается свет", "сделай что нибудь как раньше", "её чем включить", "включи новости-то"):
            with self.subTest(phrase):
                self.assertEqual((await fast.decide(phrase)).reason, "command_no_stem")

    async def test_a_coherent_phrase_the_model_mislabels_garbled_stays_with_the_brain_even_with_an_indefinite_pronoun(self):
        self.assertEqual((await tier(Scripted(reply("GARBLED"))).decide("скажи что-нибудь")).reason, "garbled_fact")

    async def test_an_answer_word_is_never_noise(self):
        fast = tier(Scripted(reply("GARBLED")))
        for phrase in ("Да", "нет", "Не надо"):
            with self.subTest(phrase):
                self.assertEqual((await fast.decide(phrase)).reason, "ack")
        self.assertEqual((await fast.decide("ляля тополя ляля")).kind, "garbled")

    async def test_a_reply_that_claims_an_action_or_carries_digits_or_latin_or_a_list_is_rejected(self):
        for bad, why in (("Включил свет.", "action_claim"), ("Запомню это.", "action_claim"), ("Уже 5 часов.", "digit"),
                         ("Разбужу, конечно.", "action_claim"), ("Гашу!", "action_claim"), ("Будет сделано!", "action_claim"),
                         ("Отключила.", "action_claim"),
                         ("Hello there!", "latin_or_url"), ("Один. Два. Три.", "sentences"), ("Ответ: ESCALATE", "token_leak"),
                         ("- один\n- два", "markup"), ("а" * 250, "length"), (" ".join(["слово"] * 31), "words")):
            with self.subTest(bad[:20]):
                decision = await tier(Scripted(reply(bad))).decide("привет")
                self.assertEqual((decision.kind, decision.reason), ("escalate", "validator:" + why))
                self.assertIsNone(decision.reply)

    async def test_an_emergency_or_long_or_empty_phrase_never_reaches_the_model(self):
        post = Scripted(reply("Привет!"))
        fast = tier(post)
        for phrase, why in (("Мне плохо, вызови скорую", "emergency"), ("позвони в полицию", "emergency"), ("", "empty"), ("...", "empty"),
                            (" ".join(["слово"] * 11), "long")):
            with self.subTest(phrase):
                decision = await fast.decide(phrase)
                self.assertEqual((decision.kind, decision.reason), ("escalate", why))
        self.assertEqual(post.calls, [])

    async def test_how_to_and_where_questions_are_not_commands_even_when_the_model_says_so(self):
        fast = tier(Scripted(reply("COMMAND")))
        for phrase in ("как включить кондиционер", "где включается ночник", "какой сейчас трек", "куда поставить колонку"):
            with self.subTest(phrase):
                self.assertEqual((await fast.decide(phrase)).reason, "command_no_stem")

    async def test_a_coherent_question_the_model_calls_garbled_is_the_brains(self):
        decision = await tier(Scripted(reply("GARBLED"))).decide("сколько лет луне")
        self.assertEqual((decision.kind, decision.reason), ("escalate", "garbled_fact"))

    async def test_a_phrase_with_an_action_word_the_command_gate_knows_never_gets_a_fast_reply(self):
        for phrase in ("разбуди меня пораньше", "погаси лампу", "запиши молоко в список покупок", "убавь гирлянду", "переключи розетку"):
            with self.subTest(phrase):
                decision = await tier(Scripted(reply("Хорошо."))).decide(phrase)
                self.assertEqual((decision.kind, decision.reason), ("escalate", "deny"))

    async def test_every_stem_of_the_command_gate_is_denied_for_banter(self):
        for stem in fast_tier._COMMAND_STEMS:
            with self.subTest(stem):
                self.assertTrue(fast_tier.denied(stem + "ка"))
        for phrase in ("запускай пылесос", "можешь сделать потеплее", "сделаешь кофе", "выруби кондей", "колонку погромче", "яркость побольше", "кондей потеплее", "потише", "статус колонки", "давай дальше"):
            with self.subTest(phrase):
                decision = await tier(Scripted(reply("Хорошо."))).decide(phrase)
                self.assertEqual((decision.kind, decision.reason), ("escalate", "deny"))

    def test_a_reply_that_confirms_an_action_is_not_spoken(self):
        for claim in ("Готово!", "Выполняю.", "Сейчас погашу.", "Вырубаю!", "Зажгу.", "Выставлю.", "Открою."):
            with self.subTest(claim):
                self.assertIsNotNone(fast_tier.validate_reply(claim))

    async def test_every_failure_escalates_and_three_open_the_breaker_for_a_minute(self):
        clock = [0.0]
        breaker = jev.CircuitBreaker(3, 60.0, clock=lambda: clock[0])
        post = Scripted(raises=ConnectionResetError("secret detail " + KEY))
        fast = tier(post, breaker=breaker)
        reasons = [(await fast.decide("привет")).reason for _ in range(3)]
        self.assertEqual(reasons, ["ConnectionResetError"] * 3)
        self.assertEqual((await fast.decide("привет")).reason, "breaker_open")
        self.assertEqual(len(post.calls), 3)
        clock[0] = 61.0
        post.raises, post.answer = None, reply("Привет!")
        self.assertEqual((await fast.decide("привет")).kind, "banter")   # one probe after the window; success closes it
        self.assertFalse(breaker.open)

    async def test_http_errors_slow_calls_and_malformed_bodies_escalate(self):
        for post, reason in ((Scripted((429, {"error": "rate"})), "http_429"), (Scripted((403, None)), "http_403"),
                             (Scripted((200, {"choices": []})), "malformed"), (Scripted((200, {"choices": [{"message": {"content": ""}}]})), "malformed"),
                             (Scripted(reply("Привет!"), delay=0.5), "timeout")):
            with self.subTest(reason):
                decision = await tier(post, timeout=0.05).decide("привет")
                self.assertEqual((decision.kind, decision.reason), ("escalate", reason))

    async def test_neither_the_key_nor_the_phrase_is_logged(self):
        with self.assertLogs("aisis.fast", level=logging.DEBUG) as logs:
            await tier(Scripted(raises=RuntimeError(KEY + " привет"))).decide("секретная фраза привет")
        joined = "\n".join(logs.output)
        self.assertNotIn(KEY, joined)
        self.assertNotIn("секретная", joined)

    async def test_gpt_oss_gets_a_reasoning_budget(self):
        post = Scripted(reply("Привет!"))
        await tier(post, model="gpt-oss-120b").decide("привет")
        body = post.calls[0][2]
        self.assertEqual((body["reasoning_effort"], body["max_completion_tokens"]), ("low", 592))


class SettingsTests(unittest.TestCase):
    def test_off_by_default_and_unknown_values_are_off(self):
        for env in ({}, {"AISIS_FAST_TIER": "maybe"}, {"AISIS_FAST_TIER": ""}):
            self.assertEqual(fast_tier.settings_from_env(env), fast_tier.FastSettings("off", frozenset()))

    def test_on_acts_only_for_the_named_known_classes(self):
        settings = fast_tier.settings_from_env({"AISIS_FAST_TIER": "ON", "AISIS_FAST_ACT": "garbled, nonsense"})
        self.assertEqual((settings.mode, settings.act, settings.acts), ("on", frozenset({"garbled"}), True))
        self.assertFalse(fast_tier.settings_from_env({"AISIS_FAST_TIER": "on"}).acts)
        self.assertFalse(fast_tier.settings_from_env({"AISIS_FAST_TIER": "shadow", "AISIS_FAST_ACT": "banter"}).acts)

    def test_no_key_no_client_and_the_timeout_can_only_be_lowered(self):
        self.assertIsNone(fast_tier.from_env({}, session=None))
        low = fast_tier.from_env({"CEREBRAS_KEY": KEY, "AISIS_FAST_TIMEOUT": "0.3"}, session=None)
        high = fast_tier.from_env({"CEREBRAS_API_KEY": KEY, "AISIS_FAST_TIMEOUT": "9"}, session=None)
        self.assertEqual((low.timeout, high.timeout), (0.3, fast_tier.HARD_TIMEOUT_S))


class ShadowLogTests(unittest.TestCase):
    SELECT = "SELECT turn,text,kind,candidate,ms,brain_reply,brain_unheard,acted,mode FROM fast_shadow"

    def test_the_candidate_and_the_brain_reply_land_in_the_private_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/fast-shadow.sqlite3"
            decision = fast_tier.Decision("banter", "model", "Привет!", "Привет!", 240)
            fast_tier.log_shadow(path, "привет", decision, "qwen-3.8-27b", "Здравствуй.", brain_unheard=False, acted=False, mode="shadow", gated=False)
            row = sqlite3.connect(path).execute(self.SELECT).fetchone()
        self.assertEqual(row, (jev.turn_hash("привет"), "привет", "banter", "Привет!", 240, "Здравствуй.", 0, 0, "shadow"))

    def test_a_turn_the_brain_never_answered_has_null_not_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/fast-shadow.sqlite3"
            decision = fast_tier.Decision("garbled", "model", None, "GARBLED", 200)
            fast_tier.log_shadow(path, "ляля", decision, "m", None, brain_unheard=None, acted=True, mode="on", gated=False)
            row = sqlite3.connect(path).execute(self.SELECT).fetchone()
        self.assertEqual(row[5:], (None, None, 1, "on"))

    def test_a_missing_directory_is_created_private_and_the_file_is_0600(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/state/aisis/fast-shadow.sqlite3"
            fast_tier.log_shadow(path, "привет", fast_tier.Decision("escalate", "model"), "m", "ответ", brain_unheard=False, acted=False, mode="shadow", gated=False)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)
            self.assertEqual(sqlite3.connect(path).execute("SELECT count(*) FROM fast_shadow").fetchone(), (1,))

    def test_a_file_made_before_the_acted_and_mode_columns_is_upgraded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/fast-shadow.sqlite3"
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE fast_shadow(id INTEGER PRIMARY KEY, ts REAL NOT NULL, turn TEXT NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL, "
                        "reason TEXT NOT NULL, candidate TEXT, ms INTEGER, model TEXT, brain_reply TEXT, brain_unheard INTEGER)")
            old.commit()
            old.close()
            fast_tier.log_shadow(path, "привет", fast_tier.Decision("escalate", "model"), "m", "ответ", brain_unheard=False, acted=False, mode="shadow", gated=False)
            self.assertEqual(sqlite3.connect(path).execute("SELECT acted,mode FROM fast_shadow").fetchone(), (0, "shadow"))

    def test_an_existing_wide_file_is_narrowed_and_its_directory_left_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            state = directory + "/state"
            os.mkdir(state, 0o755)
            os.chmod(state, 0o755)
            path = state + "/fast-shadow.sqlite3"
            sqlite3.connect(path).close()
            os.chmod(path, 0o644)
            fast_tier.log_shadow(path, "привет", fast_tier.Decision("escalate", "model"), "m", "ответ", brain_unheard=False, acted=False, mode="shadow", gated=False)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(state).st_mode & 0o777, 0o755)

    def test_a_chmod_error_never_fails_the_row(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/fast-shadow.sqlite3"
            sqlite3.connect(path).close()
            os.chmod(path, 0o644)
            real = os.chmod
            os.chmod = lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError())
            try:
                fast_tier.log_shadow(path, "привет", fast_tier.Decision("escalate", "model"), "m", "ответ", brain_unheard=False, acted=False, mode="shadow", gated=False)
            finally:
                os.chmod = real
            self.assertEqual(sqlite3.connect(path).execute("SELECT count(*) FROM fast_shadow").fetchone(), (1,))

    def test_two_threads_writing_the_first_rows_after_an_upgrade_lose_none(self):
        import threading
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/fast-shadow.sqlite3"
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE fast_shadow(id INTEGER PRIMARY KEY, ts REAL NOT NULL, turn TEXT NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL, "
                        "reason TEXT NOT NULL, candidate TEXT, ms INTEGER, model TEXT, brain_reply TEXT, brain_unheard INTEGER)")
            old.commit()
            old.close()
            threads = [threading.Thread(target=fast_tier.log_shadow, args=(path, "привет", fast_tier.Decision("escalate", "model"), "m", "ответ"),
                                        kwargs={"brain_unheard": False, "acted": False, "mode": "shadow", "gated": False}) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sqlite3.connect(path).execute("SELECT count(*) FROM fast_shadow").fetchone(), (8,))

    def test_a_duplicate_column_from_another_process_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/fast-shadow.sqlite3"
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE fast_shadow(id INTEGER PRIMARY KEY, ts REAL NOT NULL, turn TEXT NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL, "
                        "reason TEXT NOT NULL, candidate TEXT, ms INTEGER, model TEXT, brain_reply TEXT, brain_unheard INTEGER)")
            old.commit()
            old.close()
            columns = fast_tier.SHADOW_COLUMNS
            fast_tier.SHADOW_COLUMNS = (("acted", "INTEGER"), ("acted", "INTEGER"))   # the second ALTER sees the column the first added
            try:
                fast_tier._prepare_shadow(path)
            finally:
                fast_tier.SHADOW_COLUMNS = columns
            self.assertIn("acted", {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(fast_shadow)")})

    def test_an_existing_parent_directory_keeps_its_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o755)
            fast_tier._prepare_shadow(directory + "/fast-shadow.sqlite3")
            self.assertEqual(os.stat(directory).st_mode & 0o777, 0o755)

    def test_a_file_widened_or_removed_after_the_first_row_is_repaired(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/fast-shadow.sqlite3"
            row = dict(brain_unheard=False, acted=False, mode="shadow", gated=False)
            decision = fast_tier.Decision("escalate", "model")
            fast_tier.log_shadow(path, "привет", decision, "m", "ответ", **row)
            os.chmod(path, 0o644)
            fast_tier.log_shadow(path, "привет", decision, "m", "ответ", **row)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            os.remove(path)
            fast_tier.log_shadow(path, "привет", decision, "m", "ответ", **row)
            self.assertEqual(sqlite3.connect(path).execute("SELECT count(*) FROM fast_shadow").fetchone(), (1,))

    def test_an_unwritable_file_costs_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            blocker = directory + "/file"
            open(blocker, "w").close()
            fast_tier.log_shadow(blocker + "/x.sqlite3", "привет", fast_tier.Decision("escalate", "model"), "m", None, brain_unheard=None, acted=False, mode="shadow", gated=False)


class CorrectorPostTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_anthropic_shaped_request_becomes_one_chat_completion(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        seen = {}

        async def handler(request):
            seen["auth"], seen["body"] = request.headers["Authorization"], await request.json()
            return web.json_response({"choices": [{"message": {"content": "93|H|включи свет"}}]})

        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        async with TestClient(TestServer(app)) as client:
            post = fast_tier.corrector_post(client.session, str(client.make_url("/v1/chat/completions")), "none")
            body = {"model": "qwen-3.8-27b", "max_tokens": 48, "temperature": 0,
                    "system": [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}],
                    "messages": [{"role": "user", "content": "Распознано: ключи свет"}]}
            text = await post(fast_tier.Credential(KEY, "fp"), body, 1.0)
        self.assertEqual(text, "93|H|включи свет")
        self.assertEqual(seen["auth"], "Bearer " + KEY)
        self.assertEqual(seen["body"]["messages"][0], {"role": "system", "content": "SYS"})
        self.assertEqual((seen["body"]["reasoning_effort"], seen["body"]["max_completion_tokens"]), ("none", 48))
        self.assertNotIn("cache_control", str(seen["body"]))

    async def test_a_refused_key_cools_down_for_an_hour_and_a_slow_call_is_not_the_keys_fault(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        async def refuse(request):
            return web.json_response({"error": "no"}, status=403)

        async def limited(request):
            return web.json_response({"error": "slow down"}, status=429)

        app = web.Application()
        app.router.add_post("/auth", refuse)
        app.router.add_post("/limit", limited)
        async with TestClient(TestServer(app)) as client:
            body = {"model": "m", "messages": []}
            for path, cooldown in (("/auth", 3600), ("/limit", 60)):
                post = fast_tier.corrector_post(client.session, str(client.make_url(path)), "none")
                with self.assertRaises(Exception) as raised:
                    await post(fast_tier.Credential(KEY, "fp"), body, 1.0)
                self.assertEqual(raised.exception.cooldown_seconds, cooldown)

    async def test_the_status_decides_when_an_edge_answers_with_a_body_that_is_not_json(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        async def html_502(request):
            return web.Response(text="<html>Bad Gateway</html>", status=502, content_type="text/html")

        async def text_429(request):
            return web.Response(text="Too Many Requests", status=429, content_type="text/plain")

        async def text_401(request):
            return web.Response(text="Unauthorized", status=401, content_type="text/plain")

        async def text_200(request):
            return web.Response(text="not json", status=200, content_type="text/plain")

        app = web.Application()
        for path, handler in (("/502", html_502), ("/429", text_429), ("/401", text_401), ("/200", text_200)):
            app.router.add_post(path, handler)
        async with TestClient(TestServer(app)) as client:
            body = {"model": "m", "messages": []}
            for path, code, cooldown in (("/502", "http_502", 30), ("/429", "rate_limited", 60), ("/401", "auth", 3600), ("/200", "http_200", 30)):
                post = fast_tier.corrector_post(client.session, str(client.make_url(path)), "none")
                with self.assertRaises(fast_tier.Failover) as raised:
                    await post(fast_tier.Credential(KEY, "fp"), body, 1.0)
                self.assertEqual((str(raised.exception), raised.exception.cooldown_seconds), (code, cooldown))

    async def test_a_slow_call_is_a_timeout_not_a_failover_for_the_key(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        async def slow(request):
            await asyncio.sleep(2)
            return web.json_response({})

        app = web.Application()
        app.router.add_post("/slow", slow)
        async with TestClient(TestServer(app)) as client:
            post = fast_tier.corrector_post(client.session, str(client.make_url("/slow")), "none")
            with self.assertRaises(asyncio.TimeoutError):
                await post(fast_tier.Credential(KEY, "fp"), {"model": "m", "messages": []}, 0.1)


class CredentialTests(unittest.TestCase):
    def test_the_secret_stays_out_of_the_repr(self):
        self.assertNotIn(KEY, repr(fast_tier.Credential(KEY, "fp")))
        self.assertNotIn(KEY, str(fast_tier.Credential(KEY, "fp")))


if __name__ == "__main__":
    unittest.main()
