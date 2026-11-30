"""The proactive clarification (#307) through the adapter's own turn path: a phrase nobody could read is answered with the
likely actions drawn from the live Home Assistant, as a short question; a «да» does it with one standard service call; a bare
repeat request is never spoken. The incident is the recorded one (traces 125/126, 2026-11-26): «Ставьте их на паузу.» with the
television playing."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer

import ha_client
import ha_fakes
from adapter import Adapter
from test_correction import Clock, FakeCore

HEADERS = {"Authorization": "Bearer test-only-token"}
TV = "media_player.televizor"


def home(tv_state="playing", with_tv=True):
    states = [ha_fakes.entity("light.studio_lamp", "on", friendly_name="Лампа в студии"),
              ha_fakes.entity("climate.upstairs", "off", friendly_name="Кондиционер наверху")]
    if with_tv:
        states.append(ha_fakes.entity(TV, tv_state, friendly_name="Телевизор"))
    return states


class ClarifyCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.fake = ha_fakes.FakeHomeAssistant(home())
        self.addCleanup(self.fake.close)
        self.env = {"AISIS_ALLOWED_STATIONS": "st1", "AISIS_STATE_DB": self.dir.name + "/adapter.sqlite3", "AISIS_MEMORY": "0",
                    "AISIS_UTTERANCE_TRACE": "off", "AISIS_CHATGPT_COMMAND": "[]", "AISIS_ADAPTER_TOKEN": "test-only-token"}
        self.store = ha_client.Store(Path(self.dir.name) / "connection.json")
        self.store.save(ha_client.Connection(self.fake.url, "long_lived", "llat"))
        patcher = mock.patch("correction.import_core", return_value=FakeCore())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def adapter(self, brain="Повтори?", **extra):
        adapter = Adapter({**self.env, **extra})
        adapter.ha_client = ha_client.HaClient(self.store, discover_fn=lambda **_: [])
        adapter.turn = AsyncMock(return_value=brain)
        adapter.start = AsyncMock()
        adapter.close = AsyncMock()
        self.clock = Clock()
        adapter.intents.monotonic = self.clock
        return adapter

    async def spoken(self, adapter, text):
        ws = AsyncMock()
        ws.closed = False
        data = {"text": text, "metadata": {"stationId": "st1"}}
        await adapter._process_turn(ws, data)
        reply = ws.send_json.await_args.args[0]["data"]
        return reply["text"], reply["shouldListen"]

    def service_calls(self):
        """The service calls Home Assistant received (the client calls them over its websocket): (path, body)."""
        return [(path, body) for kind, path, body in self.fake.requests if kind == "WS" and path.startswith("/api/services/")]

    def paused_calls(self):
        return [call for call in self.service_calls() if call[0].endswith("/media_pause")]


class IncidentTests(ClarifyCase):
    async def test_the_misheard_pause_asks_about_the_playing_tv_and_a_yes_pauses_it(self):
        adapter = await self.adapter()
        said, listen = await self.spoken(adapter, "Ставьте их на паузу.")
        self.assertEqual(said, "Поставить телевизор на паузу?")
        self.assertTrue(listen)                        # the microphone stays open for the answer
        adapter.turn.assert_not_awaited()              # nothing waited two seconds for the brain
        self.assertEqual(self.paused_calls(), [])      # a guess runs nothing before the yes

        said, _ = await self.spoken(adapter, "да")
        self.assertEqual(self.paused_calls(), [("/api/services/media_player/media_pause", {"entity_id": TV})])
        self.assertEqual(self.fake.states[TV]["state"], "paused")
        self.assertIn("пауз", said.lower())
        self.assertNotIn("повтор", said.lower())

    async def test_a_no_offers_what_the_home_can_do_instead_of_asking_to_repeat(self):
        adapter = await self.adapter()
        await self.spoken(adapter, "Ставьте их на паузу.")
        said, listen = await self.spoken(adapter, "нет")
        self.assertEqual(self.paused_calls(), [])
        self.assertNotIn("повтор", said.lower())
        self.assertEqual(said, "Тогда что сделать?")   # no list of the home's kinds of action: it only costs speech time
        self.assertTrue(listen)

    async def test_a_paused_tv_is_offered_to_continue_not_to_pause(self):
        self.fake.states[TV]["state"] = "paused"
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "продолжите просмотр телика")
        self.assertEqual(said, "Продолжить телевизор?")

    async def test_without_a_tv_in_the_catalog_no_question_names_one(self):
        self.fake.states.pop(TV)
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "Ставьте их на паузу.")
        self.assertNotIn("телевизор", said.lower())
        self.assertNotIn("повтор", said.lower())

    async def test_a_misheard_media_key_is_not_offered_because_a_yes_to_it_would_press_nothing(self):
        """The turn answers a media key only with «ничего не играет» (the container presses it), so «Вы имели в виду «дальше»?» would end in a
        «да» that does nothing while the TV plays. The TV's own pause stays the one question for the recorded incident."""
        for heard in ("далше", "назат", "продолжыть"):
            with self.subTest(heard=heard):
                adapter = await self.adapter()
                said, _ = await self.spoken(adapter, heard)
                self.assertNotIn("имели в виду", said)
                self.assertNotIn("Продолжить?", said)
                self.assertEqual(await adapter.intents.clarifier.options("st1", heard, floor=0.5), [])
                said, _ = await self.spoken(adapter, "да")
                self.assertNotIn("ничего не играет", said.lower())
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "Ставьте их на паузу.")
        self.assertEqual(said, "Поставить телевизор на паузу?")


class UnknownDeviceTests(ClarifyCase):
    """The recorded one (2026-11-29, 01:59): «Выключи ультралампу.» after «Включи ультра лампу.» worked. The quasar layer did not match the glued
    name and the grammar's catch-all answered «Такого устройства я не знаю.» about a lamp that is in the catalog."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fake.states["light.studio_ultra_lamp"] = ha_fakes.entity("light.studio_ultra_lamp", "on", friendly_name="Ультра лампа")

    def off_calls(self):
        return [call for call in self.service_calls() if call[0].endswith("/turn_off")]

    async def test_a_device_name_glued_together_runs_the_lamp_it_names(self):
        adapter = await self.adapter()
        said, listen = await self.spoken(adapter, "Выключи ультралампу.")
        self.assertEqual(self.off_calls(), [("/api/services/light/turn_off", {"entity_id": "light.studio_ultra_lamp"})])
        self.assertEqual(said, "Ультра лампа выключена.")     # what was observed, said; no question: the name is the catalog's, only spelled together
        self.assertFalse(listen)

    async def test_a_name_that_is_only_near_is_asked_about_and_runs_nothing_before_the_yes(self):
        adapter = await self.adapter()
        said, listen = await self.spoken(adapter, "Выключи ультра ламбу.")
        self.assertEqual(said, "Выключить ультра лампу?")
        self.assertTrue(listen)
        self.assertEqual(self.off_calls(), [])                 # nothing runs before the yes
        await self.spoken(adapter, "да")
        self.assertEqual(self.off_calls(), [("/api/services/light/turn_off", {"entity_id": "light.studio_ultra_lamp"})])

    async def test_a_device_the_home_does_not_have_is_still_refused(self):
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "Выключи вытяжку.")
        self.assertEqual(said, "Такого устройства я не знаю.")
        self.assertEqual(self.off_calls(), [])


class BareVerbTests(ClarifyCase):
    """A bare «выключи» names what is on instead of asking «Что именно?» (ticket #318); nothing runs without a spoken yes."""

    def off_calls(self):
        return [call for call in self.service_calls() if call[0].endswith("/turn_off")]

    async def test_a_bare_off_with_one_lamp_on_asks_to_switch_that_lamp_off(self):
        adapter = await self.adapter()
        said, listen = await self.spoken(adapter, "выключи")
        self.assertEqual(said, "Выключить лампу в студии?")
        self.assertTrue(listen)
        self.assertEqual(self.off_calls(), [])                    # the question runs nothing
        adapter.turn.assert_not_awaited()
        await self.spoken(adapter, "да")
        self.assertEqual(self.off_calls(), [("/api/services/light/turn_off", {"entity_id": "light.studio_lamp"})])

    async def test_a_no_to_the_bare_off_runs_nothing(self):
        adapter = await self.adapter()
        await self.spoken(adapter, "Алиса, выключи.")
        said, _ = await self.spoken(adapter, "нет")
        self.assertEqual(self.off_calls(), [])
        self.assertNotIn("повтор", said.lower())

    async def test_several_lamps_on_ask_the_short_question_without_listing_them(self):
        for name in ("light.hall", "light.kitchen", "light.bed"):
            self.fake.states[name] = ha_fakes.entity(name, "on", friendly_name={"light.hall": "Свет в прихожей", "light.kitchen": "Свет на кухне",
                                                                                "light.bed": "Свет в спальне"}[name])
        adapter = await self.adapter()
        said, listen = await self.spoken(adapter, "выключи")
        self.assertTrue(listen)
        self.assertEqual(said, "Что выключить?")                  # the lamps are not read out
        self.assertEqual(self.off_calls(), [])

    async def test_a_bare_on_offers_the_paused_player_and_nothing_else(self):
        self.fake.states[TV]["state"] = "paused"
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "включи")
        self.assertEqual(said, "Продолжить телевизор?")

    async def test_with_nothing_on_the_generic_question_stays(self):
        self.fake.states["light.studio_lamp"]["state"] = "off"
        adapter = await self.adapter()
        said, listen = await self.spoken(adapter, "выключи")
        self.assertEqual(said, "Что именно?")
        self.assertTrue(listen)


class NothingToOfferTests(ClarifyCase):
    async def test_the_brain_asking_to_repeat_becomes_what_was_heard_and_what_can_be_done(self):
        adapter = await self.adapter(brain="Повтори?")
        said, _ = await self.spoken(adapter, "мумба юмба тарабарщина")
        self.assertIn("мумба юмба тарабарщина", said)
        self.assertEqual(said, "Прозвучало «мумба юмба тарабарщина», но что сделать, не ясно.")
        self.assertNotIn("повтор", said.lower())

    async def test_a_brain_answer_that_is_an_answer_is_kept(self):
        adapter = await self.adapter(brain="Столица Австралии — Канберра.")
        self.assertEqual(await self.spoken(adapter, "столица австралии"), ("Столица Австралии — Канберра.", False))

    async def test_a_turn_without_speech_says_so_and_what_can_be_done(self):
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "")
        self.assertEqual(said, "Ничего не расслышал. Что сделать?")
        self.assertNotIn("повтор", said.lower())

    async def test_an_unreachable_home_still_gets_a_line_that_names_what_was_heard(self):
        self.fake.stop_listening()
        adapter = await self.adapter(brain="Не расслышал, уточни.")
        said, _ = await self.spoken(adapter, "тарабарщина")
        self.assertIn("тарабарщина", said)
        self.assertNotIn("повтор", said.lower())
        self.assertNotIn("уточни", said.lower())

    async def test_with_the_grammar_in_shadow_no_question_is_opened_nobody_could_answer(self):
        adapter = await self.adapter(AISIS_INTENT_GRAMMAR="shadow")
        said, listen = await self.spoken(adapter, "Ставьте их на паузу.")
        self.assertEqual(said, "Прозвучало «Ставьте их на паузу», но что сделать, не ясно.")
        self.assertFalse(listen)
        self.assertEqual(adapter.intents.correction, None)       # no dialog engine was even built
        self.assertEqual([r for r in self.fake.requests if r[0] == "GET" and r[1].startswith("/api/states")], [])      # and Home Assistant was not read for it

    async def test_an_emergency_phrase_is_never_turned_into_a_question(self):
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "вызови скорую")
        self.assertIn("двенадцать", said)              # the grammar's own emergency answer, before any clarifier


class NamedLightTests(ClarifyCase):
    """A light said by the name the catalog has, spelled together, apart, with a hyphen, in another case or as a diminutive, is that one light
    and runs; a name that is only near asks one short question; words that are no name, and what was not said as a command, run nothing.
    The recorded ones: 2026-11-29 01:59 «Выключи ультралампу.» (refused as an unknown device), 2026-11-28 20:13 «Включи студию.» (the quasar
    layer played a library track named «Студию» although the home has a light of that name) and «Пальцы.» for the owner's «Хватит»."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fake.states["light.studio_ultra_lamp"] = ha_fakes.entity("light.studio_ultra_lamp", "on", friendly_name="Ультра лампа")
        self.fake.states["light.studio_main"] = ha_fakes.entity("light.studio_main", "unavailable", friendly_name="Студия")
        # the socket behind the same lamp carries the same name: a spoken name is the light's, never the socket's
        self.fake.states["switch.studio_ultra_lamp"] = ha_fakes.entity("switch.studio_ultra_lamp", "on", friendly_name="Ультра лампа")

    def switched(self):
        return [call for call in self.service_calls() if "/turn_o" in call[0]]

    async def test_every_spelling_of_the_name_runs_the_one_lamp_it_names(self):
        for text in ("Выключи ультралампу.", "выключи ультра лампу", "Выключи ультра-лампу.", "ВЫКЛЮЧИ УЛЬТРА ЛАМПУ", "Алиса, выключи ультралампочку",
                     "выключи ультра лампочку", "выключить ультралампу", "погаси ультралампу", "выключи ультралампа", "ультралампу выключи",
                     "ультра лампу выключи"):
            with self.subTest(text=text):
                self.fake.states["light.studio_ultra_lamp"]["state"] = "on"
                before = len(self.switched())
                adapter = await self.adapter()
                said, listen = await self.spoken(adapter, text)
                self.assertEqual(self.switched()[before:], [("/api/services/light/turn_off", {"entity_id": "light.studio_ultra_lamp"})])
                self.assertEqual(said, "Ультра лампа выключена.")
                self.assertFalse(listen)

    async def test_the_on_command_runs_whatever_the_lamp_state_is(self):
        for state in ("off", "on"):
            with self.subTest(state=state):
                self.fake.states["light.studio_ultra_lamp"]["state"] = state
                before = len(self.switched())
                adapter = await self.adapter()
                said, _ = await self.spoken(adapter, "Включи ультралампу.")
                self.assertEqual(self.switched()[before:], [("/api/services/light/turn_on", {"entity_id": "light.studio_ultra_lamp"})])
                self.assertEqual(said, "Ультра лампа включена.")

    async def test_words_that_are_not_the_name_run_nothing(self):
        for text in ("Включи пальцы.", "Пальцы.", "Ультралампу.", "Не выключай ультралампу.", "Выключить ультралампу?", "Выключи ультралампу пальцы.",
                     "Хватит.", "Выключи ультра.", "Включи лампочку.", "Выключи ультралампу, ты слышишь?"):
            with self.subTest(text=text):
                adapter = await self.adapter()
                await self.spoken(adapter, text)
                self.assertEqual(self.switched(), [])

    async def test_two_lights_of_one_name_ask_and_choose_nothing(self):
        self.fake.states["light.studio_ultra_lamp_two"] = ha_fakes.entity("light.studio_ultra_lamp_two", "on", friendly_name="Ультра лампа")
        adapter = await self.adapter()
        said, listen = await self.spoken(adapter, "Выключи ультралампу.")
        self.assertEqual(self.switched(), [])
        self.assertTrue(said.endswith("?"))
        self.assertTrue(listen)

    async def test_a_light_the_home_sees_unavailable_is_said_so_not_called_unknown_or_played(self):
        adapter = await self.adapter()
        said, _ = await self.spoken(adapter, "Включи студию.")
        self.assertEqual(said, "Студия сейчас недоступна.")
        self.assertEqual(self.switched(), [])

    async def test_a_noise_word_is_no_answer_to_a_question_and_a_stop_word_is_no_yes(self):
        for answer in ("Пальцы.", "Хватит.", "Стоп.", "Включи пальцы."):
            with self.subTest(answer=answer):
                adapter = await self.adapter()
                said, listen = await self.spoken(adapter, "Выключи.")
                self.assertTrue(listen)
                self.assertTrue(said.endswith("?"))                    # «Что выключить?»: two lamps are on
                await self.spoken(adapter, answer)
                self.assertEqual(self.switched(), [])


class MusicGuardTests(ClarifyCase):
    """The quasar layer plays what `/music/play` finds for «включи <words>»: the first library item whose title equals them. Words that name
    something of the home, or a statement about the speaker, are no title (2026-11-28 20:13 «Включи студию.» played the track «Студию»;
    2026-11-23 «Включи, я работаю.» played «Я работаю»). `no_match` is the contract's answer: the utterance goes on to the home and the brain."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fake.states["light.studio_ultra_lamp"] = ha_fakes.entity("light.studio_ultra_lamp", "on", friendly_name="Ультра лампа")
        self.fake.states["light.studio_main"] = ha_fakes.entity("light.studio_main", "unavailable", friendly_name="Студия")

    async def post(self, body):
        adapter = await self.adapter()
        found = {"ok": True, "matched": {"name": "Что-то", "media_type": "track"}}
        with mock.patch("music_airplay.music_play", return_value=found) as play:
            async with TestClient(TestServer(adapter.app())) as client:
                response = await client.post("/music/play", json=body, headers=HEADERS)
                return await response.json(), play

    async def test_what_names_the_home_or_the_speaker_is_never_played(self):
        for query in ("студию", "ультралампу", "ультра лампу", "ультра лампочку", "гостиную", "кухню", "я работаю", "мне скучно"):
            with self.subTest(query=query):
                answer, play = await self.post({"query": query})
                self.assertEqual(answer["err"], "no_match")
                self.assertFalse(answer["ok"])
                play.assert_not_called()

    async def test_a_band_a_track_and_an_explicit_kind_still_play(self):
        for body in ({"query": "queen"}, {"query": "звери"}, {"query": "студию", "media_type": "track"}, {"query": "6 pistols", "strict": True},
                     {"query": "я работаю", "media_type": "track"}):
            with self.subTest(body=body):
                answer, play = await self.post(body)
                self.assertTrue(answer["ok"])
                play.assert_called_once()

    async def test_when_the_home_cannot_be_read_the_grammars_room_words_still_guard(self):
        self.fake.stop_listening()
        answer, play = await self.post({"query": "студию"})
        self.assertEqual(answer["err"], "no_match")
        play.assert_not_called()


class GarbageRunsNothingTests(ClarifyCase):
    """Garbage speech never causes an action (the owner's rule; docs/research/intent-coverage-audit-2026-11.md). Every phrase below is a transcript the
    recogniser really produced in the two weeks to 2026-11-29 for noise, captions, a mumbled word or talk that was no command; the home has lights that
    are on and off, a lamp under a name close to some of them, an air conditioner and a television. Not one service call may be made."""

    GARBAGE = ("Пальцы.", "Продолжение следует.", "Продолжение следует...", "Субтитры создавал DimaTorzok", "Редактор субтитров А.Семкин", "Девушки отдыхают.",
               "Танер из Танбикс.", "Лисы.", "Я лисен.", "Малис.", "Какая бы года.", "Ай, извините, рейку.", "Прячь вверх.", "Слава!", "Исполнители.",
               "Программа с четыре.", "Червоный, это какой?", "Какой статус у коляна?", "в туалете.", "кондиционерных травматажей на нагреве.",
               "Комнаты, гирлянда, люстра.", "Кондей 2, гирлянда, люстра.", "Толиса в эфирционерном трамотаже на нагреве.", "Ставьте их на паузу.",
               "Включи.  Редактор субтитров А.Семкин Корректор А.Егорова", "Хватит.", "Ультра.", "лампа", "лампочка", "студия", "Включить.", "Выключить.")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fake.states["light.studio_ultra_lamp"] = ha_fakes.entity("light.studio_ultra_lamp", "on", friendly_name="Ультра лампа")
        self.fake.states["light.studio_main"] = ha_fakes.entity("light.studio_main", "off", friendly_name="Студия")

    async def test_the_recorded_garbage_calls_nothing_at_home(self):
        for text in self.GARBAGE:
            with self.subTest(text=text):
                adapter = await self.adapter()
                await self.spoken(adapter, text)
                self.assertEqual(self.service_calls(), [])

    async def test_a_noise_word_after_a_clarifying_question_calls_nothing_either(self):
        for first in ("Включить.", "Выключить.", "Ставьте их на паузу."):
            for answer in ("Пальцы.", "Хватит.", "Продолжение следует.", "Ультра.", "лампа", "студия", "Лисы.", "Слава!"):
                with self.subTest(first=first, answer=answer):
                    adapter = await self.adapter()
                    await self.spoken(adapter, first)
                    await self.spoken(adapter, answer)
                    self.assertEqual(self.service_calls(), [])


if __name__ == "__main__":
    unittest.main()
