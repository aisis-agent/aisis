# Air conditioner phrases go to the adapter, not to the container's own handlers

Incident 2026-11-20 11:18 (owner clips «Кондиционер на втором этаже» → «Включить.» and «Включи кондиционер на втором этаже на
обогрев»): the unit upstairs was started in **cool**, the speaker said «Умный дом перезагружается», the owner finished it by hand.

Incident 2026-11-30 01:40 (owner clip `20261130T014003-4a5483`, «Включи кондиционер два.»): the container started the **first** unit
(`climate.kondei_1`) in **cool**. It resolves an AC only by room words, ignores a number, falls back to the first unit when the
speaker's room (the Studio) has none, and `callService` sends `set_hvac_mode cool` for every turn-on. The same container file ran
since 2026-11-20; the 2026-11-29 merges did not touch it.

## Why this overlay exists

The quasar fast-intent layer (`backend/ha-intents.ts`, `decideSentence`) answers AC phrases before the adapter ever sees them, and
gets them wrong:

- every «включи кондиционер» starts the unit with `set_hvac_mode cool` (`callService`: `turnOn ? 'cool' : 'off'`), a set-point on
  an off unit starts it in cool (`callSetService`); «на обогрев» is not understood at all (no `heat` anywhere in the layer);
- a bare «кондиционер на втором этаже» is answered with the fixed question «Включить или выключить кондиционер наверху?», and the
  bare «Включить.» that follows executes it;
- a phrase without a floor acts on the AC of the speaker's room, else on `kondei_1` (floor 1): the Studio speaker has no AC, so
  «включи кондиционер» reaches the first-floor unit (reproduced by `check_ac_defer.mts` on the unpatched image);
- (historical) a call that outlived the 2 s timeout of the old ha-cli proxy was queued by it and reported as «перезагружается»; the
  proxy is gone: the layer talks to Home Assistant itself and says what it observed.
- a unit named by its number («включи кондиционер два», «включи второй кондиционер», «выключи кондиционер два») is never read: the
  number is dropped, the phrase runs on the first unit (reproduced by `check_ac_defer.mts` on the unpatched file: «Включи кондиционер
  два.» → `set_hvac_mode cool` on `climate.kondei_1`).

The adapter has the right behaviour already: `ha.climate` / `ha.climate_delta` (`intent_grammar/grammar/ru.yaml` `climate.*`,
`ha_actions.py`): the floor from the phrase, the mode from the phrase («обогрев» = heat), a warm-up mode for a set-point on an
off unit chosen by the setpoint, never another floor, one verified call. `python3 -m intent_grammar match "Включи кондиционер на
втором этаже на обогрев."` gives `ha.climate {room: upstairs, mode: heat}`.

## The change

One block of `backend/ha-intents.ts` (`decideFastIntent`): a single-sentence turn that would turn **on** or **set** a climate
entity becomes the `llm` tier, so the turn continues to the brain tier, where the adapter's grammar route runs it, only when the
adapter grammar parses the WHOLE phrase. The adapter's `climate.set` rule matches whole utterances, and anything else holding an AC
word ends in «Такого устройства я не знаю» with no call to the unit, so the patched layer hands over exactly the shapes of that
rule: `[verb] кондиционер|кондей [в|на] [room] [на|в] [mode] [temperature [градусов]] [пожалуйста]` (a turn-on verb with any of
the optional parts; a set verb or none with a mode or a temperature), with the room, mode and number words the grammar knows and
a temperature of 16 to 30 (the grammar's range: «на 31» is answered «Такого устройства я не знаю» there, so it stays with the
container) (`adapterOwnsAcPhrase`). Everything else keeps the quasar path (known remainders): extra words («включи кондиционер сейчас»,
«… в режиме обогрева»), a second clause without a number («… и включи свет», «… потом включи свет»: the adapter declines a compound
holding a clause it does not own), a room before the AC word («включи наверху кондиционер»), and multi-sentence turns that name no
unit (a turn of several sentences that names a unit by its number anywhere is handed over whole). The adapter drops its lexicon's
fillers anywhere («пожалуйста», «плиз», «вот», «же», …) and its lead-in and wake words at the edges before matching, so the patched
layer drops the same words before it compares («включи, пожалуйста, кондиционер на втором этаже на обогрев» is handed over);
a unit test pins both word lists and the verb lists to the compiled grammar's lexicon.

A phrase that names a unit by its number (an AC word followed by a digit 1-9, a number word or an ordinal, or an ordinal before it:
`namesAcUnit`) is handed over whatever the verb and the rest of the phrase say, also for turning the AC **off**: the adapter's
`climate.unit` / `climate.unit_off` rules act on exactly that unit (or ask one short question when no unit carries the number),
and a number-phrase they do not parse whole («включи кондиционер два сейчас», «включи пятый кондиционер») ends in «Такого устройства я
не знаю» with no call: the container never guesses a unit for a number.

`phrases.json` lists the handed-over and the kept phrases; `check_ac_defer.mts` runs them through the real layer in the image, and
`test_prepare_overlay.py` proves in CI that every handed-over phrase matches the patched shape **and** is executed by the adapter's
compiled grammar (`climate.set`, `climate.unit` or `climate.unit_off`, execute tier), that no kept phrase matches a shape or names a
unit by number, and that every number-phrase the adapter does not parse is still handed over (`named_unit_not_run_by_the_container`).

Only the words `кондиционер` and `кондей`: they are the ones the adapter grammar knows **and** the ones `music-parse.ts` keeps out
of music searches (`DEVICE_STEMS`). «сплит», «кондер», «климат» or a misheard «кондицинер» handed over would be taken for a music
title, so they keep the old quasar behaviour.

Deliberately **not** handed over (kept, with their known remainders):

- turning the AC **off** without a number («выключи кондиционер наверху»): the adapter grammar has no AC-off rule for a room
  (`intent_grammar match` gives `refuse.unknown_device`), so quasar keeps executing it (`set_hvac_mode off`, correct);
- the cut-off reprompt («включи кондиционер на»): quasar's own guard still asks again;
- the bare «кондиционер на втором этаже» question and its «Включить.» answer: the adapter has no two-turn clarification for it, so
  quasar keeps the question; its answer still starts the unit in cool. With the first-word loss fixed (wake-window trim) the
  owner's phrase arrives whole and is handed over;
- a middle-band ASR correction (`correctionFor`, mode `confirm`) that turns a garbled phrase into one of the handed-over AC commands:
  that path accepts only an `execute` decision, so the corrected phrase is no longer offered back for confirmation; the original
  decision stands and the owner repeats the command, which is then handed over whole (a high-confidence correction re-runs the
  corrected phrase; when the garbled phrase itself was a brain-tier turn, the corrected text is handed on);
- state answers, lights, volume, music, and any phrase without those two words.

Follow-ups on the adapter side that would let the overlay widen: an AC-off rule for a room or a bare «выключи кондиционер» (only the
numbered off, `climate.unit_off`, exists) and a bare-AC question with a remembered floor.

HARD PREREQUISITES on the adapter side (deploy and restart the adapter first; this overlay must NOT go live before them): the
adapter's verified calls through the shared Home Assistant client (`ha_client.py`; no proxy, no false «перезагружается») and the AC
turn-on rule (#195): «включи кондиционер [на втором этаже]» without a mode must turn the unit on. The committed grammar alone answers
«Не понял, что сделать» to that phrase without any HA call.

## Build, check, deploy

```
docker cp aisis-quasar-prod-<active color>:/src/backend/ha-intents.ts /tmp/ha-intents.baseline.ts
python3 prepare_overlay.py --baseline /tmp/ha-intents.baseline.ts --output-dir "$(mktemp -d)/overlay"   # SHA-256 checked, no fuzz
./run_check.sh [CONTAINER]                  # patched file in a scratch container of the active image, mocked HA: ИТОГ 120/120
./run_check.sh [CONTAINER] --baseline-only  # the same check on the UNPATCHED file: ИТОГ 47/120 (that is the incident)
python3 -m unittest discover -s . -p "test_*.py"
```

Deploy like the other overlays: prebuild one immutable image with `--overlay $OVERLAY`, collect its corpus receipt, then
`../../bluegreen/deploy.sh deploy --image "$VERIFIED_IMAGE_ID" --corpus-receipt "$CORPUS_RECEIPT"`. Corpus caveat: the maintained
intent corpus expects a quasar `execute` for AC phrases; the deferred ones become `llm` turns. The corpus contract
(`corpus-runner/README.md`, «Reminder and AC layer contract») proves those 11 original rows against the adapter grammar and then
requires the strict `llm/llm` from the fast layer, so this image can get an accepted receipt.
Stacks with `uniproxy-close-log` and the correction hook: they touch other files; this one only `backend/ha-intents.ts` (rebase
`BEFORE` if another overlay edits the same lines; the baseline SHA-256 refuses a stale base).

## Provenance

Baseline: `src/backend/ha-intents.ts` of aisis-quasar commit `403a97d` (the direct Home Assistant connection, PR #8; the file of
the image deployed from it), SHA-256 `95956ee643e222f4afa9925be39ec67112341e710730c6662d1bdd0a6fc408d8`; patched file
`1bd1032411dcd7dc902b6d3da6c2b31eab4ea8f0e3bb10193b57dd594385477b`. The previous baseline (image
`sha256:de048061…`, `f4ab25c3…`) is no longer accepted.
