"""A key paused for billing: the corrector honours the persisted pause and the owner is told once per pause window (#297, #291)."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import asr_correct
import key_pause

DAY = 86400.0


class Billing(Exception):
    """The router's Failover of a key out of credit."""

    def __init__(self, cooldown_seconds=3600.0, resume_at=None, escalate=True):
        super().__init__("billing")
        self.cooldown_seconds, self.resume_at, self.escalate = cooldown_seconds, resume_at, escalate


class Transport(Exception):
    cooldown_seconds = 30


def key(label):
    return SimpleNamespace(label=label, fingerprint="fp-" + label, secret="x")


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class PausedKeys(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.sent = []
        self.calls = []
        self.failures = {}

    def pauses(self):
        return key_pause.KeyPause(Path(self.tmp.name), self.clock, self.sent.append)

    def corrector(self, pauses=None):
        async def post(credential, body, timeout):
            self.calls.append(credential.label)
            failure = self.failures.get(credential.label)
            if failure:
                raise failure
            return '{"text": "включи свет", "confidence": 0.95, "intent": "H"}'

        catalog = lambda: SimpleNamespace(prompt="", items=[])
        monotonic = lambda: self.clock.now
        return asr_correct.Corrector(lambda: [key("one"), key("two")], post, catalog, settings=lambda: dict(asr_correct.DEFAULTS),
                                     now=monotonic, pauses=pauses or self.pauses())

    def ask(self, corrector):
        return asyncio.run(corrector._ask(dict(asr_correct.DEFAULTS), "system", "message", 5.0))

    def test_a_billing_pause_lasts_to_the_provider_resume_time_not_ten_minutes_and_survives_a_restart(self):
        resume = self.clock.now + 5 * DAY
        self.failures["one"] = Billing(resume_at=resume)
        first = self.corrector()
        first._next = -1   # start with the first key
        self.assertEqual(self.ask(first)[1], "ok")
        self.assertEqual(self.calls, ["one", "two"])
        self.calls.clear()
        self.clock.now += 3600                      # long past the old 10 minute cap
        for corrector in (first, self.corrector()):  # the same process and a restarted one
            for _ in range(4):
                self.assertEqual(self.ask(corrector)[1], "ok")
        self.assertNotIn("one", self.calls, "the paused key is never probed before its resume time")
        self.clock.now = resume + 1
        self.calls.clear()
        self.failures.clear()
        restarted = self.corrector()
        for _ in range(2):
            self.ask(restarted)
        self.assertIn("one", self.calls, "after the resume time the key is probed again")

    def test_a_pause_the_router_stored_is_honoured_and_a_transport_error_pauses_nothing_persistent(self):
        self.pauses().pause("fp-one", self.clock.now + DAY)
        self.failures["two"] = Transport()
        corrector = self.corrector()
        self.assertEqual(self.ask(corrector)[1], "no_key")   # only «two» was live and it failed
        self.assertEqual(self.calls, ["two"])
        self.assertIsNone(self.pauses().paused_until("fp-two"))
        self.assertEqual(self.sent, [])

    def test_a_billing_failure_without_a_resume_time_backs_off_one_then_three_hours(self):
        self.failures["one"] = Billing(cooldown_seconds=60.0)
        corrector = self.corrector()
        corrector._next = -1
        self.ask(corrector)
        self.assertAlmostEqual(self.pauses().paused_until("fp-one") - self.clock.now, 3600, delta=1)
        self.clock.now += 3601
        corrector._next = -1
        self.ask(corrector)
        self.assertAlmostEqual(self.pauses().paused_until("fp-one") - self.clock.now, 10800, delta=1)


class OncePerWindow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.sent = []

    def pauses(self):
        return key_pause.KeyPause(Path(self.tmp.name), self.clock, self.sent.append)

    def test_the_first_pause_alerts_naming_the_slot_and_the_reason_and_repeated_skips_do_not(self):
        until = self.clock.now + DAY
        self.assertTrue(self.pauses().alert_once("fp-one", "key 1", "billing", until))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("key 1", self.sent[0])
        self.assertIn("billing", self.sent[0])
        for _ in range(5):
            self.assertFalse(self.pauses().alert_once("fp-one", "key 1", "billing", until), "a restart or a skip is not a new window")
        self.assertEqual(len(self.sent), 1)

    def test_a_key_that_failed_again_after_its_pause_ended_alerts_for_the_new_window(self):
        self.assertTrue(self.pauses().alert_once("fp-one", "key 1", "billing", self.clock.now + 3600))
        self.clock.now += 3601
        self.assertTrue(self.pauses().alert_once("fp-one", "key 1", "billing", self.clock.now + 10800))
        self.assertEqual(len(self.sent), 2)

    def test_each_key_has_its_own_window(self):
        until = self.clock.now + DAY
        self.assertTrue(self.pauses().alert_once("fp-one", "key 1", "billing", until))
        self.assertTrue(self.pauses().alert_once("fp-two", "key 2", "billing", until))
        self.assertEqual(len(self.sent), 2)

    def test_the_corrector_alerts_once_when_its_key_runs_dry_and_stays_quiet_while_it_skips_it(self):
        failures = {"one": Billing(resume_at=self.clock.now + DAY)}

        async def post(credential, body, timeout):
            if credential.label in failures:
                raise failures[credential.label]
            return '{"text": "x", "confidence": 0.1, "intent": "U"}'

        corrector = asr_correct.Corrector(lambda: [key("one"), key("two")], post, lambda: None, now=self.clock, pauses=self.pauses())
        for _ in range(6):
            asyncio.run(corrector._ask(dict(asr_correct.DEFAULTS), "s", "m", 5.0))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("one", self.sent[0])


if __name__ == "__main__":
    unittest.main()
