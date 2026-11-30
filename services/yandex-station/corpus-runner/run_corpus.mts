// Pure fast-layer corpus plus exact adapter reminder and AC contracts; no HA calls or device actions.
// The maintained offloaded_corpus.py entrypoint runs this source-equivalent suite in an admitted RunPod job,
// with the bound Node/tsx runtime and unchanged private data beside the exported ha-intents.ts.
// It supplies absolute AISIS_CORPUS_PYTHON and AISIS_CORPUS_ADAPTER_DIR paths. The adjacent
// check_reminder_layers.py loads the bound, stdlib-only adapter grammar; missing inputs fail closed.
import { appendFileSync, chmodSync, mkdtempSync, readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { isAbsolute, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import ha from '../ha-intents.ts'
import { cannedRuleLine, expectedKind } from './expected_kind.mjs'

const corpusPath = process.argv[2] ?? new URL('./intents-ru.jsonl', import.meta.url).pathname
const logDirectory = mkdtempSync('/tmp/aisis-corpus-layers-')
chmodSync(logDirectory, 0o700)
const logPath = join(logDirectory, 'execution.log')
appendFileSync(logPath, `${new Date().toISOString()} start\n`, { mode: 0o600 })
console.error(`private_log=${logPath}`)
process.once('exit', (code) => {
  appendFileSync(logPath, `${new Date().toISOString()} exit=${code}\n`)
  console.error(`private_log=${logPath}`)
})

function report (line) {
  console.log(line)
  appendFileSync(logPath, `${new Date().toISOString()} ${line}\n`)
}

function sha256 (data) { return createHash('sha256').update(data).digest('hex') }

// 1-based rows of the original private corpus proved by the adapter: reminders, and AC turn-on/set handed off by the
// ac-defer-to-adapter overlay. They are pinned again in check_reminder_layers.py with row and phrase hashes.
const REMINDER_ROWS = [467, 468, 469]
const AC_ROWS = [3, 20, 98, 117, 166, 168, 293, 341, 422, 427, 459]

function validCaseIdentity (proof, row, lines) {
  return proof.row === row && proof.row_sha256 === sha256(lines[row - 1]) &&
    proof.text_sha256 === sha256(JSON.parse(lines[row - 1]).text) &&
    JSON.stringify(proof.original_expectation) === JSON.stringify(JSON.parse(lines[row - 1]).expect)
}

function validFastExpectation (proof) {
  return proof.fast_expectation?.kind === 'llm' && proof.fast_expectation?.tier === 'llm' &&
    Object.keys(proof.fast_expectation).length === 2 && proof.fuzzy === false && proof.parts === 0
}

function validReminderOutcome (proof) {
  return proof.original_expectation?.kind === 'cmd' && proof.original_expectation?.domain === 'timer' &&
    proof.original_expectation?.tier === 'execute' &&
    proof.adapter_intent === 'reminder.in' && proof.adapter_tier === 'execute' &&
    proof.action_executor === 'timer.start' && JSON.stringify(proof.action_keys) === '["note","seconds"]' &&
    proof.no_immediate_device_action === true && validFastExpectation(proof)
}

function validAcOutcome (proof) {
  const exp = proof.original_expectation
  const turnOn = proof.temperature === null && exp?.kind === 'cmd' && exp?.domain === 'climate' &&
    Object.keys(exp).length === 2
  const set = Number.isInteger(proof.temperature) && exp?.kind === 'cmd' && exp?.domain === 'setpoint' &&
    exp?.tier === 'execute' && exp?.action === `setpoint:${proof.temperature}` && Object.keys(exp).length === 4
  return (turnOn || set) && proof.adapter_intent === 'climate.set' && proof.adapter_tier === 'execute' &&
    proof.action_executor === 'ha.climate' && proof.executor_called === false && validFastExpectation(proof)
}

function validCases (cases, rows, lines, validOutcome) {
  return Array.isArray(cases) && cases.length === rows.length &&
    cases.every((p, i) => validCaseIdentity(p, rows[i], lines) && validOutcome(p))
}

// Returns row -> {fast, layer}: the strict fast-layer expectation of each adapter-proved row.
function adapterLayers (raw, lines) {
  const python = process.env.AISIS_CORPUS_PYTHON
  const adapter = process.env.AISIS_CORPUS_ADAPTER_DIR
  if (!python || !adapter || !isAbsolute(python) || !isAbsolute(adapter)) {
    throw new Error('Explicit isolated Python and maintained adapter paths are required')
  }
  const checker = fileURLToPath(new URL('./check_reminder_layers.py', import.meta.url))
  const run = spawnSync(python, ['-I', '-S', '-B', checker, '--corpus', corpusPath, '--adapter-dir', adapter], {
    encoding: 'utf8', timeout: 10000, maxBuffer: 262144
  })
  if (run.stderr) process.stderr.write(run.stderr)
  if (run.error || run.status !== 0) throw new Error('Actual adapter-layer checker failed')
  const proof = JSON.parse(run.stdout)
  if (proof.schema !== 'aisis-layer-contract/v2' || proof.corpus_sha256 !== sha256(raw) ||
      proof.original_rows !== 469 || proof.adapter_passed !== 3 || proof.ac_passed !== 11 ||
      !validCases(proof.cases, REMINDER_ROWS, lines, validReminderOutcome) ||
      !validCases(proof.ac_cases, AC_ROWS, lines, validAcOutcome)) {
    throw new Error('Adapter-layer result does not cover the original three reminder and eleven AC cases')
  }
  report(`adapter-layer: 3/3 original reminder execute and 11/11 AC adapter assertions passed; ${JSON.stringify(proof)}`)
  return new Map([
    ...proof.cases.map((p) => [p.row, { fast: p.fast_expectation, layer: 'reminder' }]),
    ...proof.ac_cases.map((p) => [p.row, { fast: p.fast_expectation, layer: 'ac' }])
  ])
}

// ── Fixture registry (mirrors /src/backend/ha-intents.ts HaRegistry) ──
const areaBy = [
  ['Гостиная', ['light.gostinaia_potolok', 'light.liustra', 'light.girlianda',
    'light.gostinaia_globus_socket_1', 'media_player.televizor', 'media_player.gostinaia',
    'climate.kondei_1', 'media_player.mini_gostinaia', 'switch.globus3']],
  ['Кухня', ['light.kukhnia_svetilnik', 'switch.kettle_plug_local']],
  ['Спальня', ['light.spalnia_nochnik']],
  ['Студия', ['light.studiia_lampa']],
  ['Прихожая', ['light.prikhozhaia']],
  ['Второй этаж', ['light.vtoroi_etazh', 'climate.kondei_2', 'media_player.projector']]
]
const stateBy = {
  'light.gostinaia_globus_socket_1': 'off',
  'switch.globus3': 'off',
  'switch.kettle_plug_local': 'off',
  'media_player.televizor': 'off',
  'media_player.projector': 'off',
  'climate.kondei_1': 'off',
  'climate.kondei_2': 'off'
}
const areaByEntity = new Map()
const entities = new Map()
for (const [area, ids] of areaBy) {
  for (const id of ids) {
    areaByEntity.set(id, area)
    entities.set(id, { entity_id: id, state: stateBy[id] ?? 'off', attributes: { friendly_name: id } })
  }
}
const reg = { areaByEntity, entities, fetchedAt: Date.now() }

// Runs the real routing (decideFastIntent: exact layer → fuzzy catalog → LLM) and maps its
// tier onto the corpus vocabulary: execute→cmd, confirm/clarify→clarify. A row may pin the
// finer `tier` (execute|confirm|clarify|llm), the resolved `action` and the spoken `question`.
const KIND_BY_TIER = { execute: 'cmd', confirm: 'clarify', clarify: 'clarify', llm: 'llm', math: 'math', query: 'query', answer: 'query', reprompt: 'reprompt' }

function summarize (resolved) {
  if (resolved === undefined) return undefined
  if (resolved.type === 'volume') {
    const v = resolved.volume
    return v.target !== undefined ? `volume:${Math.round(v.target * 10)}` : `volume:${(v.steps ?? 0) > 0 ? '+' : '-'}`
  }
  if (resolved.type === 'brain') return `brain:${resolved.text}`
  const d = resolved.device
  if (d.kind === 'set') return d.brightnessPct !== undefined ? `brightness:${d.brightnessPct}` : `setpoint:${d.temperature}`
  return `${d.kind}:${d.wholeDomain ?? d.targets.join(',')}`
}

function route (text) {
  const d = ha.decideFastIntent(text, reg)
  return { action: summarize(d.resolved), kind: KIND_BY_TIER[d.tier], question: d.question, tier: d.tier }
}

const raw = readFileSync(corpusPath)
const lines = raw.toString('utf8').trim().split('\n')
const layers = adapterLayers(raw, lines) // A real child checks positive adapter assertions before any fallback is accepted.
const rows = lines.map(JSON.parse)
const byCat = new Map() // domain -> {pass, fail, fails: []}
const tierCount = new Map()
let pass = 0
const fastPass = { reminder: 0, ac: 0 }
for (const [index, row] of rows.entries()) {
  const got = route(row.text)
  tierCount.set(got.tier, (tierCount.get(got.tier) ?? 0) + 1)
  const problems = []
  // The reminder and AC expectations were just proved by the real adapter checker; this layer must hand those rows on.
  // The existing emergency canned rule remains unchanged in expected_kind.mjs and pinned by gate.safety.
  const proven = layers.get(index + 1)
  const want = proven?.fast ?? row.expect
  const wantKind = expectedKind(want)
  if (got.kind !== wantKind) problems.push(`${got.kind} (ожидалось ${wantKind})`)
  if (want.tier !== undefined && got.tier !== want.tier) problems.push(`tier ${got.tier} (ожидалось ${want.tier})`)
  // A proven row is a strict llm result and so has no resolved action; every other row keeps its pinned action.
  if (proven !== undefined) {
    if (got.action !== undefined) problems.push(`action ${got.action} (ожидалось нет)`)
  } else if (row.expect.action !== undefined && got.action !== row.expect.action) {
    problems.push(`action ${got.action} (ожидалось ${row.expect.action})`)
  }
  if (row.expect.question !== undefined && got.question !== row.expect.question) problems.push(`вопрос «${got.question}» (ожидалось «${row.expect.question}»)`)
  // Invariant for every row: a question never enumerates more than three options, and an
  // «A или B?» list only names real candidates (the fixed on/off and «Свет или музыку?» pairs aside).
  const options = got.question === undefined || /^Включить или выключить|^Свет или музыку\?$/.test(got.question) ? [] : got.question.replace(/\?$/, '').split(/,| или /)
  if (options.length > 3) problems.push(`перечисляет ${options.length} вариантов: «${got.question}»`)
  if (got.tier === 'reprompt' && got.question !== undefined) problems.push('reprompt не должен задавать вопрос')
  const ok = problems.length === 0
  if (ok && proven !== undefined) fastPass[proven.layer]++
  const cat = byCat.get(row.expect.domain) ?? { pass: 0, fail: 0, fails: [] }
  if (ok) { cat.pass++; pass++ } else { cat.fail++; cat.fails.push(`row ${index + 1} [${sha256(lines[index])}] → ${problems.join('; ')}`) }
  byCat.set(row.expect.domain, cat)
}

const pad = (s, n) => String(s).padEnd(n)
report(`\nИТОГ: ${pass}/${rows.length} (${(100 * pass / rows.length).toFixed(1)}%)\n`)
report(`${cannedRuleLine(rows)}\n`)
report(`reminder fast-layer fallback: ${fastPass.reminder}/3; original adapter expectations remain cmd/execute`)
report(`ac fast-layer handoff: ${fastPass.ac}/11; original adapter expectations remain cmd (climate/setpoint)\n`)
report(`tiers: ${[...tierCount].map(([t, n]) => `${t}=${n}`).join(' ')}\n`)
report(`${pad('domain', 16)}${pad('pass', 6)}${pad('fail', 6)}rate`)
for (const [domain, c] of [...byCat].sort((a, b) => b[1].fail - a[1].fail)) {
  const total = c.pass + c.fail
  report(`${pad(domain, 16)}${pad(c.pass, 6)}${pad(c.fail, 6)}${(100 * c.pass / total).toFixed(0)}%`)
  for (const f of c.fails.slice(0, 12)) report(`    ✗ ${f}`)
  if (c.fails.length > 12) report(`    … ещё ${c.fails.length - 12}`)
}
if (pass !== rows.length) process.exitCode = 1
