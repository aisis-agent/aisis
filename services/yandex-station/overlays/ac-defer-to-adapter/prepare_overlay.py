#!/usr/bin/env python3
"""Build the quasar overlay that hands every air-conditioner command to the adapter instead of the container's own AC handlers.

The quasar fast-intent layer answers AC phrases itself, before the adapter, and does it wrongly (incident 2026-11-20 11:18):
every «включи кондиционер» starts the unit in COOL whatever was asked (`callService`: `hvac_mode: turnOn ? 'cool' : 'off'`),
«на обогрев» is not understood at all, a set-point on an off unit starts it in cool, a bare «кондиционер на втором этаже» is
answered with the fixed question «Включить или выключить кондиционер наверху?», and a call that outlives the 2 s timeout was
reported as «умный дом перезагружается». The adapter already has the grammar and the executor for all of it (`ha.climate`,
`ha.climate_delta`: floor from the phrase, mode by the phrase, verification, one log record per call).

The one change: `decideFastIntent` of `backend/ha-intents.ts` returns the `llm` tier for a single-sentence turn that would turn ON
or set a climate entity when the adapter's `climate.set` rule parses the WHOLE phrase (кондиционер or кондей, the words the adapter
grammar knows and `music-parse.ts` keeps out of music searches, with the verb, room, mode and temperature words of that rule). The
turn then continues to the brain tier, where the adapter's grammar route runs it. A phrase that names an air conditioner by its
NUMBER («включи кондиционер два», «выключи второй кондиционер», «включи кондиционер два сейчас») is handed over whatever the verb
and the rest of the phrase say (incident 2026-11-30 01:40: the container ignores the number, takes the first unit and starts it in
COOL): the adapter's `climate.unit` / `climate.unit_off` rules act on that unit, and a number-phrase they do not parse whole ends in
«Такого устройства я не знаю» with no call. Not handed over (they keep their quasar behaviour): turning the AC OFF without a number
(the adapter has no AC-off rule for a room), the cut-off reprompt («включи кондиционер на»), state answers, the bare «кондиционер на
втором этаже» question (the adapter has no two-turn clarification), phrases with extra words or a second clause and no number
(«… сейчас», «… в режиме обогрева», «… потом включи свет»), multi-sentence turns that name no unit (one that names a unit by its
number anywhere is handed over whole; the adapter matches whole utterances), and every phrase without those words («сплит»,
«кондер» or a misheard «кондицинер» would be taken for a music title once handed over).

    prepare_overlay.py --baseline ha-intents.ts --output-dir NEW_DIRECTORY

`--baseline` is the file taken from the ACTIVE image (`docker cp aisis-quasar-prod-<color>:/src/backend/ha-intents.ts`); its
SHA-256 must be the known one, the patch is an exact single-block replacement (no fuzz), and the result is checked against its
own SHA-256. The output directory is a deploy.sh `--overlay SRC_DIR` (it maps to /src): `NEW_DIRECTORY/backend/ha-intents.ts`.
Nothing is deployed or restarted here.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

BASELINE_SHA256 = "95956ee643e222f4afa9925be39ec67112341e710730c6662d1bdd0a6fc408d8"
PATCHED_SHA256 = "1bd1032411dcd7dc902b6d3da6c2b31eab4ea8f0e3bb10193b57dd594385477b"

BEFORE = """\
export function decideFastIntent (rawText: string, reg: HaRegistry, defaultArea: string = DEFAULT_AREA): FastDecision {
  const sentences = splitSentences(rawText)
"""

AFTER = """\
// The adapter's climate rules (intent_grammar/grammar/ru.yaml: climate.set, climate.unit, climate.unit_off) match a WHOLE utterance of
// these shapes. Anything else holding an AC word («включи кондиционер сейчас», «… в режиме обогрева») ends in «Такого устройства я не
// знаю» with no call to the unit, so only phrases made of exactly these words are handed over; the rest keeps the quasar path.
const AC_WORD = '(?:кондиционер|кондей)[а-я]*'
const AC_ON_VERB = '(?:включи|включай|включить|зажги|засвети|вруби|запусти|запускай)'
const AC_SET_VERB = '(?:сделай|поставь|установи|выставь|поменяй|переключи|настрой|наставь|настроить)'
const AC_ROOM = '(?:гостин[а-я]*|кухн[а-я]*|спальн[а-я]*|студи[а-я]*|прихож[а-я]*|втор[а-я]* этаж[а-я]*|наверху|наверх)'
const AC_MODE = '(?:(?:обогрев|нагрев|отоплени|тепл|охлажд|холод|прохлад|осушени|сушк|вентиляц|автоматическ)[а-я]*|осуши|вентилятор|авто)'
const AC_TEMP = '(?:(?:1[6-9]|2[0-9]|30|двадцать(?: (?:один|одну|два|две|три|четыре|пять|шесть|семь|восемь|девять))?|тридцать|шестнадцать|семнадцать|восемнадцать|девятнадцать)(?: градус[а-я]*)?)'
// A unit named by its number (the adapter's ac_units and ac_nth): after the noun a digit, a number word or an ordinal, before it an ordinal.
const AC_ORD = '(?:перв|втор|трет|четверт|пят|шест|седьм|восьм|девят|десят)'
// «пять», «шестнадцать», «пятьдесят» are cardinals, not ordinals: the stems stop before «ь» and «надцат».
const AC_ORDINAL = AC_ORD + '(?!надцат|ь)[а-я]*'
const AC_UNIT = '(?:номер )?(?:[1-9]|один|одна|одну|два|две|три|четыре|пять|шесть|семь|восемь|девять|' + AC_ORDINAL + ')'
const AC_ON_PHRASE = new RegExp(`^${AC_ON_VERB} ${AC_WORD}(?: (?:в|на))?(?: ${AC_ROOM})?(?: (?:на|в))?(?: ${AC_MODE})?(?: ${AC_TEMP})?$`)
const AC_SET_PHRASE = new RegExp(`^(?:${AC_SET_VERB} )?${AC_WORD}(?: (?:в|на))?(?: ${AC_ROOM})?(?: (?:на|в))?(?: ${AC_MODE}(?: ${AC_TEMP})?| ${AC_TEMP})$`)
const AC_UNIT_ON_PHRASE = new RegExp(`^${AC_ON_VERB} (?:${AC_WORD} ${AC_UNIT}|${AC_ORDINAL} ${AC_WORD})(?: (?:на|в))?(?: ${AC_MODE})?(?: ${AC_TEMP})?$`)
const AC_UNIT_SET_PHRASE = new RegExp(`^(?:${AC_SET_VERB} )?(?:${AC_WORD} ${AC_UNIT}|${AC_ORDINAL} ${AC_WORD})(?: (?:на|в))?(?: ${AC_MODE}(?: ${AC_TEMP})?| ${AC_TEMP})$`)
// Whatever else a phrase says, an AC word followed by a digit 1-9, a number word or an ordinal word, or preceded by one, names a unit by
// its number: the container resolves an AC by room words only, ignores the number and would run it on the first unit. A number followed
// by «этаж» is the floor the room names («кондиционер второго этажа»), not a unit number.
const AC_NUMBERED = new RegExp(`(?:^| )(?:${AC_WORD} ${AC_UNIT}(?! ?этаж)|${AC_ORDINAL} ${AC_WORD})(?: |$)`)
// The adapter drops its lexicon's fillers anywhere and its lead-in and wake words at the edges before matching (normalize.py), so
// «включи, пожалуйста, кондиционер на втором этаже на обогрев» is the same phrase for it. The same words are dropped here.
const AC_FILLERS = new Set(['пожалуйста', 'плиз', 'вот', 'же', 'значит', 'короче', 'типа'])
const AC_EDGE_WORDS = new Set(['а', 'ну', 'слушай', 'эй', 'слышь', 'так', 'алиса', 'алис', 'алисы', 'алиску', 'алиска', 'тариса',
  'малис', 'лисы', 'элиса', 'илиса', 'олиса', 'толиса', 'яндекс', 'брачо'])

function adapterOwnsAcPhrase (words: string[]): boolean {
  const spoken = words.filter(word => !AC_FILLERS.has(word))
  let first = 0
  let last = spoken.length
  while (first < last && AC_EDGE_WORDS.has(spoken[first])) first++
  while (last > first && AC_EDGE_WORDS.has(spoken[last - 1])) last--
  const phrase = spoken.slice(first, last).join(' ')
  return AC_ON_PHRASE.test(phrase) || AC_SET_PHRASE.test(phrase) || AC_UNIT_ON_PHRASE.test(phrase) || AC_UNIT_SET_PHRASE.test(phrase)
}

function namesAcUnit (words: string[]): boolean {
  return AC_NUMBERED.test(words.filter(word => !AC_FILLERS.has(word)).join(' '))
}

export function decideFastIntent (rawText: string, reg: HaRegistry, defaultArea: string = DEFAULT_AREA): FastDecision {
  const sentences = splitSentences(rawText)
  // A turn of several sentences that names a unit by its number (also when the number is its own sentence: «включи кондиционер. два.») goes to the adapter as a whole: the sentence loop
  // below would run the container's own handler on that sentence (the first unit, started in cool).
  if (sentences.length > 1 && namesAcUnit(tokenize(normalize(rawText)))) return { tier: 'llm' }
  // Air conditioning is switched on, off or set by the adapter (ac-defer-to-adapter overlay): its grammar reads the unit (the floor or
  // the number) and the mode from the phrase, its executor verifies the unit. The container's own handlers started every unit in COOL,
  // did not know «на обогрев» and ignored a unit number («включи кондиционер два» ran on unit 1). A single-sentence turn that would
  // turn on or set a climate entity goes on to the brain tier when the adapter grammar parses the whole phrase (adapterOwnsAcPhrase);
  // one that names a unit by its number goes on whatever the verb and the rest say (namesAcUnit): the adapter acts on that unit or
  // refuses. Not handed over: turning the AC OFF without a number (no such rule in the adapter), the cut-off reprompt, state answers,
  // a bare «кондиционер на втором этаже» question (no two-turn clarification in the adapter), «включи наверху кондиционер» (room before
  // the AC word), extra words or a second clause without a number («… сейчас», «… в режиме обогрева», «… потом включи свет»), and
  // multi-sentence turns (the adapter matches whole utterances); they keep the quasar path.
  if (sentences.length <= 1) {
    const local = decideSentence(rawText, reg, defaultArea)
    if ((local.tier === 'execute' || local.tier === 'confirm') && local.resolved.type === 'device' &&
      local.resolved.device.targets.some(entityId => entityId.startsWith('climate.'))) {
      const words = tokenize(normalize(rawText))
      if (namesAcUnit(words) || (local.resolved.device.kind !== 'off' && adapterOwnsAcPhrase(words))) return { tier: 'llm' }
    }
    return local
  }
"""


class OverlayError(Exception):
    """The baseline is not the file this patch was made for, or the patch no longer applies exactly."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def apply_patch(baseline: str) -> str:
    """Replace BEFORE by AFTER; the anchor must occur exactly once."""
    if baseline.count(BEFORE) != 1:
        raise OverlayError("decideSentence of ha-intents.ts was not found exactly once")
    return baseline.replace(BEFORE, AFTER)


def prepare(baseline_path: Path, output_dir: Path, *, check_hashes: bool = True) -> Path:
    data = baseline_path.read_bytes()
    if check_hashes and sha256(data) != BASELINE_SHA256:
        raise OverlayError(f"baseline sha256 {sha256(data)} is not the expected {BASELINE_SHA256}")
    patched = apply_patch(data.decode("utf-8")).encode("utf-8")
    if check_hashes and sha256(patched) != PATCHED_SHA256:
        raise OverlayError(f"patched sha256 {sha256(patched)} is not the expected {PATCHED_SHA256}")
    target = output_dir / "backend" / "ha-intents.ts"
    target.parent.mkdir(parents=True, exist_ok=False)
    target.write_bytes(patched)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True, help="directory to write into; its backend/ subdirectory must not exist yet")
    args = parser.parse_args(argv)
    try:
        target = prepare(args.baseline, args.output_dir)
    except (OverlayError, OSError) as err:
        print(f"prepare_overlay: {err}", file=sys.stderr)
        return 1
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
