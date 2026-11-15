# Living-room launch commands for AISIS

This overlay adds explicit Netflix and YouTube commands to the existing fast intent layer. The target is always the living-room TV/Chromecast pair, including requests spoken to the Studio AISIS speaker.

Accepted commands use «открой», «включи» or «запусти» with Netflix/Нетфликс or YouTube/Ютуб/Ютюб/Ютьюб, optionally «на телевизоре»/«на ТВ»/«на телеке»/«на телике» and «пожалуйста». Complete-phrase matching rejects questions, negations, music requests, off/pause/volume commands and compound requests.

The layer invokes exactly one `script.turn_on` call for `script.living_room_netflix` or `script.living_room_youtube`. Those HA scripts own power synchronization and launch. AISIS observes `media_player.televizor` afterward. An active state plus the expected `app_id` confirms success; old activity retained while off, stale HA cache, unavailable data or another app do not. The single request and subsequent observation share a four-second reply budget; the existing three-second HTTP request timeout is preserved. Every observation races the remaining budget and clears its timer, so late success or an unresolved read stays pending. An accepted launch that is still pending gets an explicit unconfirmed reply. An uncertain request is never retried.

## Projector fireplace

The complete commands «открой», «включи» or «запусти камин», optionally «на проекторе», invoke only `script.living_room_fireplace`. Other targets, heating requests, questions, negation, songs and caller-provided URLs do not match. The HA script owns projector/Kodi power, the fixed local video and repeat management. AISIS does not launch the TV.

The video marker is `fireplace-fastily-1080p.webm`. Kodi HA `media_content_id` can contain a library unique ID rather than a file path, so it is not used as file identity. The supported title representations are that filename, its extensionless stem and its full local path under `/home/ultra/KodiLibrary/Ambience/`. Deployment acceptance checks the actual `Player.GetItem.file` separately. AISIS also requires `sensor.living_room_fireplace` to report playing, owned=true, file_matches=true and repeat=one. Its observed_at must come from a successful Kodi RPC observation after this launch began, with at most two seconds of future clock skew. Missing, stale, foreign, malformed or nonlooping evidence remains pending; no launch is replayed.

## Source provenance

The baseline was read from the actual active `aisis-quasar-prod-blue` image, not the separately modified source cache.

- Image: `sha256:b05533500fe7e99c90cb47137ac3a5af99aaa71034fc3ccb01dbaa69e72661f9`
- `/src/backend/ha-intents.ts`: `d27745ec7670384fe960b409f3ccdfed4f1043773a31a8c9b38671041c85cebc`
- Reviewed patched matcher: `c84c47f9d291d182d9decc0bc82b1a294c3c8a7a7af543d882a8d9192dfef268`

`prepare_overlay.py --baseline FILE --output-dir NEW_DIRECTORY` checks that baseline, applies the exact small patch with no fuzz, checks the result and copies the new helper. It emits a source manifest and private automatic execution log. It does not deploy or launch devices.

The existing blue/green stage, corpus, dialog, idle-color readiness and switch checks remain required. Full corpus and adversarial execution belongs on the managed RunPod runner; the image and all executed source/dependency bytes must match the stage/idle candidate before switching.

## Targeted tests

On the managed RunPod runner, use Node26 and TypeScript5.9.3 for the actual-matcher contract harness:

`AISIS_ACTIVE_MATCHER_SOURCE=/path/to/captured-or-patched-ha-intents.ts AISIS_TURN_MEMORY_SOURCE=/path/to/captured-turn-memory.ts node --experimental-vm-modules --test tests/*.mjs`

The actual-matcher tests evaluate the captured production matcher with the captured production `turn-memory.ts` and external service modules isolated; they prove the new dispatch location, exact nonblocking service payload, and error/cache boundaries. Pure tests exercise the complete phrase grammar and bounded one-shot action. They complement the original corpus/dialog gates and do not prove physical app launch.

Confirmed launches record their phrase in the existing deferred-text action slot. Explicit command repeats re-enter the same one-shot launch and readiness path, with a fresh four-second budget. Pending, rejected or uncertain launches record their spoken outcome as an existing `say` action on the same turn. Command-history selection therefore keeps that outcome eligible across later answer-only turns, without dispatching an older launch or volume action. Plain repeats still say the latest eligible answer; a newer eligible command replaces the outcome for command repeats. The existing history size, expiry, voice preference, answer-only repeats and nonlaunch repeat-recording policy remain unchanged.

The captured production `turn-memory.ts` used by the sequential regression has SHA-256 `0c2ee7e4be189e6d5c159f23a5492459c2d4b850102b1b4690bfb64c84ef3c19`. Each harness instance evaluates that actual source with the actual matcher in one VM; memory functions are not stubbed. Clock and network boundaries remain isolated. Regressions cover older volume isolation, explicit command repeats, pending/failure replies, repeat readiness, expiry and overlapping text/voice turns for both targets.

The existing HA proxy classifies the three named launch scripts as non-replayable. A transport failure returns HTTP502 with `X-Aisis-Delivery: unknown` and `{"delivery":"unknown","queued":false}`. Lost proxy responses, the three-second fetch timeout and HTTP202 remain unconfirmed delivery: AISIS says the command may have run, emits no success earcon, reads no pre-existing native state and never automatically retries. Genuine HTTP401/403 remain known rejections. Successful HTTP200 still requires the native confirmation above; accepted but unobserved launches remain pending. Install the corrected proxy before this client, inspect its queued count before restarting, and keep it installed if the client is rolled back.

Every nonconfirmed outcome of an explicit launch repeat, including pending readiness, a known rejection and unknown delivery, records a spoken barrier with the original launch phrase. Further plain or command-specific repeats say that outcome without another POST or selecting an older command. Confirmed repeats still check fresh readiness within the same four-second budget. Ordinary nonlaunch repeats keep their existing recording and voice/text preference policy.

A nonconfirmed explicit launch repeat carries the selected turn identity in its existing per-call trace. Its outcome uses that selected turn's origin only while that exact command remains eligible. A newer eligible command, expiry or eviction prevents recording the older outcome, so delayed results cannot mask a newer voice command. History objects and the general voice preference policy are unchanged.
