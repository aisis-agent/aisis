"""Two speakers hear one utterance: exactly one session acts (utterance_arbiter)."""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from utterance_arbiter import ACT, DUPLICATE, Arbiter, same_utterance

SENTENCE = "Алиса, включи кондиционер на втором этаже на обогрев."


@pytest.mark.parametrize("first, second", [
    (SENTENCE, SENTENCE),
    (SENTENCE, "включи кондиционер на втором этаже на обогрев"),                      # wake word cut off on one speaker
    (SENTENCE, "Алиса, ключи кондиционер на втором этаже на обогрев."),               # one word misheard
    ("Алиса, громче", "Громче."),                                                        # one-word command
    ("Алиса, включи кондиционер на втором этаже.", "Алиса, включи кондиционер на втором этаже на обогрев."),   # tail cut off
    ("Алиса, выключи свет на кухне", "Алиса, отключи свет на кухне"),                  # the same polarity, another word
])
def test_same_sentence_heard_by_two_microphones(first, second):
    assert same_utterance(first, second)


@pytest.mark.parametrize("first, second", [
    ("Алиса, включи свет на кухне", "Алиса, выключи свет на кухне"),
    ("Алиса, поставь таймер на десять минут", "Алиса, поставь таймер на пять минут"),
    ("Алиса, громкость 5", "Алиса, громкость 7"),
    ("Алиса, громче", "Алиса, выключи свет на кухне"),
    ("Алиса, включи кондиционер на втором этаже", "Алиса, поставь таймер на десять минут"),
    ("", SENTENCE),
    ("Алиса.", SENTENCE),                                                                # the wake word alone says nothing
])
def test_different_commands_are_not_the_same_utterance(first, second):
    assert not same_utterance(first, second)


@pytest.mark.parametrize("first, second", [
    # the same words, swapped between the actions or between the targets: another command, not another microphone
    ("Алиса, включи свет и выключи кондиционер", "Алиса, выключи свет и включи кондиционер"),
    ("Алиса, включи свет и кондиционер", "Алиса, включи кондиционер и свет"),
    ("Алиса, поставь будильник на семь и таймер на пять", "Алиса, поставь будильник на пять и таймер на семь"),
    ("Алиса, включи кондиционер в спальне и выключи на кухне", "Алиса, включи кондиционер на кухне и выключи в спальне"),
])
def test_the_same_words_in_another_order_are_another_command(first, second):
    assert not same_utterance(first, second)


@pytest.mark.parametrize("first, second", [
    ("Алиса, добавь громкость", "Алиса, убавь громкость"),                              # alike enough for the similarity ratio
    ("Алиса, прибавь громкость", "Алиса, убавь громкость"),
    ("Алиса, увеличь яркость", "Алиса, уменьши яркость"),
    ("Алиса, открой шторы", "Алиса, закрой шторы"),
    ("Алиса, следующий трек", "Алиса, предыдущий трек"),
    ("Алиса, сделай потеплее", "Алиса, сделай похолоднее"),
])
def test_opposite_actions_are_never_one_misheard_word(first, second):
    assert not same_utterance(first, second)


@pytest.mark.parametrize("first, second", [
    ("Алиса, поставь таймер на двенадцать минут", "Алиса, поставь таймер на двадцать минут"),
    ("Алиса, поставь таймер на шестнадцать минут", "Алиса, поставь таймер на семнадцать минут"),
    ("Алиса, поставь таймер на тринадцать минут", "Алиса, поставь таймер на тридцать минут"),
    ("Алиса, поставь таймер на пятьдесят минут", "Алиса, поставь таймер на шестьдесят минут"),
    ("Алиса, включи кондиционер на втором этаже", "Алиса, включи кондиционер на первом этаже"),
    ("Алиса, температура двадцать два", "Алиса, температура двадцать три"),
    ("Алиса, температура 22", "Алиса, температура 23"),
])
def test_numerals_outside_the_short_list_are_not_one_misheard_word(first, second):
    assert not same_utterance(first, second)


@pytest.mark.parametrize("short, long", [
    ("Алиса, включи свет", "Алиса, включи свет и выключи кондиционер"),                # a second action only one speaker heard
    ("Алиса, включи свет", "Алиса, включи свет на кухне и добавь громкость"),
    ("Алиса, поставь таймер на", "Алиса, поставь таймер на десять минут"),             # the number only one speaker heard
    ("Алиса, включи кондиционер на", "Алиса, включи кондиционер на втором этаже"),
    ("Алиса, включи кондиционер на втором этаже", "кондиционер на втором этаже"),      # the action only one speaker heard
])
def test_an_action_or_a_number_only_one_transcript_has_is_another_command(short, long):
    assert not same_utterance(short, long)
    assert not same_utterance(long, short)


def run(coroutine):
    return asyncio.run(coroutine)


async def answer(arbiter, session, text, level):
    """What the gateway does: claim, and once the final is out, commit."""
    verdict = await arbiter.claim(session, text, level)
    if verdict == ACT:
        await arbiter.commit(session)
    return verdict


def test_a_lone_speaker_never_waits():
    async def scenario():
        arbiter = Arbiter(grace=5.0)
        only = arbiter.open()
        started = time.monotonic()
        verdict = await arbiter.claim(only, SENTENCE, level=10.0)
        return verdict, time.monotonic() - started
    verdict, waited = run(scenario())
    assert verdict == ACT
    assert waited < 0.5


def test_two_speakers_one_utterance_the_louder_acts():
    async def scenario():
        arbiter = Arbiter(grace=2.0)
        far, near = arbiter.open(), arbiter.open()
        verdicts = await asyncio.gather(answer(arbiter, far, SENTENCE, level=8.0),
                                        answer(arbiter, near, "включи кондиционер на втором этаже на обогрев", level=30.0))
        return verdicts, near.id, far.winner
    (far_verdict, near_verdict), near_id, winner = run(scenario())
    assert (far_verdict, near_verdict) == (DUPLICATE, ACT)
    assert winner == near_id


def test_equal_levels_the_session_that_opened_first_acts():
    async def scenario():
        arbiter = Arbiter(grace=2.0)
        first, second = arbiter.open(), arbiter.open()
        return await asyncio.gather(answer(arbiter, second, SENTENCE, level=20.0), answer(arbiter, first, SENTENCE, level=21.0))
    second_verdict, first_verdict = run(scenario())
    assert (first_verdict, second_verdict) == (ACT, DUPLICATE)


def test_different_commands_at_the_same_moment_both_act():
    async def scenario():
        arbiter = Arbiter(grace=2.0)
        kitchen, bedroom = arbiter.open(), arbiter.open()
        return await asyncio.gather(answer(arbiter, kitchen, "Алиса, выключи свет на кухне", level=20.0),
                                    answer(arbiter, bedroom, "Алиса, поставь таймер на десять минут", level=9.0))
    assert run(scenario()) == [ACT, ACT]


def test_swapped_action_and_target_pairs_at_the_same_moment_both_act():
    async def scenario():
        arbiter = Arbiter(grace=2.0)
        one, other = arbiter.open(), arbiter.open()
        return await asyncio.gather(answer(arbiter, one, "Алиса, включи свет и выключи кондиционер", level=20.0),
                                    answer(arbiter, other, "Алиса, выключи свет и включи кондиционер", level=9.0))
    assert run(scenario()) == [ACT, ACT]


def test_a_person_repeating_a_command_on_one_speaker_is_not_a_duplicate():
    async def scenario():
        arbiter = Arbiter(grace=2.0)
        first = arbiter.open()
        assert await answer(arbiter, first, SENTENCE, level=20.0) == ACT
        await arbiter.close(first)
        second = arbiter.open()     # the same speaker, a new session: the intervals do not overlap
        return await arbiter.claim(second, SENTENCE, level=20.0)
    assert run(scenario()) == ACT


def test_sessions_opened_far_apart_are_not_partners_even_when_both_are_open():
    async def scenario():
        clock = [0.0]
        arbiter = Arbiter(window=2.0, grace=0.2, clock=lambda: clock[0])
        early = arbiter.open()
        clock[0] = 10.0
        late = arbiter.open()
        return await arbiter.claim(early, SENTENCE, level=20.0), await arbiter.claim(late, SENTENCE, level=5.0)
    assert run(scenario()) == (ACT, ACT)


def test_a_partner_that_hears_only_noise_does_not_hold_the_other_one_back():
    async def scenario():
        arbiter = Arbiter(grace=5.0)
        speaker, noisy = arbiter.open(), arbiter.open()
        started = time.monotonic()
        claim = asyncio.ensure_future(arbiter.claim(speaker, SENTENCE, level=20.0))
        await asyncio.sleep(0.05)
        assert not claim.done()                      # waits while the partner is still recognizing
        await arbiter.abstain(noisy)                 # the partner's transcript was a hallucination
        return await claim, time.monotonic() - started
    verdict, waited = run(scenario())
    assert verdict == ACT
    assert waited < 1.0


def test_a_silent_partner_delays_the_answer_by_the_grace_at_most():
    async def scenario():
        arbiter = Arbiter(grace=0.3)
        speaker, _silent = arbiter.open(), arbiter.open()
        started = time.monotonic()
        verdict = await arbiter.claim(speaker, SENTENCE, level=20.0)
        return verdict, time.monotonic() - started
    verdict, waited = run(scenario())
    assert verdict == ACT
    assert 0.25 <= waited < 0.5      # the grace, not the grace plus the commit wait that only a chosen winner needs


def test_a_late_partner_loses_to_the_session_that_already_acted_even_when_louder():
    async def scenario():
        arbiter = Arbiter(grace=0.2)
        quiet, loud = arbiter.open(), arbiter.open()
        first = await answer(arbiter, quiet, SENTENCE, level=6.0)      # the loud partner is still recognizing, grace runs out
        second = await arbiter.claim(loud, SENTENCE, level=60.0)
        return first, second, quiet.id, loud.winner
    first, second, quiet_id, winner = run(scenario())
    assert (first, second) == (ACT, DUPLICATE)
    assert winner == quiet_id


def test_three_speakers_one_utterance_one_action():
    async def scenario():
        arbiter = Arbiter(grace=2.0)
        sessions = [arbiter.open() for _ in range(3)]
        levels = [12.0, 40.0, 25.0]
        return await asyncio.gather(*(answer(arbiter, s, SENTENCE, level=l) for s, l in zip(sessions, levels)))
    assert run(scenario()) == [DUPLICATE, ACT, DUPLICATE]


def test_a_partner_whose_claim_was_cancelled_does_not_swallow_the_answer():
    async def scenario():
        arbiter = Arbiter(grace=5.0)
        loud, quiet = arbiter.open(), arbiter.open()
        waiting = asyncio.ensure_future(arbiter.claim(loud, SENTENCE, level=60.0))   # waits: the quiet partner is still recognizing
        await asyncio.sleep(0.05)
        waiting.cancel()                                                              # its websocket went away
        await asyncio.gather(waiting, return_exceptions=True)
        await arbiter.close(loud)
        return await arbiter.claim(quiet, SENTENCE, level=5.0)
    assert run(scenario()) == ACT


def test_a_loser_is_not_rejected_until_the_chosen_winner_has_committed():
    async def scenario():
        arbiter = Arbiter(grace=0.15)
        quiet, loud, silent = arbiter.open(), arbiter.open(), arbiter.open()   # the third never says anything
        first = asyncio.ensure_future(arbiter.claim(quiet, SENTENCE, level=6.0))
        await asyncio.sleep(0.05)
        second = asyncio.ensure_future(arbiter.claim(loud, SENTENCE, level=60.0))
        await asyncio.sleep(0.08)
        second.cancel()                                  # the louder speaker's websocket drops before it committed
        await asyncio.gather(second, return_exceptions=True)
        await arbiter.close(loud)
        return await first
    assert run(scenario()) == ACT                        # somebody must answer


def test_levels_within_three_db_tie_whatever_the_bucket_boundaries():
    async def scenario():
        arbiter = Arbiter(grace=2.0)
        earlier, later = arbiter.open(), arbiter.open()
        return await asyncio.gather(answer(arbiter, earlier, SENTENCE, level=100.0), answer(arbiter, later, SENTENCE, level=110.0))
    assert run(scenario()) == [ACT, DUPLICATE]           # 0.83 dB apart: the session that opened first acts


# --- the winner's final may fail to go out -------------------------------------------------------------------------------------------

def test_a_partner_waits_for_the_winner_final_and_is_a_duplicate_once_it_went_out():
    async def scenario():
        arbiter = Arbiter(grace=1.0)
        winner, partner = arbiter.open(), arbiter.open()
        assert await arbiter.claim(winner, SENTENCE, level=60.0) == ACT          # decided, its final not out yet (second opinion, send)
        late = asyncio.ensure_future(arbiter.claim(partner, SENTENCE, level=5.0))
        await asyncio.sleep(0.05)
        assert not late.done()                                                   # not rejected on a promise
        await arbiter.commit(winner)
        return await late
    assert run(scenario()) == DUPLICATE


def test_a_winner_whose_final_failed_to_send_gives_the_answer_to_a_waiting_partner():
    async def scenario():
        arbiter = Arbiter(grace=1.0)
        winner, partner = arbiter.open(), arbiter.open()
        assert await arbiter.claim(winner, SENTENCE, level=60.0) == ACT
        late = asyncio.ensure_future(arbiter.claim(partner, SENTENCE, level=5.0))
        await asyncio.sleep(0.05)
        started = time.monotonic()
        await arbiter.release(winner)                                            # the websocket closed under the final
        return await late, time.monotonic() - started
    verdict, waited = run(scenario())
    assert verdict == ACT
    assert waited < 0.5


def test_a_winner_whose_session_closed_before_its_final_gives_the_answer_back():
    async def scenario():
        arbiter = Arbiter(grace=1.0)
        winner, partner = arbiter.open(), arbiter.open()
        assert await arbiter.claim(winner, SENTENCE, level=60.0) == ACT
        await arbiter.close(winner)                                              # cancelled while the final was being prepared
        return await arbiter.claim(partner, SENTENCE, level=5.0)
    assert run(scenario()) == ACT


def test_a_committed_winner_keeps_the_answer_after_its_session_closes():
    async def scenario():
        arbiter = Arbiter(grace=1.0)
        winner, partner = arbiter.open(), arbiter.open()
        assert await answer(arbiter, winner, SENTENCE, level=60.0) == ACT
        await arbiter.close(winner)
        return await arbiter.claim(partner, SENTENCE, level=5.0)
    assert run(scenario()) == DUPLICATE


def test_a_winner_that_never_reports_is_not_waited_for_beyond_twice_the_grace():
    async def scenario():
        arbiter = Arbiter(grace=0.15)
        winner, partner = arbiter.open(), arbiter.open()
        assert await arbiter.claim(winner, SENTENCE, level=60.0) == ACT
        started = time.monotonic()
        verdict = await arbiter.claim(partner, SENTENCE, level=5.0)
        return verdict, time.monotonic() - started
    verdict, waited = run(scenario())
    assert verdict == ACT                                # acting twice beats acting never
    assert 0.25 <= waited < 0.6


# --- a rejected cut makes the session abstain; the next recognition makes it pending again ---------------------------------------------

def test_a_session_recognizing_again_after_a_rejected_cut_is_pending_again():
    async def scenario():
        arbiter = Arbiter(grace=5.0)
        speaker, noisy = arbiter.open(), arbiter.open()
        await arbiter.abstain(noisy)                     # its first cut was noise
        assert not noisy.pending
        arbiter.listen(noisy)                            # the real request is being recognized now
        assert noisy.pending
        claim = asyncio.ensure_future(arbiter.claim(speaker, SENTENCE, level=20.0))
        await asyncio.sleep(0.05)
        assert not claim.done()                          # waits for the transcript of the session that listens again
        assert await answer(arbiter, noisy, SENTENCE, level=60.0) == ACT
        return await claim
    assert run(scenario()) == DUPLICATE


def test_listen_never_takes_back_a_decided_verdict():
    async def scenario():
        arbiter = Arbiter(grace=1.0)
        only = arbiter.open()
        assert await arbiter.claim(only, SENTENCE, level=20.0) == ACT
        arbiter.listen(only)
        return only.verdict, only.text
    assert run(scenario()) == (ACT, SENTENCE)
