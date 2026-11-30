"""Every clip post says how the utterance was processed and always carries the session link (owner tg#30180)."""
import os
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import clipfeed
import cliptruth
import dialogstore
import session_links
import voiceclips

BASE = "http://dash.test:8781"
DIALOG = "ab58437a-07c6-433a-a202-9ccc90402c6f"


def clip_row(**extra):
    row = {"id": "20261117T160337-f7efcc", "ts": time.time() - 120, "dur": 2.42, "transcript": "Напомню, выключить грелку через десять минут.",
           "status": "sent", "reason": None, "trigger": "vad", "peak": 3000, "rms": 400, "voiced_ms": 1900, "silence_ms": 800, "asr_ms": 554,
           "engine": "faster-whisper large-v3-turbo (wyoming)", "dialog_id": DIALOG, "station": "M00ZRW3008RAJG"}
    row.update(extra)
    return row


TRACE = {"v": 1, "via": "turn", "station": "M00ZRW3008RAJG", "text": "Напомню, выключить грелку через десять минут.", "layer": "grammar",
         "intent": "reminder.help", "tier": "canned", "priority": 3, "conf": 1.0, "fuzzy": False, "slots": {"note": "выключить грелку"},
         "reply": "Скажи, когда напомнить.", "listen": True, "asked": "clarify",
         "stages_ms": {"grammar": 1, "route": 3, "total": 5}}


class Caption(unittest.TestCase):
    def test_the_post_carries_the_route_parameters_activation_asr_and_the_session_link(self):
        clip = clip_row(activation={"ts": time.time() - 130, "transcript": "Малис."})
        diag = clipfeed.trace_caption_lines(clip, [{**TRACE, "ts": clip["ts"] + 1}])
        caption = clipfeed.build_caption(clip, "💬 ответ: Скажи, когда напомнить.", 14, diag=diag, link="🔗 %s/session/%s" % (BASE, DIALOG))
        for needle in ("«Напомню, выключить грелку через десять минут.»", "🧭 грамматика → reminder.help · canned · p3 · 1.00", "слоты: note=выключить грелку",
                       "❓ уточнение: «Скажи, когда напомнить.»", "🔔 активация", "«Малис.»", "ASR 554 мс", "усилено ×14", "хвост тишины 800 мс",
                       "🔗 %s/session/%s" % (BASE, DIALOG), "id 20261117T160337-f7efcc"):
            self.assertIn(needle, caption)
        self.assertLessEqual(len(caption), clipfeed.CAPTION_CHARS)
        self.assertTrue(caption.endswith("id 20261117T160337-f7efcc"))

    def test_when_the_space_runs_out_the_link_and_the_answer_stay_and_the_stage_times_go_first(self):
        clip = clip_row()
        busy = {**TRACE, "calls": [{"kind": "ha", "service": "climate.set_temperature", "entity": "climate.kondei_%d" % n,
                                    "data": {"temperature": 24}, "status": 200, "ms": 10} for n in range(8)],
                "errors": ["weather-cli: timeout 8 s"], "jev": {"mode": "on", "utterance": "garbled 0.99", "decision": "jev_garbled", "ms": 250}}
        diag = clipfeed.trace_caption_lines(clip, [busy])
        link = "🔗 %s/session/%s" % (BASE, DIALOG)
        caption = clipfeed.build_caption(clip, "💬 ответ: " + "я" * 400, 1, diag=diag, link=link)
        self.assertLessEqual(len(caption), clipfeed.CAPTION_CHARS)
        self.assertIn(link, caption)
        self.assertIn("id 20261117T160337-f7efcc", caption)
        self.assertIn("🧭 грамматика → reminder.help", caption)
        self.assertIn("⚠ weather-cli: timeout 8 s", caption)
        self.assertNotIn("⏱", caption)
        self.assertEqual(caption.count("\n"), len(caption.split("\n")) - 1)
        self.assertEqual(caption.split("\n")[-2], link)
        self.assertNotIn("Реплай", caption, "the footer is the first optional line to give way")

    def test_a_phrase_without_an_adapter_record_says_why_but_a_noise_clip_does_not(self):
        sent = clipfeed.trace_caption_lines(clip_row(), [])
        self.assertEqual([line for _, line in sent], ["🧭 записи вызова адаптера нет и диалога квазара нет: возможно, фраза не дошла до разбора"])
        self.assertEqual(clipfeed.trace_caption_lines(clip_row(status="gate", transcript=""), []), [])
        self.assertEqual(clipfeed.trace_caption_lines(clip_row(trigger=voiceclips.SPOTTER_TRIGGER), []), [])

    def test_a_phrase_the_quasar_answered_itself_names_the_quasar_fast_intent(self):
        dialog = {"status": "serverFinished", "brain": [], "actions": [
            {"ts": "16:03:38", "at": clip_row()["ts"] + 1, "kind": "запрос", "text": "Напомню, выключить грелку через десять минут.", "res": "Скажи, когда напомнить. (listen=false)"}]}
        sent = clipfeed.trace_caption_lines(clip_row(), [], dialog)
        self.assertEqual([line for _, line in sent], ["🧭 записи вызова адаптера нет: фраза обработана быстрым слоем quasar "
                                                      "(быстрый интент → «Скажи, когда напомнить.»)"])

    def test_a_spotter_clip_with_a_server_side_answer_in_its_dialog_is_explained_by_it(self):
        spotter = clip_row(trigger=voiceclips.SPOTTER_TRIGGER)
        dialog = {"status": "serverFinished", "brain": [], "actions": [
            {"ts": "a", "at": spotter["ts"] + 1, "kind": "запрос", "text": spotter["transcript"], "res": "Включаю"}]}
        self.assertIn("быстрый интент → «Включаю»", clipfeed.trace_caption_lines(spotter, [], dialog)[0][1])

    def test_the_same_phrase_said_again_is_answered_by_its_own_clip_window(self):
        first = clip_row()
        text = first["transcript"]
        dialog = {"status": "serverFinished", "brain": [], "actions": [
            {"ts": "a", "at": first["ts"] + 1, "kind": "запрос", "text": text, "res": "null"},
            {"ts": "b", "at": first["ts"] + 30, "kind": "запрос", "text": text, "res": "Готово"}]}
        sent = clipfeed.trace_caption_lines(first, [], dialog, first["ts"] + 25)
        self.assertNotIn("квазар", sent[0][1].split("адаптера нет")[1].split("и ответа")[0])
        self.assertIn("ответа квазара в диалоге нет", sent[0][1])

    def test_the_hook_and_the_turn_of_one_phrase_are_both_shown_and_named(self):
        brain = {**TRACE, "layer": "brain", "intent": None, "tier": None, "asked": None, "brain": {"provider": "claude", "slot": "a"}}
        diag = clipfeed.trace_caption_lines(clip_row(), [{**TRACE, "via": "hook", "layer": "none", "intent": None, "tier": None, "asked": None},
                                                         brain])
        text = "\n".join(line for _, line in diag)
        self.assertIn("🧭 хук квазара: грамматика не знает эту фразу → ответ: ИИ (текстовый запрос к адаптеру)", text)
        self.assertIn("🧭 текстовый запрос к адаптеру: ИИ → claude a", text)
        self.assertNotIn("не обработано адаптером", text)

    def test_a_handed_on_phrase_with_no_witness_of_the_answer_says_the_quasar_decided(self):
        diag = clipfeed.trace_caption_lines(clip_row(), [{**TRACE, "via": "hook", "layer": "none", "intent": None, "tier": None, "asked": None}])
        self.assertEqual(diag[0][1], "🧭 грамматика не знает эту фразу → дальше решал квазар (быстрый интент или ИИ)")

    def test_activation_line_for_a_separate_wake_segment_and_for_a_cut_head(self):
        separate = clipfeed.activation_line(clip_row(activation={"ts": 100.0, "transcript": "Алиса"}, ts=102.5))
        self.assertIn("«Алиса»", separate)
        self.assertIn("запрос через 2.5 с", separate)
        cut = clipfeed.activation_line(clip_row(reason="wake_cut:Алиса"))
        self.assertIn("«Алиса»", cut)
        self.assertIn("вырезано", cut)
        self.assertIsNone(clipfeed.activation_line(clip_row()))

    def test_with_an_activation_there_is_no_warning_that_the_first_phrase_lacks_a_wake_word(self):
        clip = clip_row(first_in_dialog=True, transcript="включи свет")
        self.assertIn("«Алиса» могла исказиться", "\n".join(clipfeed.endpoint_hints(clip)))
        clip["activation"] = {"ts": 1.0, "transcript": "Алиса"}
        self.assertNotIn("«Алиса» могла исказиться", "\n".join(clipfeed.endpoint_hints(clip)))

    def test_a_name_the_gateway_cut_is_not_reported_as_distorted(self):
        """Ticket #154: reason wake_cut:<name> means the cut succeeded; the transcript starts with the request on purpose."""
        clip = clip_row(first_in_dialog=True, transcript="включи свет", reason="wake_cut:Алиса")
        self.assertNotIn("«Алиса» могла исказиться", "\n".join(clipfeed.endpoint_hints(clip)))

    def test_a_repeated_phrase_keeps_its_own_call_and_alternatives_in_each_caption(self):
        """Ticket #251: the same phrase twice within 3 s: each clip shows the call that followed it, not the question's."""
        with tempfile.TemporaryDirectory() as folder:
            conn = voiceclips.connect(os.path.join(folder, "dialogs.sqlite3"))
            now = time.time() - 60
            question = clip_row(id="20261117T160337-aaaaaa", ts=now)
            reply = clip_row(id="20261117T160339-bbbbbb", ts=now + 2)
            for row in (question, reply):
                conn.execute("INSERT INTO voice_clips(id, ts, path, status, transcript, trigger) VALUES (?,?,?,?,?,?)",
                             (row["id"], row["ts"], "x.wav", "sent", row["transcript"], "vad"))
            conn.commit()
            first, second = {**TRACE, "id": 1, "ts": now + 0.6, "reply": "первый"}, {**TRACE, "id": 2, "ts": now + 2.6, "reply": "второй"}
            with mock.patch.object(clipfeed.dialogstore, "traces_between", return_value=[first, second]):
                lines_q = [line for _, line in clipfeed.processing_lines(conn, dict(question), now + 2)]
                lines_r = [line for _, line in clipfeed.processing_lines(conn, dict(reply), now + 30)]
            conn.close()
        self.assertTrue(any("первый" in line for line in lines_q) and not any("второй" in line for line in lines_q), lines_q)
        self.assertTrue(any("второй" in line for line in lines_r) and not any("первый" in line for line in lines_r), lines_r)

    def test_without_a_known_address_the_link_line_says_so_and_keeps_the_path(self):
        self.assertEqual(clipfeed.link_line(clip_row(), BASE), "🔗 %s/session/%s" % (BASE, DIALOG))
        self.assertEqual(clipfeed.link_line(clip_row(dialog_id=None), BASE), "🔗 %s/session/clip/20261117T160337-f7efcc" % BASE)
        self.assertIn("адрес дашборда не определён, путь /session/", clipfeed.link_line(clip_row(), None))


class FeedPosts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "dialogs.sqlite3")
        env = mock.patch.dict(os.environ, {"AISIS_VOICE_ARCHIVE": os.path.join(self.tmp.name, "archive"), "AISIS_CONFIG_DIR": self.tmp.name,
                                           "AISIS_DASHBOARD_URL": BASE})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(setattr, session_links, "_cache", None)
        session_links._cache = None
        logbook = mock.patch.object(clipfeed.ha_logbook, "lines", return_value=[])
        logbook.start()        # the live Home Assistant of this host must not add «Home Assistant» lines to the captions asserted here
        self.addCleanup(logbook.stop)
        self.now = time.time()
        conn = dialogstore.init_db(self.db)
        conn.execute("INSERT INTO dialogs(id,station,kind,src,ts_start,ts_end,status,heard,answered,actions) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (DIALOG, "M00ZRW3008RAJG", "voice", "docker:x", self.now - 130, self.now - 100, "serverFinished", "[]", "[]",
                      '[{"ts":"%s","at":%s,"kind":"запрос","text":"Напомню, выключить грелку через десять минут.","res":"Скажи, когда напомнить. (listen=false)"}]'
                      % (time.strftime("%H:%M:%S", time.localtime(self.now - 119)), self.now - 119)))
        conn.commit()
        conn.close()
        self.sent = []

    def archive(self, ts, **meta):
        saved = voiceclips.save(self.db, b"\x00\x01" * 16000, 16000, {"ts": ts, "engine": "faster-whisper large-v3-turbo (wyoming)", "trigger": "vad",
                                                                      "peak": 3000, "rms": 400, "voiced_ms": 1900, "silence_ms": 800, "asr_ms": 554, **meta})
        self.assertIsNotNone(saved)
        return saved

    def send(self, settings, caption, audio):
        self.sent.append(caption)
        return 30000 + len(self.sent)

    def feed(self):
        conn = cliptruth.connect(self.db)
        try:
            conn.execute("INSERT OR REPLACE INTO clip_feed_state(k, v) VALUES('since', ?)", (str(self.now - 1000),))
            conn.commit()
        finally:
            conn.close()
        return clipfeed.Feed(self.db, send=self.send, now=lambda: self.now)

    def ledger(self):
        conn = cliptruth.connect(self.db)
        try:
            return {r["clip_id"]: (r["state"], r["why"]) for r in conn.execute("SELECT clip_id, state, why FROM clip_feed")}
        finally:
            conn.close()

    def test_a_wake_word_and_its_request_are_one_post_with_one_session_link(self):
        wake = self.archive(self.now - 125, status="activation", transcript="Малис.", reason="wake")
        request = self.archive(self.now - 119, status="sent", transcript="Напомню, выключить грелку через десять минут.")
        dialogstore.add_trace(self.db, {**TRACE, "ts": self.now - 118})
        self.assertEqual(self.feed().tick(), 1)
        (caption,) = self.sent
        self.assertEqual(self.ledger()[wake], ("skipped", "activation"))
        self.assertEqual(self.ledger()[request][0], "sent")
        for needle in ("🔔 активация", "«Малис.»", "🧭 грамматика → reminder.help", "❓ уточнение", "🔗 %s/session/%s" % (BASE, DIALOG), "ASR "):
            self.assertIn(needle, caption)
        self.assertEqual(caption.count("/session/"), 1)

    def test_a_clip_whose_dialog_is_still_being_answered_is_not_posted_unlinked(self):
        """The linker holds a clip back for the «ended» line of a dialog still open when an empty websocket-recycle dialog follows the clip; the
        feed must hold it too, since a post is final and an unlinked one reads «диалог не найден» for a question that was answered."""
        conn = dialogstore.init_db(self.db)
        for dialog_id, start, end in (("11111111-1111-4111-8111-111111111111", self.now - 46, None),
                                      ("22222222-2222-4222-8222-222222222222", self.now - 41, self.now - 41)):
            conn.execute("INSERT INTO dialogs(id,station,kind,src,ts_start,ts_end,status,heard,answered,actions) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (dialog_id, "M00ZRW3008RAJG", "voice", "docker:x", start, end, "serverFinished", "[]", "[]", "[]"))
        conn.commit()
        request = self.archive(self.now - 45, status="sent", transcript="Включи свет.")
        feed = self.feed()
        self.assertEqual(feed.tick(), 0)                  # 45 s old, past the feed's 35 s, but the dialog it belongs to has not ended
        self.assertNotIn(request, self.ledger())
        conn.execute("UPDATE dialogs SET ts_end=? WHERE id='11111111-1111-4111-8111-111111111111'", (self.now - 20,))
        conn.commit()
        conn.close()
        self.assertEqual(feed.tick(), 1)
        self.assertEqual(self.ledger()[request][0], "sent")
        self.assertIn("/session/11111111-1111-4111-8111-111111111111", self.sent[0])
        self.assertNotIn("диалог не найден", self.sent[0])

    def test_a_noise_clip_without_a_dialog_links_the_clip_page(self):
        noise = self.archive(self.now - 10, status="gate", reason="short")
        self.assertEqual(self.feed().tick(), 1)
        self.assertIn("🔗 %s/session/clip/%s" % (BASE, noise), self.sent[0])
        self.assertIn("🚫 отброшено как не-речь: short", self.sent[0])

    def test_an_action_of_the_next_phrase_of_the_dialog_is_not_the_result_of_the_one_before_it(self):
        """Recorded 2026-11-28: «Пальцы.» (the owner said «Хватит») was posted with «✅ выполнено: on [лампа]». The lamp was turned on by the
        next phrase of the same dialog, «Включи свет в студии.», 14 s later. That phrase was younger than the 30 s link_dialogs needs, so it
        had no dialog yet, the first clip's result window found no closing neighbour and ran its default 45 s over the neighbour's action."""
        dialog = "7c1d2e3f-0000-4000-8000-000000000001"
        first = self.archive(self.now - 40, status="sent", transcript="Пальцы.")
        second_at = self.now - 24
        self.archive(second_at, status="sent", transcript="Включи свет в студии.")
        acted_at = second_at + 1.1
        conn = dialogstore.init_db(self.db)
        conn.execute("INSERT INTO dialogs(id,station,kind,src,ts_start,ts_end,status,heard,answered,actions) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (dialog, "M00ZRW3008RAJG", "voice", "docker:x", self.now - 45, self.now - 20, "serverFinished", "[]", "[]",
                      '[{"ts":"%s","kind":"действие","text":"on [light.studio_ultra_lamp]","res":""}]'
                      % time.strftime("%H:%M:%S", time.localtime(acted_at))))
        conn.commit()
        conn.close()
        # Home Assistant's logbook has the lamp entry at acted_at: a result window that runs over the next phrase would print it.
        logbook = lambda _client, start, end: [(5, "Home Assistant: лампа включена")] if start <= acted_at <= end else []
        with mock.patch.object(clipfeed.ha_logbook, "lines", side_effect=logbook):
            self.assertEqual(self.feed().tick(), 1)      # only the first phrase has settled; the second is 24 s old
        (caption,) = self.sent
        self.assertIn("«Пальцы.»", caption)
        self.assertNotIn("выполнено", caption)           # the first phrase did nothing: the lamp was the second phrase's
        self.assertNotIn("light.studio_ultra_lamp", caption)
        self.assertEqual(self.ledger()[first][0], "sent")

    def test_a_broken_diagnostics_lookup_never_keeps_the_clip_from_the_owner(self):
        self.archive(self.now - 119, status="sent", transcript="Напомню, выключить грелку через десять минут.")
        with mock.patch.object(dialogstore, "traces_between", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(self.feed().tick(), 1)
        self.assertIn("⚠ диагностика обработки недоступна (OperationalError)", self.sent[0])
        self.assertIn("/session/", self.sent[0])

    def test_replaying_an_archived_clip_posts_the_same_diagnostics_and_leaves_the_ledger_alone(self):
        request = self.archive(self.now - 119, status="sent", transcript="Напомню, выключить грелку через десять минут.")
        dialogstore.add_trace(self.db, {**TRACE, "ts": self.now - 118})
        voiceclips.link_dialogs(self.db)
        with mock.patch.object(clipfeed, "send_clip", return_value=("tg", 31000, "")) as send, \
                mock.patch.object(clipfeed.clipbot, "BotService"):
            self.assertEqual(clipfeed.send_replay(self.db, request), 0)
        kwargs = send.call_args.kwargs
        self.assertTrue(kwargs["test"])
        self.assertIn("reminder.help", "\n".join(line for _, line in kwargs["diag"]))
        self.assertEqual(kwargs["link"], "🔗 %s/session/%s" % (BASE, DIALOG))
        self.assertEqual(self.ledger(), {})
        self.assertEqual(clipfeed.send_replay(self.db, "20261117T000000-aaaaaa"), 1)

    def linked(self, clip_id):
        conn = cliptruth.connect(self.db)
        try:
            return conn.execute("SELECT dialog_id FROM voice_clips WHERE id=?", (clip_id,)).fetchone()[0]
        finally:
            conn.close()

    def test_a_clip_stays_with_the_dialog_that_answered_it_when_the_next_dialog_opens_seconds_later(self):
        # 2026-11-27 18:24, the owner's «Червоный, это какой?»: the dialog that heard and answered it ran 8 s; the websocket recycle that
        # opened the next (empty) dialog 4.8 s after the clip is inside the new dialog's 5 s lead window and used to take the clip.
        base = self.now - 80
        answer = "«Червоный» — это «красный» по-украински. Если про цвет, то это он."
        conn = dialogstore.init_db(self.db)
        conn.execute("INSERT INTO dialogs(id,station,kind,src,ts_start,ts_end,status,heard,answered,brain) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     ("answering", "M00ZRW3008RAJG", "voice", "docker:x", base, base + 7.7, "serverFinished", '["Червоный, это какой?"]',
                      '["%s"]' % answer, '[{"prompt":"Червоный, это какой?","answer":"%s","ts":%s}]' % (answer, base + 4)))
        conn.execute("INSERT INTO dialogs(id,station,kind,src,ts_start,ts_end,status) VALUES(?,?,?,?,?,?,?)",
                     ("recycled", "M00ZRW3008RAJG", "voice", "docker:x", base + 5.6, base + 5.6, "webSocketClose"))
        conn.commit()
        conn.close()
        self.archive(base + 0.41, status="blacklist", reason="hallucination", transcript="Субтитры делал DimaTorzok", voiced_ms=300)
        request = self.archive(base + 0.79, status="sent", reason="wake_cut:Алиса", transcript="Червоный, это какой?")
        self.assertEqual(self.feed().tick(), 2)
        caption = next(text for text in self.sent if "Червоный" in text)
        self.assertIn("💬 ответ ИИ: " + answer, caption)
        self.assertNotIn("ответ не найден", caption)
        self.assertIn("🔗 %s/session/answering" % BASE, caption)
        self.assertEqual(self.linked(request), "answering")

    def test_a_clip_cut_before_the_first_dialog_line_still_joins_the_dialog_that_starts_next(self):
        # «Dialog started» can trail the first clip of a dialog by a moment: with no dialog started earlier, the nearest one to start joins it.
        base = self.now - 80
        conn = dialogstore.init_db(self.db)
        for dialog_id, start in (("soon", base + 3), ("later", base + 4.5)):
            conn.execute("INSERT INTO dialogs(id,station,kind,src,ts_start,ts_end,status) VALUES(?,?,?,?,?,?,?)",
                         (dialog_id, "M00ZRW3008RAJG", "voice", "docker:x", start, start + 2, "serverFinished"))
        conn.commit()
        conn.close()
        clip = self.archive(base, status="sent", transcript="включи свет")
        voiceclips.link_dialogs(self.db)
        self.assertEqual(self.linked(clip), "soon")

    def test_a_dialog_that_just_ended_does_not_take_the_clip_of_the_next_dialog_that_starts_after_it(self):
        # Chained commands: the wake word of the second is archived after the first dialog ended (inside its 15 s tail) and before the
        # second dialog's «started» line; the clip belongs to the second.
        base = self.now - 80
        conn = dialogstore.init_db(self.db)
        for dialog_id, start, end in (("ended", base - 10, base - 2), ("next", base + 0.4, base + 6)):
            conn.execute("INSERT INTO dialogs(id,station,kind,src,ts_start,ts_end,status) VALUES(?,?,?,?,?,?,?)",
                         (dialog_id, "M00ZRW3008RAJG", "voice", "docker:x", start, end, "serverFinished"))
        conn.commit()
        conn.close()
        clip = self.archive(base, status="activation", transcript="Алиса")
        voiceclips.link_dialogs(self.db)
        self.assertEqual(self.linked(clip), "next")


if __name__ == "__main__":
    unittest.main()
