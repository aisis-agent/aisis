# Isolated corpus evidence

The full intent corpus and dialog suites run through the native `runpod-run`
wrapper, or, when RunPod is unavailable (empty balance, HTTP 402), in a GitHub Actions job
([below](#execute-in-github-actions)). Deployment verifies their evidence and the current candidate at each
stage/prod color. It never executes those suites on the workstation or a running
home-service container, and missing evidence has no local fallback.

This v1 protocol is deliberately tied to the reviewed source-equivalent export:
25 source/config files, 11 installed package trees and their 13 literal links,
the unchanged 469-row private corpus and dialog fixture, the maintained runners,
and the hash-pinned Node 25.9.0 runtime. A separate eight-file maintained adapter
grammar closure checks the three explicitly identified reminder contracts and the 11 AC contracts.
The source closure includes `src/backend/negation.ts`, the module the fast-intent
layer imports to refuse negated phrases (overlay `ha-intents-safety`). It was
added to the closure rather than folded into `end-dialog.ts`, so the fork keeps one
file per concern and the receipt proves the module's exact bytes. The declared
closure is exact: a manifest that omits either module, or lists any source file
not declared here, is refused (`source closure differs`). `src/backend/ha-connection.ts`
is the second one: the fast-intent layer reads Home Assistant through it (the dashboard's connection store,
no proxy). The check covers the
manifest and the archive; it does not enumerate other files under `/src` in the image.
The Docker image is **not executed remotely**. The proof covers these exact
source/dependency bytes, then deployment independently verifies the immutable
image, runtime, source closure and nonsecret mode flags in each running color.
The existing API, handshake, switch, reconnect and rollback checks remain in place.

## Prepare the private inputs

Use an owned input directory within an isolated Git worktree. It contains only
`offloaded_corpus.py`, `manifest.json` and `payload.tar.gz`. Keep that directory
0700 and the JSON/archive/logs 0600. The helper must be copied from the reviewed
maintained revision, and its hash must match the manifest. Do not add the private
bundle or fixtures to this repository, public CI artifacts or a public container registry. The one
exception is the dedicated **private** repository of [Execute in GitHub Actions](#execute-in-github-actions),
which exists only to hold them (the run and its log, which may name fixture rows, must stay while the receipt is verified; delete both afterwards).

The tar archive has no wrapper directory. Each declared inventory path has its
leading slash removed. The five fixture/runner files are under `src/backend/corpus/`:
`intents-ru.jsonl`, `run_dialogs.mts`, `run_corpus.mts`, `expected_kind.mjs`, and
`check_reminder_layers.py`. The separate adapter source files are under
`verification/adapter/intent_grammar/`; they are not Quasar image members.
Original file modes and literal dependency symlinks are retained; hard links,
extra files, traversal, missing members and changed bytes are rejected. Privacy
comes from the enclosing 0700 directory, not from changing hash-relevant modes.

`manifest.json` has this structure (identities must be actual, not placeholders):

```json
{
  "schema": "aisis-corpus-offload/v1",
  "execution_kind": "runpod-source",
  "image_executed_remote": false,
  "candidate_image": "sha256:<immutable candidate ID>",
  "baseline_image": "sha256:<immutable base ID>",
  "baseline_layers": ["sha256:<actual base layer ID>"],
  "candidate_layers": ["<all base layers>", "sha256:<one overlay layer>"],
  "overlay_revision": {"commit": "<40 hex>", "tree": "<40 hex>"},
  "runner_revision": {"commit": "<40 hex>", "tree": "<40 hex>", "sha256": "<64 hex>"},
  "runtime": {"version": "v25.9.0", "archive_sha256": "<pinned archive hash>", "binary_sha256": "<pinned binary hash>"},
  "prod_grammar_hook": "on",
  "default_flags": {"ASR_CORRECT": null, "SEMANTIC_INTENTS": null, "AISIS_FAST_EARCON": null},
  "inventory": {"schema": "aisis-candidate-source-metadata/v1", "...": "complete verified inventory"},
  "fixtures": [{"name": "intents-ru.jsonl", "sha256": "<64 hex>", "bytes": 50661, "mode": 420}],
  "adapter_layer": {
    "schema": "aisis-adapter-layer-source/v1",
    "source_repo": "https://github.com/alex-mextner/aisis",
    "source_commit": "<ADAPTER_REVISION[source_commit] in offloaded_corpus.py>",
    "source_tree": "<ADAPTER_REVISION[source_tree] in offloaded_corpus.py>",
    "files": [{"repo_path": "services/yandex-station/code/intent_grammar/__init__.py", "archive_path": "verification/adapter/intent_grammar/__init__.py", "sha256": "<64 hex>", "bytes": 322, "mode": 420, "git_blob": "<40 hex>"}]
  }
}
```

Include all five fixture/runner rows and all eight adapter files. The complete `inventory` is the original candidate
metadata object, including source files, package entries/tree hashes, literal
links/edges and overlay provenance. Source modes are integers (for example 420 is
0644), not Git mode strings. The adapter block contains only the six reviewed
stdlib modules plus compiled `grammar/ru.json` and its `grammar/ru.yaml`
provenance. Both file hashes and Git blob identities are checked; the compiled
bundle's `source_sha256` must match that exact YAML file, which is not compiled or
executed in this run. Keep the collector's package-entry order: its tree
hash uses `JSON.stringify` rows ordered with `localeCompare(path, 'en')`.

The maintained overlay commit and the Quasar source/image provenance are separate
identities. `runner_revision` binds this helper and deployment source; a normal
squash merge is acceptable only if its complete tree equals the reviewed tree.
The pre-squash commit is retained as provenance; it need not remain reachable in
a fresh clone. The current complete tree and clean tracked/untracked working tree
are checked independently, as are the actual current private fixture hashes.
An updated source, dependency, runtime, fixture, mode or image requires new evidence.

Run the deployment from a clean, isolated checkout of that complete reviewed
tree. Keep its private inputs and receipts outside the checkout. The existing
`deploy.sh unit` command defaults to the live `~/xp/aisis/services/yandex-station/code`
directory; that mutable unit-install target must be separate from this release
checkout. Concurrent edits, unit installs or unrelated untracked files in the
release checkout intentionally stop the gate. Do not discard them or relax the
check: use the preserved clean release checkout. The operator must not mark
release paths `assume-unchanged` or `skip-worktree`; Git's index flags are within
the stated same-user trust boundary.

## Execute once through the native wrapper

Use the existing native admission/budget/credential guards, a 900-second maximum,
the unprivileged execution user, no keep/TTL override, and normal termination.
The sync directory must contain only the three prepared inputs. The command
recorded by the native ledger must be exactly this argv (substitute actual hashes):

```sh
python3 offloaded_corpus.py run --manifest manifest.json --bundle payload.tar.gz \
  --manifest-sha256 MANIFEST_SHA256 --bundle-sha256 BUNDLE_SHA256 \
  --runner-sha256 RUNNER_SHA256
```

The helper has an inactive default and refuses `run` outside its manifest's isolated
context (the native unprivileged RunPod context, or the GitHub Actions job described [below](#execute-in-github-actions)). It verifies the archive, source/dependency closure,
fixture and runner hashes, downloads the fixed official Node archive and checks
both archive and binary hashes. It runs all original corpus and dialog cases
in two clean environments: stage with `GRAMMAR_HOOK=off`, then the freshly observed
prod mode. No host environment or token is inherited. All five adapter/settings
endpoints are explicitly set to their audited paths on `http://127.0.0.1:9`.
The dialog fixture retains its existing mocked fetch and dummy HA credentials.
Ambient ancestor module directories are rejected. Node's documented
[`--no-global-search-paths`](https://nodejs.org/download/release/v25.9.0/docs/api/cli.html#--no-global-search-paths)
option prevents global module lookup. The deployed inspector rejects symlinked
source/package ancestors and undeclared nested dependencies; the two recorded
generated pnpm shims are recognized by their exact paths, bytes and hashes.
The test runtime explicitly sets `NODE_ENV=production`, matching the observed
serving child, and `TSX_DISABLE_CACHE=1`, the pinned tsx loader's explicit
in-memory-cache input. Together with `NODE_OPTIONS`, these exact values are
recorded in the native result and checked by its consumer; the runner hash binds
their implementation. The host environment cannot replace them.

The serving pnpm bootstrap has a standard `NODE_PATH` fallback into its shared
hoist. That is not exported or represented as absent. Preparation must resolve
the seven declared dependency edges from their actual caller contexts with that
serving environment and verify their inventoried target roots. The observed
snapshot resolves all seven edges from 42 literal caller/metadata contexts to
those exact roots. Type-only edges use package metadata and esbuild's platform
edge uses its actual binary path. The inspector still rejects package-local
shadows and extra non-root source `package.json` or `tsconfig.json` files. This is
evidence for the declared tested closure, not execution of every module in the
production image or a claim that the image has no other packages.

### Reminder and AC layer contract

The original corpus remains byte-identical at 469 rows, including the three
reminder `cmd/execute` expectations and 11 AC `cmd` expectations (turn-on `climate`,
setpoint `setpoint:N`). The previous direct fast-layer-only runner reported 466/469
because that layer deliberately returns `llm/llm` for reminders, and the reminder-bridge
runner 458/469 once the quasar image carries the `ac-defer-to-adapter` overlay, which hands
AC turn-on/set phrases to the adapter. The contract is therefore coupled to that overlay: an
image without it answers those 11 rows `cmd/execute` and fails the gate, so only an image
built with `ac-defer-to-adapter` gets a receipt now (deploy it after the adapter prerequisites
named in the overlay README are live).
The maintained runner now invokes its adjacent checker synchronously, with no
shell, using the actual absolute `sys.executable` supplied as
`AISIS_CORPUS_PYTHON` and the fixed `AISIS_CORPUS_ADAPTER_DIR` payload path.
The isolated stdlib-only child loads the eight hash-bound maintained grammar
files. It must actually prove `reminder.in`, the original 600/600/7200-second
slots and note digests, and exactly the `timer.start` action for those three
exact row hashes (schema `aisis-layer-contract/v2`, `cases`). For the 11 AC rows
(rows 3, 20, 98, 117, 166, 168, 293, 341, 422, 427, 459, each pinned by row and phrase
sha256 with the original expectation required) the default-phase
`grammar.decide(text)` (the pre phase abstains, the adapter owns them after the container's own handlers) must return `climate.set`,
tier `execute`, not fuzzy, confidence 1.0, no parts, with the room slug and setpoint temperature of the pinned
contract and exactly the `ha.climate` action (`mode` none; `temperature` none for turn-on) (`ac_cases`). It executes no action. Only after
that real proof does the Node runner require strict `llm/llm` from the pure fast layer for each of those 14 rows
(and no resolved action; for them the row's own `action` is not compared); the remaining 455 rows retain their original
fast-layer checks. Missing, changed, duplicate or failed checker evidence cannot count as a passing corpus case.

No precomputed pass sidecar is accepted. The native result records the actual
CPython implementation, version, absolute executable and binary SHA256 used for
the checker, and the executable is rehashed after the run. This identifies the
real test interpreter; it does not claim that Python belongs to the Quasar image
or that the live adapter process was executed. The current maintained adapter
files and original private fixture hashes are also rechecked by deployment.

Every process must actually exit 0 and print exactly one complete summary:
469 of 469 corpus cases and 195 of 195 dialog cases, in **each** mode. A partial total,
missing/duplicate summary, timeout or nonzero process exit fails. The true process
exit is retained. A single `AISIS_CORPUS_RESULT_V1=` marker binds the successful
results to manifest/archive/runner/Node hashes. The unchanged package/source bytes
are checked after the run as well. Native private logs retain suite output.

## Collect and consume the real evidence

Capture the native wrapper's original combined stdout/stderr in a private raw
lifecycle log. After it exits, retain that actual transcript: the canonical run
ledger records completion before cleanup and does not contain a termination row.
Collection requires the ordered waiting-for-pod, exact runner command, complete
canonical run output, exit 0 naming its actual native log, and termination or
confirmed already-gone message. A termination failure rejects the receipt.

```sh
python3 services/yandex-station/corpus-runner/offloaded_corpus.py collect \
  --manifest /private/input/manifest.json --bundle /private/input/payload.tar.gz \
  --run-log /home/OWNER/.cache/runpod-run/runs/ACTUAL_NATIVE_LOG.log \
  --termination-log /private/ACTUAL_OUTER_WRAPPER.log \
  --pod-id ACTUAL_POD_ID --ledger-line-sha256 ACTUAL_LEDGER_LINE_SHA256 \
  --output /private/input/corpus-receipt.json
```

The collector and consumer reopen the canonical account-home native ledger and
run log, matching the actual command, successful exit, explicit pod and ledger-line
identity, result marker and log hashes. The ledger line hash includes its original
newline. A failed or separate earlier attempt cannot be selected accidentally.
Only the row with that exact raw-line hash is parsed, so a concurrent incomplete
append or an unrelated malformed row cannot invalidate the selected evidence.
A copied success JSON or a standalone termination line is insufficient. Native
evidence must remain private and owned by the current operator; the helper never
changes native files or permissions. The receipt stays beside the original
`manifest.json`; both are needed for later verification.
This is an audit of the owner's native execution records, not cryptographic
attestation against an owner who can rewrite the ledger and every matching log.

Prefer the prebuilt immutable candidate, so deploy cannot rebuild a different ID:

```sh
services/yandex-station/bluegreen/deploy.sh deploy \
  --image sha256:ACTUAL_TESTED_IMAGE --corpus-receipt /private/input/corpus-receipt.json
```

`AISIS_CORPUS_RECEIPT` supplies the same mandatory receipt for `stage-check` and
`adopt`. Legacy build inputs may still be used, but only a build that reproduces the
already-tested immutable ID (for example an unchanged cache hit) can continue.
A new image ID requires its own export and isolated execution; deployment does
not relabel old evidence for it. The prebuilt `--image` path avoids that ambiguity.
At each stage-blue, stage-green and idle-prod gate, verification hashes current
source/dependency bytes and Node, checks that source-altering mounts are absent,
and compares explicitly reported grammar/default flags. A missing grammar value
does not masquerade as stage-off. The known `/src/fillers` asset mount is outside
the fixed export; other mounts overlapping source/dependency/config paths fail.
This metadata-only inspection performs
no corpus, API or device request. The individual existing smoke/handshake/rollback
gates then run normally.

## Execute in GitHub Actions

Same suites, same fixed totals, same receipt consumer; only the execution record differs. Use it when RunPod cannot
rent a pod. The manifest declares it: `"execution_kind": "actions-source"` and
`"actions": {"repository": "OWNER/PRIVATE_REPO", "workflow": ".github/workflows/corpus.yml", "ref": "refs/heads/main"}`
(everything else is prepared as above). The job runs in a **private** repository that holds only
`inputs/manifest.json` and `inputs/payload.tar.gz` (the bundle is far over the 48 KB secret limit and the job log names
fixture rows when a case fails, so a public repository or an Actions secret does not fit) plus
[`ci/corpus.yml`](ci/corpus.yml) as its `.github/workflows/corpus.yml`. The job uses no secret: its own token reads its repository,
the public aisis checkout needs none, no RunPod key is involved.

```sh
gh workflow run corpus.yml -R OWNER/PRIVATE_REPO -f aisis_commit=RUNNER_COMMIT \
  -f manifest_sha256=... -f bundle_sha256=... -f runner_sha256=...
gh run list -R OWNER/PRIVATE_REPO --workflow corpus.yml     # wait for success, note the run id
python3 services/yandex-station/corpus-runner/offloaded_corpus.py collect-actions \
  --manifest /private/input/manifest.json --bundle /private/input/payload.tar.gz \
  --run-id RUN_ID --output /private/input/corpus-receipt.json
```

`run` refuses to start outside an unprivileged GitHub-hosted job of exactly that repository, workflow and ref dispatched by
`workflow_dispatch`, and unless the aisis checkout is clean at `runner_revision.commit` with the same tree. Its result line
adds the run identity (`repository`, `run_id`, `run_attempt`, `workflow_ref`, `ref`, the private commit `sha`, the runner commit
and tree). The workflow's `run-name` repeats the dispatch inputs, so GitHub reports the run's `display_title` as
`corpus <aisis_commit> <manifest_sha256> <bundle_sha256> <runner_sha256>`.

A receipt is never trusted for what it says about itself. `collect-actions` **and every `verify`** ask GitHub (via
`gh api --hostname github.com`, with `GH_HOST`, enterprise tokens, proxy and CA variables removed from its environment; `gh`
must be logged in with read access to the private repository) for the run, its single job `corpus`, the job log, the workflow
file at the run's commit and the tree of the manifest's `runner_revision.commit` in the aisis repository, and require that
they still equal the recorded `actions-evidence.json` (0600, beside the manifest). The receipt (`"actions"` instead of
`"native"`) binds that file's hash, the run and job ids, the run's commit `head_sha`, the workflow file hash, the job-log hash
and the manifest's `aisis_commit`/`aisis_tree`. The checks: the run belongs to the declared **private** repository, workflow
path and branch, was started by `workflow_dispatch`, completed with conclusion `success` with one job whose steps all
succeeded; the workflow file is byte-for-byte [`ci/corpus.yml`](ci/corpus.yml) (its hash is pinned as `WORKFLOW_SHA256`
inside the helper, so the manifest cannot choose another workflow, and a test keeps the pin equal to the file); the runner
commit has exactly `runner_revision.tree` on GitHub; `display_title` equals the title above for exactly this manifest,
bundle and runner revision; one result marker in the log whose manifest/bundle/runner/Node identities, 469/469 and 195/195 in
both modes, run identity, runner commit and tree all match. A receipt for another image/tree/bundle, a forged or edited
evidence file or log, a log GitHub no longer serves (Actions logs expire after the repository's retention period, 90 days by
default) or an unreachable API is refused; there is no offline fallback. Changing `ci/corpus.yml` means changing the pin and
therefore the runner revision.

The collector writes in this order: evidence file (atomically, never over an existing file), then the receipt, staged
under a temporary name, accepted by the same verifier and only then linked into place without replacing anything. Any
failure removes the evidence file it created and leaves no receipt.
