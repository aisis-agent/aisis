"""The activation word (wake word) in the STT gateway: a segment that is only the name is an activation event (never a
request), the name is cut from the head of a request, and a request that follows an activation stays in the same
gateway session (so quasar's dialog and the clip feed see one conversation).

The real pair behind the tests (clip feed tg#30176 / tg#30177, 2026-11-17 16:03): the speaker said «Алиса», paused, then
asked. Whisper heard «Малис.» for the first segment; the gateway sent it on as the whole request, the grammar's
catch-all answered «Не расслышал. Повтори», and the real request arrived in a second session.
"""
import array
import asyncio
import math
import os
import sys
import tempfile
import types
import unittest

from aiohttp.test_utils import TestClient, TestServer

try:
    import numpy  # noqa: F401  (the gateway's level front-end needs it; this test switches that front-end off)
except ImportError:
    sys.modules.setdefault("speech_frontend", types.ModuleType("speech_frontend"))   # CI has no numpy: only the import is satisfied

import stt_wyoming
import voiceclips
import voice_vocab

RATE = 16000
FRAME = RATE // 50                      # 20 ms of samples
PROMPT_ENV = ('WHISPER_INITIAL_PROMPT="Включи свет на кухне. Выключи люстру. Поставь таймер на десять минут. Разбуди меня в семь тридцать. '
              'Кондиционер: обогрев, охлаждение, температура двадцать три градуса. Комнаты: гостиная, кухня, спальня, студия, угол, второй этаж, '
              'прихожая. Устройства: глобус, ультра лампа, кондей 2, гирлянда, люстра, студия. Исполнители: Eminem, Drummatix."\n')   # what refresh-whisper-prompt.sh installs


class LoudIsSpeech:
    """A VAD stand-in: a frame is speech when it is loud."""

    def is_speech(self, frame, rate):
        samples = array.array("h")
        samples.frombytes(frame)
        return max(map(abs, samples)) > 1000


def speech(ms):
    """Loud frames whose level rises and falls, as speech does (a flat level is rejected as machinery)."""
    frames = ms // 20
    out = array.array("h")
    for index in range(frames):
        amplitude = 2000 + 600 * (index % 10)
        out.extend(amplitude if (n // 40) % 2 == 0 else -amplitude for n in range(FRAME))
    return out.tobytes()


def silence(ms):
    return b"\0\0" * (FRAME * (ms // 20))


class GatewayReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "dialogs.sqlite3")
        self.env = {"AISIS_WYOMING_URI": "tcp://127.0.0.1:1", "AISIS_DIALOGS_DB": self.db, "AISIS_STT_AB_PERCENT": "0", "AISIS_STT_DSP": "0",
                    "AISIS_STT_WAKE_WINDOW": "0",   # these sessions test the text-level strip on a real clock: the audio cut stays out of it
                    "AISIS_STT_TONE_GUARD": "0",    # the fake speech is a square wave, which is a tone: tone_guard has its own tests
                    "AISIS_WHISPER_PROMPT_ENV": os.path.join(self.tmp.name, "whisper-prompt.env")}   # never the developer's own prompt file
        previous = os.environ.get("AISIS_VOICE_ARCHIVE")
        os.environ["AISIS_VOICE_ARCHIVE"] = os.path.join(self.tmp.name, "archive")
        self.addCleanup(lambda: os.environ.pop("AISIS_VOICE_ARCHIVE", None) if previous is None
                        else os.environ.__setitem__("AISIS_VOICE_ARCHIVE", previous))
        with open(self.env["AISIS_WHISPER_PROMPT_ENV"], "w", encoding="utf-8") as prompt_env:
            prompt_env.write(PROMPT_ENV)

    def run_session(self, script, heard, finish=True, slow_first=0.0, pause=0.15, domain_catalog=None):
        """Play `script` (bytes, with a pause after each part) into one websocket session. `heard` is what the recognizer
        answers, in order. Returns (messages the gateway sent, recognizer calls, clip rows)."""
        answers = list(heard)
        calls = []

        async def recognizer(uri, pcm, rate, language, **extras):
            calls.append(len(pcm))
            if len(calls) == 1:
                await asyncio.sleep(slow_first)
            return answers.pop(0)

        async def play():
            gateway = stt_wyoming.STTGateway(env=self.env, vad_factory=LoudIsSpeech, recognizer=recognizer, verifier=object(), domain_catalog=domain_catalog)
            messages = []
            async with TestClient(TestServer(gateway.app())) as client:
                async with client.ws_connect("/") as ws:
                    await ws.send_json({"sample_rate": RATE})
                    for part in script:
                        part, wait = part if isinstance(part, tuple) else (part, pause)
                        for offset in range(0, len(part), 6400):
                            await ws.send_bytes(part[offset:offset + 6400])
                        await asyncio.sleep(wait)             # the recognizer task of a cut runs before the next one
                    if finish:
                        await ws.send_json({"type": "finish"})
                    try:
                        while True:
                            message = await asyncio.wait_for(ws.receive_json(), 1.5)
                            messages.append(message)
                    except (asyncio.TimeoutError, TypeError):
                        pass
                for _ in range(60):                           # archive writes run in worker threads
                    await asyncio.sleep(0.05)
                    if len(self.rows()) >= len([1 for part in script if len(part[0] if isinstance(part, tuple) else part) >= FRAME * 10]) and not gateway.speaker_background:
                        break
            return messages

        messages = asyncio.run(play())
        return messages, calls, self.rows()

    def rows(self):
        if not os.path.exists(self.db):
            return []
        conn = voiceclips.connect(self.db)
        try:
            return conn.execute("SELECT status, reason, transcript FROM voice_clips ORDER BY ts, id").fetchall()
        finally:
            conn.close()

    def test_the_activation_chime_never_reaches_the_recognizer(self):
        """Ticket #158: the station's own 313 Hz chime in its microphone is a gate reject, not a request for the recognizer."""
        self.env["AISIS_STT_TONE_GUARD"] = "1"
        chime = array.array("h", (int(3000 * math.sin(2 * math.pi * 313 * n / RATE)) for n in range(RATE * 3 // 10))).tobytes()
        messages, calls, rows = self.run_session([chime + silence(900)], [])
        self.assertEqual(calls, [])
        self.assertEqual(rows, [("gate", "tone", None)])
        self.assertEqual([message["text"] for message in messages if message.get("text")], [])

    def test_shadow_mode_counts_the_chime_and_still_recognizes_it(self):
        """Before enforcing, the guard only logs what it would drop: the cut still goes to the recognizer, so a lost request costs nothing."""
        self.env["AISIS_STT_TONE_GUARD"] = "shadow"
        chime = array.array("h", (int(3000 * math.sin(2 * math.pi * 313 * n / RATE)) for n in range(RATE * 3 // 10))).tobytes()
        with self.assertLogs("aisis.stt", level="INFO") as logs:
            messages, calls, rows = self.run_session([chime + silence(900)], ["Громкость."])
        self.assertEqual(len(calls), 1)
        self.assertEqual([row[0] for row in rows], ["sent"])
        self.assertEqual(len([line for line in logs.output if "stt_tone_shadow would_drop" in line]), 1)

    def test_shadow_mode_is_silent_for_speech(self):
        self.env["AISIS_STT_TONE_GUARD"] = "shadow"
        with self.assertLogs("aisis.stt", level="INFO") as logs:
            self.run_session([speech(1500) + silence(900)], ["включи свет"])
        self.assertEqual([line for line in logs.output if "stt_tone_shadow" in line], [])

    def hint_echo_lines(self, logs):
        return [line for line in logs.output if "stt_hint_echo_shadow would_drop" in line]

    def test_hint_echo_is_counted_in_shadow_mode_and_still_sent(self):
        """Ticket #258: the default mode only logs the prompt read back, the request goes on as before."""
        with self.assertLogs("aisis.stt", level="INFO") as logs:
            messages, calls, rows = self.run_session([speech(1500) + silence(900)], ["Комнаты, гирлянда, люстра."])
        self.assertEqual(len(self.hint_echo_lines(logs)), 1)
        self.assertEqual(messages, [{"text": "Комнаты, гирлянда, люстра.", "end_of_utt": True}])
        self.assertEqual(rows, [("sent", None, "Комнаты, гирлянда, люстра.")])

    def test_hint_echo_after_the_name_is_still_an_echo(self):
        with self.assertLogs("aisis.stt", level="INFO") as logs:
            self.run_session([speech(1500) + silence(900)], ["Алиса, комнаты, гирлянда, люстра."])
        self.assertEqual(len(self.hint_echo_lines(logs)), 1)

    def test_hint_echo_is_dropped_in_enforce_mode(self):
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        messages, calls, rows = self.run_session([speech(1500) + silence(900)], ["Комнаты, гирлянда, люстра."])
        self.assertEqual(len(calls), 1)
        self.assertEqual(messages, [{"text": "", "end_of_utt": True}])   # no `rejected`: that would bring the reprompt back
        self.assertEqual(rows, [("blacklist", "hint_echo", "Комнаты, гирлянда, люстра.")])

    def test_hint_echo_final_on_finish_during_recognition_has_no_reprompt(self):
        """Ticket #260 (1): the station closes the stream (finish) while the recogniser still works on the cut; that end-of-stream final must not carry `rejected`."""
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        messages, calls, rows = self.run_session([speech(1500) + silence(900)], ["Комнаты, гирлянда, люстра."], slow_first=0.6, pause=0.05)
        self.assertEqual(len(calls), 1)
        self.assertEqual(messages, [{"text": "", "end_of_utt": True}])
        self.assertEqual(rows, [("blacklist", "hint_echo", "Комнаты, гирлянда, люстра.")])

    def test_hint_echo_final_on_finish_without_trailing_silence_has_no_reprompt(self):
        """Ticket #260 (1): a cut ended by finish alone (no pause behind the speech) goes the same way."""
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        messages, calls, rows = self.run_session([speech(1500)], ["Комнаты, гирлянда, люстра."], pause=0.05)
        self.assertEqual(len(calls), 1)
        self.assertEqual(messages, [{"text": "", "end_of_utt": True}])
        self.assertEqual(rows, [("blacklist", "hint_echo", "Комнаты, гирлянда, люстра.")])

    def test_hint_echo_final_of_an_idle_flushed_cut_has_no_reprompt(self):
        """Ticket #260 (1): no finish and no pause detected: the idle timer flushes the cut, and its final is empty too."""
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        messages, calls, rows = self.run_session([(speech(1500), 1.9)], ["Комнаты, гирлянда, люстра."], finish=False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(messages, [{"text": "", "end_of_utt": True}])
        self.assertEqual(rows, [("blacklist", "hint_echo", "Комнаты, гирлянда, люстра.")])

    def test_two_items_with_full_stops_stay_requests_when_enforcing(self):
        """Ticket #260 (2): «Dr. Dre, Eminem.» (two songs) and «Лампа 2.0, гирлянда.» (two lamps) are requests."""
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        with open(self.env["AISIS_WHISPER_PROMPT_ENV"], "w", encoding="utf-8") as prompt_env:
            prompt_env.write('WHISPER_INITIAL_PROMPT="Устройства: лампа 2.0, гирлянда, люстра. Исполнители: Dr. Dre, Eminem."\n')
        for text in ("Dr. Dre, Eminem.", "Лампа 2.0, гирлянда."):
            messages, _, rows = self.run_session([speech(1500) + silence(900)], [text])
            self.assertEqual(messages, [{"text": text, "end_of_utt": True}], text)
            self.assertEqual(rows[-1][0], "sent", text)
            os.remove(self.db)
        messages, _, rows = self.run_session([speech(1500) + silence(900)], ["Лампа 2.0, гирлянда, люстра."])
        self.assertEqual(rows, [("blacklist", "hint_echo", "Лампа 2.0, гирлянда, люстра.")])

    def test_the_hint_is_the_prompt_the_recognizer_was_sent_not_the_catalog_after_the_call(self):
        """Ticket #260 (3): a catalog refresh landing during the call changes the next prompt, not the verdict on this answer."""
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        os.remove(self.env["AISIS_WHISPER_PROMPT_ENV"])
        catalogs = [voice_vocab.Catalog(areas=["кухня", "спальня"], entities=["гирлянда", "люстра"]), voice_vocab.Catalog(areas=["кухня"], entities=["диван"])]
        served = []

        def refreshed():
            served.append(catalogs[min(len(served), 1)])   # the first call sees the old catalog, every later one the refreshed
            return served[-1]

        _, _, rows = self.run_session([speech(1500) + silence(900)], ["Комнаты, гирлянда, люстра."], domain_catalog=types.SimpleNamespace(get=refreshed))
        self.assertEqual(rows, [("blacklist", "hint_echo", "Комнаты, гирлянда, люстра.")])
        self.assertEqual(len(served), 1)   # one prompt build per recogniser call: the verdict reuses it

    def test_the_idle_watchdog_waits_for_a_slow_recognition(self):
        """Ticket #154: audio stopped, the recogniser is still working: the stream is not closed as idle before its final."""
        stt_wyoming.STTGateway.IDLE_AUDIO_S = 0.3
        self.addCleanup(setattr, stt_wyoming.STTGateway, "IDLE_AUDIO_S", 40)
        messages, calls, _ = self.run_session([speech(1500) + silence(900)], ["включи свет"], slow_first=1.4, finish=False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(messages, [{"text": "включи свет", "end_of_utt": True}])

    def test_hint_echo_guard_off_is_silent(self):
        self.env["AISIS_STT_HINT_ECHO"] = "0"
        with self.assertLogs("aisis.stt", level="INFO") as logs:
            messages, _, rows = self.run_session([speech(1500) + silence(900)], ["Комнаты, гирлянда, люстра."])
        self.assertEqual(self.hint_echo_lines(logs), [])
        self.assertEqual(rows, [("sent", None, "Комнаты, гирлянда, люстра.")])

    def test_the_prompts_example_command_is_a_request_even_when_enforcing(self):
        """The example commands are not list entries: a recogniser that echoes «Включи свет на кухне.» may have heard it, and the on-device spotter says those words."""
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        messages, _, rows = self.run_session([speech(1500) + silence(900)], ["Включи свет на кухне."])
        self.assertEqual(messages, [{"text": "Включи свет на кухне.", "end_of_utt": True}])
        self.assertEqual(rows, [("sent", None, "Включи свет на кухне.")])

    def test_no_prompt_file_means_no_echo_verdict(self):
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        os.remove(self.env["AISIS_WHISPER_PROMPT_ENV"])
        _, _, rows = self.run_session([speech(1500) + silence(900)], ["Комнаты, гирлянда, люстра."])
        self.assertEqual(rows, [("sent", None, "Комнаты, гирлянда, люстра.")])

    def test_the_context_prompt_sent_to_the_recognizer_counts_as_well(self):
        """An stt-cli recogniser gets its prompt with every request (AISIS_STT_DOMAIN_CONTEXT): its lists are entries too, with no env file at all."""
        self.env["AISIS_STT_HINT_ECHO"] = "enforce"
        os.remove(self.env["AISIS_WHISPER_PROMPT_ENV"])
        catalog = types.SimpleNamespace(get=lambda: voice_vocab.Catalog(areas=["кухня", "спальня"], entities=["гирлянда", "люстра"]))
        messages, calls, rows = self.run_session([speech(1500) + silence(900)], ["Комнаты, гирлянда, люстра."], domain_catalog=catalog)
        self.assertEqual(rows, [("blacklist", "hint_echo", "Комнаты, гирлянда, люстра.")])
        self.assertEqual(messages, [{"text": "", "end_of_utt": True}])

    def test_the_default_is_shadow_and_the_spellings_are_the_tone_guards(self):
        for raw, mode in ((None, "shadow"), ("enforce", "enforce"), ("1", "enforce"), ("0", "off"), ("nonsense", "shadow")):
            self.assertEqual(stt_wyoming.Tuning.from_env({} if raw is None else {"AISIS_STT_HINT_ECHO": raw}).hint_echo, mode, raw)

    def test_the_real_pair_is_one_request_with_no_question_in_between(self):
        """tg#30176 + tg#30177: a click, «Малис» (the name), a pause, then the request."""
        script = [speech(80) + silence(900), speech(260) + silence(900), speech(1900) + silence(900)]
        messages, calls, rows = self.run_session(script, ["Малис.", "Напомню, выключить грелку через десять минут."])
        self.assertEqual(messages, [{"text": "Напомню, выключить грелку через десять минут.", "end_of_utt": True}])
        self.assertEqual(len(calls), 2)
        self.assertEqual(rows, [("gate", "short", None), ("activation", "wake", "Малис."),
                                ("sent", None, "Напомню, выключить грелку через десять минут.")])

    def test_the_name_in_front_of_a_request_is_cut_and_recorded(self):
        script = [speech(1500) + silence(900)]
        messages, _, rows = self.run_session(script, ["Алиса, включи свет в студии."])
        self.assertEqual(messages, [{"text": "Включи свет в студии.", "end_of_utt": True}])
        self.assertEqual(rows, [("sent", "wake_cut:Алиса", "Включи свет в студии.")])

    def test_a_request_without_the_name_is_untouched(self):
        messages, _, rows = self.run_session([speech(1500) + silence(900)], ["Включи свет в студии."])
        self.assertEqual(messages, [{"text": "Включи свет в студии.", "end_of_utt": True}])
        self.assertEqual(rows, [("sent", None, "Включи свет в студии.")])

    def test_a_name_nobody_followed_ends_the_turn_silently(self):
        """No request after the name: no reprompt text, no «Слушаю», the station's turn closes like an unanswered window."""
        messages, _, rows = self.run_session([speech(400) + silence(900)], ["Алиса."])
        self.assertEqual(messages, [{"text": "", "end_of_utt": True, "rejected": "wake_word"}])
        self.assertEqual(rows, [("activation", "wake", "Алиса.")])

    def test_a_name_then_the_end_of_the_stream_does_not_lose_a_late_request(self):
        """The request that ends with the station's finish (no VAD cut yet) is still the session's one final."""
        messages, _, rows = self.run_session([speech(400) + silence(900), speech(1500)], ["Лисы.", "Какая погода?"])
        self.assertEqual(messages, [{"text": "Какая погода?", "end_of_utt": True}])
        self.assertEqual([row[0] for row in rows], ["activation", "sent"])

    def test_an_empty_recognition_does_not_end_the_turn_over_a_waiting_request(self):
        script = [speech(400) + silence(900), speech(300) + silence(900), speech(1500) + silence(900)]
        messages, calls, _ = self.run_session(script, ["Алиса.", "", "Какая погода?"], slow_first=0.6, pause=0)
        self.assertEqual(messages, [{"text": "Какая погода?", "end_of_utt": True}])
        self.assertEqual(len(calls), 3)

    def test_noise_cut_behind_a_slow_recognition_never_pushes_the_request_out(self):
        clicks = [speech(80) + silence(900)] * (stt_wyoming.MAX_HELD + 2)
        script = [speech(400) + silence(900), speech(1500) + silence(900)] + clicks
        messages, calls, _ = self.run_session(script, ["Алиса.", "Какая погода?"], slow_first=0.6, pause=0)
        self.assertEqual(messages, [{"text": "Какая погода?", "end_of_utt": True}])
        self.assertEqual(len(calls), 2)

    def test_overflow_behind_a_slow_recognition_drops_the_latest_cuts_not_the_request(self):
        fillers = [speech(400) + silence(900)] * (stt_wyoming.MAX_HELD + 2)
        script = [speech(400) + silence(900), speech(1500) + silence(900)] + fillers
        messages, _, _ = self.run_session(script, ["Алиса.", "Какая погода?"] + ["Спасибо."] * 10, slow_first=0.6, pause=0)
        self.assertEqual(messages, [{"text": "Какая погода?", "end_of_utt": True}])

    def test_a_busy_recognizer_does_not_make_the_gateway_hoard_audio(self):
        """A stream of cuts behind one slow recognition keeps at most MAX_HELD of them; the rest are dropped, not queued."""
        script = [speech(400) + silence(900)] * 14
        messages, calls, _ = self.run_session(script, ["Алиса."] * 30, slow_first=1.5, pause=0, finish=False)
        self.assertEqual(messages, [])
        self.assertLessEqual(len(calls), 1 + stt_wyoming.MAX_HELD)
        self.assertGreater(len(calls), 1)

    def test_a_name_cut_by_the_idle_timeout_keeps_the_turn_open(self):
        """The stream stalls for the receive timeout after the name (no VAD cut yet): still no final, the request follows."""
        script = [(speech(400) + silence(100), 1.6), speech(1500) + silence(900)]
        messages, calls, rows = self.run_session(script, ["Алиса.", "Какая погода?"])
        self.assertEqual(messages, [{"text": "Какая погода?", "end_of_utt": True}])
        self.assertEqual(len(calls), 2)
        self.assertEqual([row[0] for row in rows], ["activation", "sent"])

    def test_a_request_cut_while_the_name_is_still_recognised_is_kept(self):
        """A busy recognizer: the request is cut by the VAD before the answer for the name came back."""
        script = [speech(400) + silence(900), speech(1500) + silence(900)]
        messages, calls, rows = self.run_session(script, ["Алиса.", "Какая погода?"], slow_first=0.6, pause=0)
        self.assertEqual(messages, [{"text": "Какая погода?", "end_of_utt": True}])
        self.assertEqual(len(calls), 2)
        self.assertEqual([row[0] for row in rows], ["activation", "sent"])

    def test_the_end_of_the_stream_during_the_names_recognition_keeps_the_request(self):
        """The station's finish arrives while the name is still being recognised; what it had buffered is the request."""
        script = [speech(400) + silence(900), speech(1500)]
        messages, _, rows = self.run_session(script, ["Алиса.", "Какая погода?"], slow_first=0.6, pause=0)
        self.assertEqual(messages, [{"text": "Какая погода?", "end_of_utt": True}])
        self.assertEqual([row[0] for row in rows], ["activation", "sent"])


if __name__ == "__main__":
    unittest.main()
