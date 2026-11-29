# Backlog triage, 2026-11-29

Scope: open issues #3-#125 not owned by other work (#106-#108, #110-#138, #295, #284, #299, #300, #318 and the
branches/PRs for #260 #162 #163 #90 #154 #160 #231 #251 #122 #214, #306-#312, #320 are excluded), plus the music epic and
hardware/UX tickets. Evidence is on `origin/main` at 0dfd017 (2026-11-29), read-only; no hardware, no live audio.
Where the code lives in the separate `aisis-quasar` fork, it is named as such.

Verdicts: **DONE** (evidence present, ready to close), **OBSOLETE**, **SMALL** (software-only fix), **IN-PR** (fix exists on a
branch/PR, not on main), **OWNER** (needs owner, hardware, host access or live listening).

Closing note: `task done` refused to close DONE/OBSOLETE tickets (acceptance criteria unchecked, and the
images-render guard fires on stale links in old comments). Each ready-to-close ticket carries a triage comment with the
evidence; closing needs the owner (or an approved gate exception).

## Ready to close (comment with evidence posted)

| # | Verdict | Evidence |
|---|---|---|
| 28 | OBSOLETE | Vosk on the Odroid is gone; the gateway uses Wyoming faster-whisper; no `vosk` on main. |
| 41 | OBSOLETE | Superseded by the `aisis-quasar` fork, `quasar-source.lock`, `verify_quasar_image.py`. |
| 52 | DONE | `bluegreen/` (bgctl, deploy.sh corpus_check, smoke, drill, failover, test_failover). Retention remainder is #44. |
| 67 | DONE | `speech_frontend` lift `AISIS_STT_NORM_DBFS`, `stt_norm` log in `stt_wyoming.py`. |
| 68 | DONE | Relative volume steps in the quasar fork (`ha-intents.ts`); the ticket body ticks every criterion with prod evidence. |
| 82 | DONE | `tg_topic` passed as `--topic` in `clipfeed.py`; `test_clipfeed_tg.py` (PR #83). |
| 84 | DONE | `CLIENT_TIMEOUT_S` below the quasar timeout, asserted in `test_hacli.py` (PR #86); hacli retired by #316. |
| 87 | DONE | Whisper prompt without one-word imperatives, `test_voice_vocab.py` (PR #93); arbitration is #95. |
| 125 | DONE | `jev.py` route question/switches/emergency guard, shadow log in `adapter.py`, `test_adapter_jev.py`. |
| 55 | DONE | Fuzzy matching in `aisis-quasar` (`fuzzy-ru.ts`, corpus 575/575); later garbage-action work is PR #342. Keep open only for that. |
| 17, 24 | DONE (other repo) | HA config repo commits (person_likes plugin, alice_music package); only a real second-account / voice run remains (owner). |

## SMALL (software-only)

| # | Fix |
|---|---|
| 97 | **Fixed on branch `triage2-doc`**: `music_any` passes its resolved player to `music_shuffle`; a shuffle start carries no cache key (`_start_play(key=None)`); test `MusicAnyTests.test_speaker_is_resolved_once_and_no_cache_key_is_touched`. |
| 30 | `ERROR_REPLY` in `adapter.py` still names ChatGPT; make it provider-neutral and assert it (full Claude-path test needs PR #31). |
| 36 | Fork `uniproxy.alice.yandex.net.ts` matches `/uni.ws` by equality; parse the pathname (change lives in `aisis-quasar`). |
| 38 | Music and weather done; no todo skill (`todo.get_items/add_item`) - add skill, grammar rows, tests. |
| 44 | `deploy.sh`: add a free-space floor check and a builder prune; owner re-measures swap. |
| 49 | Fork `fillers.ts` has no tests and `fillers.json` is not in the repo: add a check script. |
| 53 | `dialogstore.py` has no `test_dialogstore.py` (store, prune, concurrent writes). |
| 56 | `speaker_settings.py` (`classify`, `validate_changes`) has no test file; add and wire into CI. |
| 62 | Code (digit homophones, `BARE_NAME_MIN_SCORE`) is present but untested: add resolve tests; live listening remains with the owner. |
| 66 | `clipfeed/clipbot/cliptruth`: tests only cover topic/diag; add quiet-hours, rate-limit, reply-to-truth tests. |
| 69 | `user_prompt.py`: add validation/sanitising/persistence tests. |
| 98 | Add a named log line for a missing weather-cli place config and a bootstrap step. |
| 111 | `deploy.sh`: explicit weather-routing check against the built image before the flip. |
| 112 | `install-weather-cli.sh`: pin the cloned revision (`WEATHER_CLI_REF`) and `--check` it. |
| 120 | `deploy.sh unit stt` installs only `stt_wyoming.py`; install imported local modules (`spotter_clips.py`, `voiceclips.py`) with rollback. |
| 57, 61, 65, 71, 72 | Missing unit tests (`speaker_clock`, `music_control`, `dashboard_dicts`, `led_animation`, `dialog_context.recent_block`); live checks stay with the owner. |

## IN-PR / on a branch

| # | Where |
|---|---|
| 29 | PR #31 (claude_primary; fail-closed decision). |
| 50, 51 | PR #316 retires `hacli.py`; its `REPLY_HA_DOWN` has no ETA by design - decide whether #50 stays. |
| 76, 113, 115, 116 | branches `research-nightly2` / `ci-nightly2` (keyless test, CI steps, theora skip); no PR yet. |
| 114 | branch `research-nightly2` (routing-research labels); no PR yet. |
| 118 | branch `ci-nightly2` (`prepare_overlay.py` accepts patched file); no PR yet. |
| 95 | draft PR #94 (utterance arbiter, stale since 2026-11-15, open review findings). |
| 32 | `scoped_dhcp.py` only on the `aisis-network-recover` worktree branch; not on main. |

## OWNER / hardware / live listening

| # | Remaining step |
|---|---|
| 3 | Epic: wake false-accepts/hour on 100 h, STT latency, end-to-end bench are live-data results. Software slices: #4, #5, #6. |
| 4 | `apps/speaker` is absent; fake-backed surface loop is offline-testable (events client, STT/TTS/ducker fakes, barge-in <=300 ms with injected clock). Real wake/reboot/ducking proof is live. |
| 5 | Offline bench harness with loud-failure gates (all-silent input, constant scores, empty manifest -> non-zero exit); the real report on the host is live. |
| 6 | Docs: endpoint contract (Turn->Answer JSON, device-key pairing, loopback bind, `speaker_label` is a hint) in spec 140; the OpenClaw bring-up is host work. |
| 7, 9 | Voice choice needs listening; wake models need wakebench in the separate vad-cli repo. |
| 8 | `speakerid.py` is single-owner only; household profiles need recordings and a 3-day shadow log. |
| 10, 13-16, 21-23, 25 | Music epic: infra verified only in comments (MA host network, 2.10.4, Sendspin player, ytmusic); soak tests, cookie-expiry, ducking on 10 live wakes, TV drop-outs and the Voices tab are live or in the HA config repo. |
| 11, 19 | Host/GPU work (HGA memory, OpenClaw service); owner may close as obsolete given the AISIS adapter path. |
| 18 | Needs speaker identification (#8) and 30 spoken commands. |
| 26 | No acceptance criteria; fold into #7 (TTS bake-off) or close. |
| 32, 39, 40 | LAN DHCP check on real network; set `AISIS_ADAPTER_TOKEN` in host env and container; dashboard UI sources are not in the repo. |
| 37, 42, 43, 45, 46, 47, 48 | Persona sign-off + latency p50; shadow data/laya-train GPU repro (external repo); CAM++ enrolment and threshold; `fillers.json`/UI sources only on the host; MA swap on the Odroid; follow-up window needs a >=15 s reply on a real speaker. |
| 54, 58, 60, 63, 70 | Deploy then one listening check each (Alice voice, «Повтори?», silence gets no reply, unanswered question ends dialog, 50 truth verdicts for `--from-truth`). |
| 59 | Owner decision: stay on Whisper; Tier C needs 100 human labels (3 exist). Left open on purpose. |
| 64 | Real phone AirPlay session (pause/resume/stop). |
| 73 | Dialog FSM not implemented; multi-milestone, owner decides to build or close (#58, #72 delivered parts). |
| 89 | Fast intent in the quasar image always sends cool; late-answer part superseded by #316. Overlay fix needs the live image source. |
| 103 | Say «включи свет» in the studio and check the clip feed (overlay deployed). |
| 117 | Product decision: no action, clarification, or household fallback for a room without a usable AC. |
