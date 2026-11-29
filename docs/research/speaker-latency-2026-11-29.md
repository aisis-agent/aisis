# Where the speaker's time goes, and the fast tier that was never switched on (2026-11-29)

Owner complaint: the speaker is very slow and very dumb although a super-fast provider token was supplied. This document is the measurement
behind the fix in `code/fast_tier.py` (README «Fast tier»). Related tickets: #106 (fast-model bench), #125 (Jev route classifier), #250 and #302
(/laya envelope, which share the cloud-tier switches); the findings and the new tickets are linked at the end.

Labels: **[trace]** the adapter's own per-utterance records (`utterance_traces` in `dialogs.sqlite3`: 58 adapter turns and 114 quasar hook calls,
2026-11-17 to 2026-11-29); **[quasar log]** the quasar container's lines kept in `raw_log` (2026-11-06 to 2026-11-28); **[stt journal]** the STT
gateway's journal (2026-11-10 to 2026-11-28); **[replay]** real brain-bound phrases of the trace run offline through the new code (no speaker
involved); **[live]** a call made while writing this document. Utterance text never appears here, only classes. **Caveat: the history is the
real load of those days; every [live] and [replay] number was taken while the host had load average ~18 on 16 CPUs (swap nearly full), so the
Cerebras latencies are, if anything, pessimistic and carry that uncertainty. The corpus is small (58 turns): read p95 as "the worst few".**

## 1. Where the time goes (per utterance, historical)

All times in ms. p50 / p95 over the n shown.

| Stage | n | p50 | p95 | Source / note |
|---|---|---|---|---|
| Speech + VAD hangover (`AISIS_STT_SILENCE_MS=800`) until the voice stream ends | 158 | 2755 | 5466 | [quasar log] includes how long the owner talks |
| ASR itself (Wyoming whisper / GigaAM) | 128 | 350 | 905 | [stt journal] `asr_ms` |
| Speech end to final text (ASR + hangover) | 128 | 1134 | 1688 | [stt journal] `end_to_final_ms`: ~800 of it is the fixed hangover |
| Speaker verification (shadow, off the hot path) | 242 | 0 | 87 | [stt journal] |
| Quasar hook `/intent/decide` (adapter side) | 114 | 1 | 16 | [trace] |
| Post-ASR corrector (Claude Haiku), when asked | 55 answered | 992 | 4871 | `asr_corrections`; plus 12 timeouts at the 1.2 s budget (18% of 67 calls) |
| Grammar route | 37 | 0 | 1 | [trace] |
| Memory + dialog context for the brain | 26 | 28 | 389 | [trace] stage `context` |
| Strong brain: the Claude call itself | 26 | 1582 | 2135 | [trace] sum of the router's attempts (Sonnet 5.5, whole reply at once) |
| Strong brain: router process start and overhead | 26 | 88 | 128 | [trace] |
| **Strong brain stage in total** | 26 | **1682** | **2227** | [trace] |
| Tool call: weather-cli | 4 | 322 | 360 | [trace] |
| Tool call: music | 4 | 465 | 559 | [trace] |
| Tool call: Home Assistant action (2 traced) | 2 | 1 | 1 | [trace] |
| Adapter reply sent, to the first audio sentence synthesised (non-streamed whole clip) | 88 | 1561 | 2830 | [quasar log] `Synthesizing` to `Synthesized` |
| Same, first sentence of a streamed clip | 72 | 1789 | 3282 | [quasar log] `Synthesized first sentence ... sent after` |

Joined per utterance (speech end to first TTS audio, [quasar log] + [trace], n shown; the speech end is the log's «Voice stream finished»):

| Route class (what answered) | n | adapter time p50 / p95 | speech end to first audio p50 / p95 |
|---|---|---|---|
| Grammar (canned line, clarifier, clock, climate) | 15 (24 traces) | 4 / 472 | **2909 / 5798** |
| Built-in skill (weather, music) | 3 (4 traces) | 324 / 379 | 3078 / 3615 |
| Strong brain, answered | 12 | 1721 / 2453 | 3743 / 5478 |
| Strong brain, **gave up** («Повтори?» then the clarifier) | 11 (14 traces) | 1822 / 2556 | **4085 / 6035** |

What this says:

1. **The floor is not the brain.** A phrase the grammar answers in 4 ms still takes ~2.9 s from the end of speech to the first audio: ~1.1 s
   to the final text (800 ms of it the fixed VAD hangover) and ~1.6-1.8 s of speech synthesis (Fish, `latency: balanced` already, one HTTP call
   per sentence, whole clip downloaded and re-encoded with ffmpeg before it is returned). The synthesis is as slow as the brain. Streaming the
   synthesis into the encoder would cut it but changes what the quasar receives; not done here (new ticket below).
2. **The brain is the second biggest block and half of it is wasted.** 14 of the 26 brain-bound turns (54%) end with the brain saying
   «Повтори?» / «не расслышал»: recognition noise or a command nobody implements, which the brain cannot act on (it has no tools; only the
   deterministic layer acts). Those cost 1.8 s p50 for nothing, and are the slowest class of all (4.1 s p50 to first audio, 6.0 s p95).
3. **The brain's own call is ~1.6 s** (Sonnet 5.5, non-streaming): 88 ms of router start, the rest the API. Key failover adds a ~0.3-0.4 s probe of
   the dead key once per cooldown (`finance` key: `billing_unavailable`, cooldown 3600 s, 11 probes over 12 days): not a latency cause, an
   owner action (credit) that is recorded in the issue.
4. **The corrector is nearly dead weight**: 55 usable answers in 20 days, 18% timeouts, p50 ~1 s on a path that waits for it, p95 4.9 s.

## 2. The fast-provider token: where it is and why it never ran

| Question | Finding |
|---|---|
| Which key was supplied | `CEREBRAS_KEY` (and `VERCEL_JEV_KEY`) in the owner's untracked repository `.env`. Names only; nothing printed. |
| Where the services read keys | The adapter unit reads `~/.config/aisis/runtime.env` and `claude-primary.env`. `runtime.env` has `VERCEL_JEV_KEY` but **no `CEREBRAS_KEY`**; the Claude keys come from `claude-sources.json`. |
| Does the key work | Yes: one read-only `GET /v1/models` returned 200 with `gpt-oss-120b` and `qwen-3.8-27b` (the key is valid and has both models). [live] |
| Is there a fast tier in code | **No.** `fast_tier.py` and `AISIS_FAST_TIER` existed only in the design (`fast-llm-routing.md` §6: «proposal, not in code»); the #106 bench called Cerebras from a script. `main` had no Cerebras client at all. |
| Is Jev (the other fast classifier) used | The code exists (`jev.py`), `VERCEL_JEV_KEY` is in `runtime.env`, but `AISIS_JEV` is not set, so it is off (`/healthz` `jev.mode: off`). Its own document measures a 0.25 s classifier whose `garbled` is «rarely confident». |
| Wrong model / endpoint / timeout / circuit | None of them: there was no call to be wrong. Provider choice, timeouts (0.8 s) and the 60 s breaker are now in the code. |

So the speaker was slow because (a) no component could use the fast provider, (b) the key was not even in the adapter's environment, and (c)
the strong brain was spent on turns it cannot serve.

## 3. What the fast provider does for this speaker (measured)

[live] Cerebras from the host, warm connection, short Russian banter, 8 calls: `qwen-3.8-27b` 219-319 ms, `gpt-oss-120b` 317-355 ms, with the host
under load. The #106 bench measured p50 238 / p95 607 ms for Qwen on a quiet machine; the two agree.

**Banter safety, on the synthetic 149-row corpus of #106 (`fast-llm-eval.jsonl`), through the new `FastTier.decide` (model call plus code gates):**

| Label | n | decision |
|---|---|---|
| escalate (32 facts, 30 advice/complex, 8 traps, 1 follow-up) | 71 | 71 escalate, **0 banter**, 0 command, 0 garbled |
| deterministic (conversion, weather, time) | 10 | 10 escalate (the skills answer them before this tier is reached) |
| fast (greeting, thanks, praise, mood, persona, acks) | 38 | 29 banter (76%), 9 escalate; none spoken wrongly |
| reprompt (noise, incomplete, wake-only) | 30 | 18 garbled, 6 command, 4 escalate, 2 banter (wake-only) |

Wrong fast answers: **0 of 81** (escalate + deterministic). Model call latency over the 146 calls: p50 245 ms, p95 362 ms. One call timed out (0.8 s
budget): the tier escalated, as designed. (Two earlier prompt versions made «Расскажи шутку» a `command` and `да`/`нет` `garbled`; the code gates
`commandlike` and the answer-word list now catch both, and are tested.)

**[replay] The 26 brain-bound phrases of the trace, through the same code:**

| What the brain did | n | fast tier decision |
|---|---|---|
| Gave up («Повтори?» / clarifier) | 14 | 8 command + 3 garbled = **11 caught** (79%); 3 left to the brain |
| Answered | 12 | 1 banter, 10 escalate, **1 garbled by mistake** (a one-word exclamation) |

Model latency in the replay: p50 238 ms, p95 323 ms. If the 11 caught turns are served by the clarifier instead of waiting for the brain, those turns
drop from 1822 ms p50 (adapter time) to ~245 ms (decision) + ~5 ms (clarifier): **about 1.55 s sooner, on 42% of all brain-bound turns**
(11 of 26). The one false positive shows why `on` is not switched on from this sample: it gives a clarifier line instead of a reply. The
decision is therefore logged for every real turn (below) and each class is a separate switch.

**Post-ASR corrector back-test (Qwen vs the logged Haiku decisions on the 55 logged phrases, same prompt and guards, 2 runs):** Qwen reproduces
Haiku's decision (act / confirm / ignore and the corrected words) on 48 of 55 (87%); on the 15 labelled examples inside the prompt, 14 of 15
(gpt-oss-120b: 11 of 15 and 46 of 55). The 7 differences are 4 phrases Qwen repairs and Haiku ignored (the repairs read right: a dropped device
word restored from the room catalog, as in the synthetic «поставь на паузу» becoming «поставь гирлянду на паузу»; no logged text is quoted here),
2 confirm-band phrases Qwen ignores, and 1 where Haiku acted and Qwen did not. Latency: p50 257 / p95 305 ms
against 992 / 4871 ms for Haiku. Not switched on live (it would act on a changed set of phrases and has no shadow mode); `AISIS_ASR_CORRECT_PROVIDER=cerebras`
is a one-line switch, with one side effect: the corrector's connection then serves the fast model, so the /laya Haiku tier is off (README, settings table).

## 4. What changed

- `code/fast_tier.py` (new): Cerebras client on one keep-alive connection, hard 0.8 s budget, 60 s breaker after 3 failures, never raises; one call
  reads the phrase as banter / garbled / command / escalate. Code gates fail closed: emergency stems never reach the model, a fact/advice/action word
  never gets a fast reply, a `command` needs a command word and no fact word, a `garbled` is never an answer word, the banter reply must be short with
  no digit, Latin script or claim of an action.
- Adapter wiring (`adapter.py`): `AISIS_FAST_TIER=off|shadow|on`, per-class `AISIS_FAST_ACT`. **Shadow runs concurrently with the brain call: it adds no
  latency** (and writes the candidate and the brain's reply to a private `fast-shadow.sqlite3`, never to the dialog store). `on` waits for the
  decision (<= 0.8 s, p50 ~0.25 s) and acts for the named classes only; a follow-up within 2 minutes of a strong-brain answer and a short answer
  to a brain question stay with the brain.
- The corrector can use the same provider (`AISIS_ASR_CORRECT_PROVIDER=cerebras`).
- `/v1/audio/speech` keeps the last 64 encoded short lines in memory: a repeated fixed reply («Не расслышал. Повтори, пожалуйста.» was 14% of the
  adapter turns) skips the ~1.6 s synthesis. The first synthesis of a line is unchanged.
- Trace, `/healthz`, session page: the decision (`fast {mode, kind, reason, ms, acted}`) and a `fast` stage; the log line carries a hash of the turn,
  never the text.

## 5. Not done, and why

- Switching `on` for any class: needs shadow evidence over real traffic (README rollout). The shadow file is the evidence.
- Speech synthesis streaming (the biggest remaining block, ~1.6 s): changes the contract with the quasar's decoder; it needs an audible test, which
  is outside what may run at night. Ticketed with the numbers above.
- Streaming the brain's reply to the first sentence: the adapter sends one `partialResponse`; same limit.
- Replacing the strong brain's model: the bench shows the fast models equal on banter and slot filling but weaker on multi-step reasoning, and the
  safety rule (no fast answer to a fact) stands. The strong brain stays Sonnet 5.5.
