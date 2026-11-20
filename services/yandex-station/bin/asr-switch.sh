#!/usr/bin/env bash
# Choose the recogniser behind the voice gateway with ONE setting: AISIS_WYOMING_URI in ~/.config/aisis/runtime.env (ticket #59).
#
#   asr-switch.sh gigaam     start wyoming-gigaam, wait for it, point the gateway at it, restart the gateway, probe, stop wyoming-whisper
#   asr-switch.sh whisper    the rollback: start wyoming-whisper, wait for it, point the gateway back, restart the gateway, probe,
#                            stop wyoming-gigaam. Restores the previous URI saved by the forward switch (or the stock tailnet one)
#   asr-switch.sh status     the configured URI, which unit serves it, the gateway's /healthz/asr verdict
#
# The old service is stopped, never removed or disabled: `asr-switch.sh whisper` brings it back. If the new recogniser does not answer, or
# the gateway's /healthz/asr does not report it healthy, the script puts the old URI back and exits 1, leaving the old unit running.
# Home Assistant addresses wyoming-whisper directly (:10300), not this URI: `--keep-whisper` leaves it running when it must stay available.
set -euo pipefail
env_file="${AISIS_RUNTIME_ENV:-$HOME/.config/aisis/runtime.env}"
state="${AISIS_ASR_SWITCH_STATE:-$HOME/.local/share/aisis/asr-switch.previous-uri}"
gateway_unit="${AISIS_STT_UNIT:-aisis-station-stt.service}"
health_url="${AISIS_STT_HEALTH_URL:-http://127.0.0.1:31121/healthz/asr}"
gigaam_uri="tcp://127.0.0.1:10301"
keep_whisper=0
target=""
for arg in "$@"; do
  case "$arg" in
    gigaam|whisper|status) target="$arg" ;;
    --keep-whisper) keep_whisper=1 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "usage: $0 gigaam|whisper|status [--keep-whisper]" >&2; exit 2 ;;
  esac
done
[[ -n "$target" ]] || { echo "usage: $0 gigaam|whisper|status [--keep-whisper]" >&2; exit 2; }

current_uri() { sed -n 's/^AISIS_WYOMING_URI=//p' "$env_file" | tail -n1 | tr -d "'\""; }
set_uri() { # set_uri URI: replace the assignment in place (the last one wins in a systemd EnvironmentFile), append when absent
  local tmp; tmp=$(mktemp "$env_file.XXXXXX"); chmod --reference="$env_file" "$tmp"
  if grep -q '^AISIS_WYOMING_URI=' "$env_file"; then sed "s|^AISIS_WYOMING_URI=.*|AISIS_WYOMING_URI=$1|" "$env_file" > "$tmp"
  else { cat "$env_file"; echo "AISIS_WYOMING_URI=$1"; } > "$tmp"; fi
  mv "$tmp" "$env_file"
}
wait_port() { # wait_port URI: the recogniser accepts connections
  local hostport=${1#tcp://} host port attempts=90; host=${hostport%:*}; port=${hostport##*:}
  while (( attempts-- > 0 )); do (exec 3<>"/dev/tcp/$host/$port") 2>/dev/null && return 0; sleep 1; done
  return 1
}
gateway_verdict() { # /healthz/asr: 200 healthy, 503 the recogniser answered wrongly, anything else no verdict
  curl -s -o /dev/null -m 20 -w '%{http_code}' "$health_url" || true
}
wait_healthy() {
  local code attempts=30
  while (( attempts-- > 0 )); do code=$(gateway_verdict); [[ "$code" == 200 ]] && return 0; sleep 2; done
  echo "gateway /healthz/asr answered $code" >&2; return 1
}
unit_of_uri() { case "${1##*:}" in 10300) echo wyoming-whisper.service;; 10301) echo wyoming-gigaam.service;; *) echo "";; esac; }

if [[ "$target" == status ]]; then
  uri=$(current_uri)
  echo "AISIS_WYOMING_URI=$uri  unit=$(unit_of_uri "$uri")  state=$(systemctl --user is-active "$(unit_of_uri "$uri")" || true)  /healthz/asr=$(gateway_verdict)"
  exit 0
fi

old_uri=$(current_uri)
if [[ "$target" == gigaam ]]; then
  new_uri="$gigaam_uri"; new_unit=wyoming-gigaam.service; old_unit=wyoming-whisper.service
  [[ "$old_uri" == "$new_uri" ]] || printf '%s\n' "$old_uri" > "$state"
else
  new_uri=$(cat "$state" 2>/dev/null || true)
  [[ -n "$new_uri" ]] || { echo "no saved previous URI ($state): set AISIS_WYOMING_URI by hand" >&2; exit 1; }
  new_unit=$(unit_of_uri "$new_uri"); old_unit=wyoming-gigaam.service
  [[ -n "$new_unit" ]] || { echo "refusing to roll back to $new_uri: no known unit serves it" >&2; exit 1; }
fi

systemctl --user start "$new_unit"
if ! wait_port "$new_uri"; then
  echo "$new_unit does not answer on $new_uri; nothing changed" >&2; exit 1
fi
set_uri "$new_uri"
systemctl --user restart "$gateway_unit"
if ! wait_healthy; then
  echo "rolling the URI back to $old_uri" >&2
  set_uri "$old_uri"; systemctl --user restart "$gateway_unit"; exit 1
fi
if [[ "$keep_whisper" -eq 0 || "$target" == whisper ]]; then
  systemctl --user stop "$old_unit"
fi
echo "gateway now uses $new_uri ($new_unit); $old_unit $( [[ "$keep_whisper" -eq 1 && "$target" == gigaam ]] && echo 'left running' || echo stopped, restorable with: asr-switch.sh "$([[ $target == gigaam ]] && echo whisper || echo gigaam)")"
