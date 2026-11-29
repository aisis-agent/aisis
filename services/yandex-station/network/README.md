# Speaker network: scoped DNS relay and TLS fronts

This tree runs the speaker-facing network services: a device-scoped DNS relay and the two
TLS profiles (`compat`, `voice`) for the pinned `aisis-https` proxy. The always-on LAN
front that deploys them on the odroid host lives in [`lan/`](lan/README.md).

Everything personal (addresses, MACs, `config.json`, rendered `compat-nginx.conf` /
`voice-nginx.conf`, certificates, the proxy build context) lives in an owner-only directory
**outside this checkout**, referenced by `AISIS_NETWORK_CONFIG_DIR`. `config.example.json`
documents the schema with documentation addresses and synthetic MACs. The October
`prepare_local.py` / `router_control.py` tools that rendered the Nginx configs and drove the
router were not carried into this tree: the running front's config was seeded from the
owner's inventory and DHCP/DNS now run on the front host itself (`lan/`), so router-side
plans and rollback no longer apply. Re-rendering the private Nginx configs after adding
voice targets remains an owner action; recreate `tls-voice` afterwards (a running Nginx ACL
does not reload automatically).

## Services (`compose.network.yaml`)

- `dns-relay` — `dns_forwarder.py` with the private `config.json`. Binds only the configured
  LAN address, TCP/UDP 53. Overrides answers only for the explicitly listed IP/MAC targets;
  everyone else is forwarded to the original upstreams.
- `tls-compat` (`--profile compat`) — `!domain` mode: forwards original Yandex responses for
  the three configuration hostnames, unchanged.
- `tls-voice` (`--profile voice`) — forwards only `uniproxy.alice.yandex.net` to the
  replacement backend, preserving the domain prefix expected by its WebSocket router.
  Account, OAuth, GLAGOL and system sync endpoints are never selected.

`compose.network.yaml` resolves its `./network/...` bind mounts relative to its own directory,
 so it runs where `lan/bin/front-install.sh` places it on the front host (`<front
 dir>/release/compose.network.yaml` with `release/network/` beside it) — not in-place from this
 checkout. CI covers the suites; nothing in CI starts these services.

`compat` and `voice` share ports 80/443 on `AISIS_SPEAKER_BIND_IP`; run only one.

## Verify without changing any resolver

From a separate authorized LAN host:

```bash
python3 probe_dns.py --server <private-LAN-bind-address> --upstream <original-DNS-address>
```

Four explicit queries (UDP and TCP, one public and one Quasar name); the host's own
resolver settings are not touched. The local socket transport test must pass on the actual
front host; a skip in a restricted sandbox is not runtime verification.

Tests: `python3 -m unittest test_dns_forwarder` (13 tests) and the rootless suites under
`lan/tests/`, `lan/failover/`, `lan/watcher/`.

## Operational limits (unchanged from the October design)

- A DNS change alone does not move a live WebSocket; speakers reconnect at their own pace.
- A real microphone request, backend transcription and audible reply must be observed
  before claiming voice migration for a speaker.
- No ADB activation or firmware flashing is part of this path. Speaker `resolv.conf.head`
  switching over `adb` is a separate opt-in tool in `lan/speaker/`.
- The `voice` WebSocket crosses the LAN unencrypted to the backend (see `lan/README.md`).
