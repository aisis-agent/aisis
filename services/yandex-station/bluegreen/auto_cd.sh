#!/usr/bin/env bash
# Continuous deployment for the host: nobody runs a rollout by hand (runbook: README «Automatic deployment»).
#
#   auto_cd.sh sync  [--dry-run]   after a merge to main (CI green on that commit): fast-forward the deploy checkout, install changed
#                                  units/drop-ins and the fast-tier env, restart ONLY the services whose files changed, silent restarts
#                                  (adapter, stt, dashboard, clipfeed, failover) through `deploy.sh unit`; a unit that does not come up
#                                  puts the checkout back and restarts the units again on the old code. Also fast-forwards the primary
#                                  checkout. Every 5 minutes (aisis-auto-cd.timer).
#   auto_cd.sh image [--dry-run]   the prepared quasar image of $AISIS_QUASAR_PENDING (IMAGE=sha256:… RECEIPT=/path/corpus-receipt.json):
#                                  `deploy.sh deploy --image … --corpus-receipt …` from a clean checkout of the receipt's commit, ONLY
#                                  between 01:00 and 05:30 local (the brief speaker reconnect is audible); deploy.sh flips back on a failed
#                                  health check or a speaker that does not reconnect. (aisis-auto-quasar.timer, 01:10, 03:10)
#
# Idempotent; one run at a time (auto-cd.lock); `deploy.sh` takes maintenance.lock around every restart. A function body is parsed whole
# before it runs, so fast-forwarding this very file mid-run cannot corrupt the running copy.
set -uo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

main() {
  local state_dir=${AISIS_BG_STATE:-$HOME/.local/share/aisis/bluegreen-state}
  local cd_state=$state_dir/auto-cd
  local deploy_dir=${AISIS_DEPLOY_DIR:-$HOME/xp/aisis/.worktrees/deploy-main}
  local primary_dir=${AISIS_PRIMARY_DIR:-$HOME/xp/aisis}
  local conf_dir=${AISIS_CONF_DIR:-$HOME/.config/aisis}
  local repo=${AISIS_CD_REPO:-aisis-agent/aisis}
  local dry=0 cmd=${1:-sync}
  [[ ${2:-} == --dry-run ]] && dry=1
  mkdir -p "$cd_state"

  log() { printf '%s auto-cd: %s\n' "$(date +%F\ %T)" "$*" >&2; }
  run() { if ((dry)); then log "dry-run: $*"; else "$@"; fi; }

  exec {lock_fd}>"$cd_state/auto-cd.lock"
  case $cmd in
    sync) flock -n "$lock_fd" || { log "another run is active; next tick"; return 0; } ;;
    image) flock -w 900 "$lock_fd" || { log "sync still running after 15 minutes; next slot"; return 0; } ;;
    *) sed -n '2,15p' "${BASH_SOURCE[0]}" >&2; return 2 ;;
  esac
  "${cmd}_job"
}

# ---- sync ---------------------------------------------------------------------------------------------------------------------

# ci_verdict SHA: ok | red | wait (no run yet, still running, or GitHub unreachable: try again next tick)
ci_verdict() {
  local rows
  [[ ${AISIS_CD_REQUIRE_CI:-1} == 1 ]] || { echo ok; return; }
  rows=$(gh run list --repo "$repo" --branch main --commit "$1" --workflow ci.yml --json status,conclusion \
    --jq '.[] | .status + ":" + .conclusion' 2>/dev/null) || { echo wait; return; }
  if grep -qx 'completed:success' <<<"$rows"; then echo ok
  elif [[ -n $rows ]] && ! grep -qv '^completed:' <<<"$rows"; then echo red
  else echo wait; fi
}

add_unit() { printf '%s\n%s\n' "$1" "$2" | sed '/^$/d' | sort -u; }

# fast_act_sync: make ~/.config/aisis/fast-act.env what the DEPLOYED checkout says, or shadow while the rollback flag exists or the
# committed settings are gone (a reverted change must not leave the tier acting). Returns 0 when the file changed (the adapter must
# restart; adapter-restart-pending stays until that restart succeeds), 1 when it already was right. Needs no network, CI or fetch: the rollback flag works whatever else is stuck.
fast_act_sync() {
  local settings=$deploy_dir/services/yandex-station/fast-act.settings want installed=$conf_dir/fast-act.env
  want=$(mktemp "$cd_state/fast-act.XXXXXX")
  if [[ -e $conf_dir/fast-act.off ]]; then printf 'AISIS_FAST_TIER=off\nAISIS_FAST_ACT=\n' >"$want"
  elif [[ ! -f $settings ]]; then printf 'AISIS_FAST_TIER=shadow\nAISIS_FAST_ACT=\n' >"$want"
  else cat "$settings" >"$want"; fi
  # Nothing installed and nothing committed: the tier simply follows fast-tier.env.
  if cmp -s "$want" "$installed" || [[ ! -f $installed && ! -f $settings ]]; then rm -f "$want"; return 1; fi
  if ((dry)); then log "dry-run: would install fast-act.env:$(tr '\n' ' ' <"$want")"; rm -f "$want"; return 1; fi
  if install -m 600 "$want" "$installed.new" && mv -f "$installed.new" "$installed"; then rm -f "$want"; else
    rm -f "$want" "$installed.new"; log "cannot write $installed"; return 1
  fi
  touch "$cd_state/adapter-restart-pending"   # cleared only by a successful adapter restart, so a deferred one is retried
  log "fast-act.env now:$(tr '\n' ' ' <"$installed")"
}

sync_primary() {   # sync_primary SHA: only the commit whose CI was verified
  local branch target=$1
  [[ -d $primary_dir/.git ]] || return 0
  branch=$(git -C "$primary_dir" symbolic-ref --short -q HEAD || true)
  git -C "$primary_dir" fetch -q origin main 2>/dev/null || true   # same repository as the deploy checkout in production; a no-op there
  [[ $branch == main ]] || { log "primary checkout is on '${branch:-detached}', not main: left alone"; return 0; }
  git -C "$primary_dir" merge --ff-only -q "$target" 2>/dev/null && return 0
  git -C "$primary_dir" merge-base --is-ancestor "$target" HEAD && return 0
  # Only a checkout that is a strict ancestor of origin/main can be fast-forwarded: with local commits on main nothing is stashed for nothing.
  git -C "$primary_dir" merge-base --is-ancestor HEAD "$target" || { log "primary checkout has local commits on main: left alone"; return 0; }
  if [[ -n $(git -C "$primary_dir" status --porcelain --untracked-files=no) ]]; then
    git -C "$primary_dir" stash push -q -m "auto-cd $(date +%FT%T): uncommitted edits in the primary checkout" \
      && log "primary checkout had uncommitted edits: saved as the newest git stash"
  fi
  git -C "$primary_dir" merge --ff-only -q "$target" || log "primary checkout cannot fast-forward: left alone"
}

# install_units CHECKOUT: copy the units and drop-ins of CHECKOUT into ~/.config/systemd/user (never starts a unit), then run the timers.
install_units() {
  local out
  out=$("$1/scripts/install-systemd-units.sh" --no-start 2>&1) || { installer_failed=1; log "install-systemd-units.sh failed: $out"; }
  # One owner of the primary checkout: the retired ungated timer of an earlier install is stopped and removed.
  systemctl --user disable --now aisis-main-sync.timer >/dev/null 2>&1 || true
  rm -f "$HOME/.config/systemd/user/aisis-main-sync.timer"
  systemctl --user enable --now aisis-auto-cd.timer aisis-auto-quasar.timer >/dev/null 2>&1 || log "cannot start the aisis-auto-* timers"
}

sync_job() {
  local target head deployed verdict failed changed units="" tmp
  installer_needed=0 installer_failed=0   # globals: install_units and the rollback in restart_units use them
  if [[ -s $cd_state/held-units ]] && ! ((dry)) && ! runtime_held adapter; then
    local held
    : >"$cd_state/held-units.next"
    for held in $(sort -u "$cd_state/held-units"); do
      [[ $(systemctl --user is-active "$(service_of "$held")" 2>/dev/null || true) == active ]] || continue
      "$here/deploy.sh" unit "$held" || { log "$held not restarted yet; retried next tick"; printf '%s\n' "$held" >>"$cd_state/held-units.next"; }
    done
    if [[ -s $cd_state/held-units.next ]]; then mv -f "$cd_state/held-units.next" "$cd_state/held-units"; else rm -f "$cd_state/held-units" "$cd_state/held-units.next"; fi
  fi
  fast_act_sync || true
  if [[ -e $cd_state/adapter-restart-pending ]] && ((dry)); then log "dry-run: would restart the adapter for fast-act.env"
  elif [[ -e $cd_state/adapter-restart-pending ]]; then
    if runtime_held adapter; then
      log "adapter held: the adapter token is not on the speaker yet; fast-act.env is read at its next restart"
      printf '%s\n' adapter >>"$cd_state/held-units"; rm -f "$cd_state/adapter-restart-pending"
    elif [[ $(systemctl --user is-active aisis-station-adapter.service 2>/dev/null || true) != active ]]; then
      log "adapter is not running: it picks up fast-act.env when it is started"; rm -f "$cd_state/adapter-restart-pending"
    elif "$here/deploy.sh" unit adapter; then rm -f "$cd_state/adapter-restart-pending"; else log "adapter restart for fast-act.env deferred or failed; retried next tick"; fi
  fi
  git -C "$deploy_dir" fetch -q origin main 2>/dev/null || { log "fetch failed; next tick"; return 0; }
  target=$(git -C "$deploy_dir" rev-parse origin/main) || return 1
  head=$(git -C "$deploy_dir" rev-parse HEAD) || return 1
  [[ -z $(git -C "$deploy_dir" status --porcelain --untracked-files=no) ]] || { log "deploy checkout $deploy_dir has uncommitted changes; refusing to touch it"; return 1; }
  deployed=$(cat "$cd_state/deployed-sha" 2>/dev/null || true)
  # First run (nothing recorded): what the checkout holds is what the previous, manual rollouts deployed.
  [[ -n $deployed ]] || { deployed=$head; ((dry)) || printf '%s\n' "$deployed" >"$cd_state/deployed-sha"; }
  failed=$(cat "$cd_state/failed-sha" 2>/dev/null || true)
  [[ $failed != "$target" ]] || { log "$target failed to deploy earlier and was rolled back; waiting for a newer main"; return 0; }
  if [[ $deployed == "$target" && $head == "$target" && -f $HOME/.config/systemd/user/aisis-auto-cd.timer ]]; then
    ((dry)) || sync_primary "$target"
    log "up to date at ${target:0:9}"; return 0
  fi

  changed=$(git -C "$deploy_dir" diff --name-only "$deployed" "$target") || return 1
  tmp=$(mktemp -d)
  git -C "$deploy_dir" archive "$target" services/yandex-station | tar -x -C "$tmp" || { rm -rf "$tmp"; return 1; }
  units=$(printf '%s\n' "$changed" | python3 "$here/cd_plan.py" "$tmp") || { rm -rf "$tmp"; return 1; }
  rm -rf "$tmp"
  grep -q '^services/[^/]*/systemd/' <<<"$changed" && installer_needed=1
  [[ -f $HOME/.config/systemd/user/aisis-auto-cd.timer ]] || installer_needed=1
  if [[ -z $units && $installer_needed == 0 && $deployed == "$target" ]]; then log "nothing to deploy at ${target:0:9}"; return 0; fi

  verdict=$(ci_verdict "$target")
  case $verdict in
    ok) ;;
    red) log "CI of ${target:0:9} is red: not deployed"; return 0 ;;
    *) log "CI of ${target:0:9} has no verdict yet: next tick"; return 0 ;;
  esac
  # An operator's marker holds everything; a leftover of a killed deploy (deploy.sh's own v1 owner token) is reclaimed by deploy.sh itself.
  if [[ -e $state_dir/maintenance ]] && ! grep -qE '^aisis-deployment-lock-v1:[0-9]+:\.maintenance\.[a-zA-Z0-9]+$' "$state_dir/maintenance"; then
    log "an operator maintenance marker is set: nothing is moved until it is gone"; return 0
  fi
  ((dry)) || sync_primary "$target"   # only green main reaches the primary checkout: timers and ha-cli run code from it
  log "deploying ${target:0:9} (deployed ${deployed:0:9}); changed files: $(wc -l <<<"$changed"); units: $(tr '\n' ' ' <<<"$units")"

  if ((dry)); then
    log "dry-run: would fast-forward $deploy_dir under maintenance.lock, run install-systemd-units.sh=$installer_needed, restart: ${units:-nothing}"
    return 0
  fi
  # -o: git's own children (an automatic gc) must not inherit and keep maintenance.lock.
  flock -o -w 120 "$state_dir/maintenance.lock" git -C "$deploy_dir" merge --ff-only -q "$target" \
    || { log "cannot fast-forward $deploy_dir (diverged, or a deployment holds maintenance.lock)"; return 1; }

  if [[ $installer_needed == 1 ]]; then
    install_units "$deploy_dir"
  fi
  fast_act_sync && units=$(add_unit "$units" adapter)

  restart_units "$deployed" "$target" "$units"
}

# runtime_held UNIT: adapter and stt enforce AISIS_ADAPTER_TOKEN from runtime.env the moment they restart, but the speaker container
# sends it only after a blue/green deploy recreated it. While a token is configured that the running speaker does not carry yet, those
# units are not restarted (scripts/aisis_secrets.py token_reaches_speaker); they stay on the pending list and follow once it does.
runtime_held() {
  case $1 in adapter|stt) ;; *) return 1 ;; esac   # pm authenticates with its own AISIS_PM_TOKEN
  local secrets=$primary_dir/scripts/aisis_secrets.py
  [[ -f $secrets ]] || return 1
  python3 - "$secrets" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("aisis_secrets", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
directory = mod.config_dir()
token = mod.read_value(mod.read_env(directory / mod.RUNTIME[0]), "AISIS_ADAPTER_TOKEN")
sys.exit(1 if (not token or mod.token_reaches_speaker(directory)) else 0)   # exit 0 = hold
PY
}

service_of() {
  case $1 in
    adapter|stt|pm|lan-proxy) echo "aisis-station-$1.service" ;;
    *) echo "aisis-$1.service" ;;
  esac
}

restart_units() {
  local deployed=$1 target=$2 units=$3 unit failed_unit done_units="" out status
  out=$(mktemp "$cd_state/restart.XXXXXX")
  for unit in dashboard clipfeed pm lan-proxy stt adapter failover; do
    grep -qx "$unit" <<<"$units" || continue
    # A service that is not running on this host (an operator pause, a bridge whose browser is gone) is neither started nor allowed to
    # fail the deployment of the others.
    if [[ $(systemctl --user is-active "$(service_of "$unit")" 2>/dev/null || true) != active ]]; then log "$unit is not running: not restarted"; continue; fi
    if runtime_held "$unit"; then
      log "$unit held: the adapter token is not on the speaker yet (restarts after the next quasar deploy)"
      grep -qx "$unit" "$cd_state/held-units" 2>/dev/null || printf '%s\n' "$unit" >>"$cd_state/held-units"
      [[ $unit != adapter ]] || rm -f "$cd_state/adapter-restart-pending"
      continue
    fi
    if "$here/deploy.sh" unit "$unit" 2>"$out"; then status=0; else status=$?; fi
    cat "$out" >&2
    if ((status == 0)); then done_units+="$unit "; [[ $unit != adapter ]] || rm -f "$cd_state/adapter-restart-pending"; continue; fi
    if grep -q 'another deployment holds the process lock\|unrecognized maintenance owner' "$out"; then
      log "maintenance is held by another operation; the remaining restarts wait for the next tick"; rm -f "$out"; return 0
    fi
    failed_unit=$unit
    log "ABORT: $failed_unit did not come up on ${target:0:9}; putting the deploy checkout back to ${deployed:0:9}"
    printf '%s\n' "$target" >"$cd_state/failed-sha"
    # --keep: refuses rather than overwrite a local edit (the checkout was verified clean above).
    git -C "$deploy_dir" update-index -q --refresh || true
    flock -o -w 120 "$state_dir/maintenance.lock" git -C "$deploy_dir" reset -q --keep "$deployed" || log "moving $deploy_dir back failed: recover by hand"
    [[ $installer_needed != 1 ]] || install_units "$deploy_dir"   # the previous unit files come back with the previous checkout
    fast_act_sync || true
    for unit in $done_units $failed_unit; do "$here/deploy.sh" unit "$unit" || log "$unit still down on the old code"; done
    rm -f "$out"; return 1
  done
  rm -f "$out"
  if ((installer_failed)); then log "restarted ${done_units:-none} on ${target:0:9}; the unit files failed to install, so the same commit is tried again next tick"; return 0; fi
  printf '%s\n' "$target" >"$cd_state/deployed-sha"
  rm -f "$cd_state/failed-sha"
  log "deployed ${target:0:9}; restarted: ${done_units:-none}"
}

# ---- image --------------------------------------------------------------------------------------------------------------------

in_night_window() {
  local now=${AISIS_CD_NOW:-$(date +%H:%M)} minutes
  [[ $now =~ ^([0-9]{2}):([0-9]{2})$ ]] || return 1
  minutes=$((10#${BASH_REMATCH[1]} * 60 + 10#${BASH_REMATCH[2]}))
  ((minutes >= 60 && minutes < 330))
}

image_job() {
  local pending=${AISIS_QUASAR_PENDING:-$HOME/.local/share/aisis/release-quasar-ci/pending.env}
  local image receipt commit key night checkout active active_img current status
  [[ -f $pending ]] || { log "no pending quasar image"; return 0; }
  image=$(sed -n 's/^IMAGE=//p' "$pending" | head -1)
  receipt=$(sed -n 's/^RECEIPT=//p' "$pending" | head -1)
  [[ $image =~ ^sha256:[0-9a-f]{64}$ && -f $receipt ]] || { log "pending file $pending needs IMAGE=sha256:<64 hex> and an existing RECEIPT=file"; return 1; }
  key=${image#sha256:}; key=${key:0:12}
  [[ ! -e $cd_state/quasar-done-$key ]] || { log "image $key already deployed"; return 0; }
  in_night_window || { log "outside the night window 01:00-05:30: the audio-facing quasar is not touched"; return 0; }
  night=$(date +%F)
  [[ ! -e $cd_state/quasar-attempt-$key-$night ]] || { log "image $key was tried tonight and rolled back; next night"; return 0; }
  if ! docker image inspect "$image" >/dev/null 2>&1; then log "image $key is not on this host: nothing to deploy"; return 1; fi
  active=$(python3 "$here/bgctl.py" get prod active) || { log "cannot read the active color"; return 1; }
  active_img=$(python3 "$here/bgctl.py" get prod "IMG_$(tr '[:lower:]' '[:upper:]' <<<"$active")")
  current=$(docker image inspect --format '{{.Id}}' "$active_img" 2>/dev/null || true)
  if [[ $current == "$image" ]]; then
    log "image $key is already the active one"; ((dry)) || touch "$cd_state/quasar-done-$key"; return 0
  fi
  commit=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["actions"]["aisis_commit"])' "$receipt" 2>/dev/null) \
    || { log "no actions.aisis_commit in the receipt (only the GitHub Actions receipt is picked up automatically)"; return 1; }
  [[ $commit =~ ^[0-9a-f]{40}$ ]] || { log "receipt commit is not a full sha"; return 1; }
  checkout=$HOME/.local/share/aisis/release-checkouts/${commit:0:12}
  if ((dry)); then
    log "dry-run: would deploy $key from a clean checkout of ${commit:0:9} at $checkout: deploy.sh deploy --image $image --corpus-receipt $receipt"
    return 0
  fi
  git -C "$deploy_dir" fetch -q origin main || { log "fetch failed; next slot"; return 1; }
  # Only merged code deploys: the receipt's commit must be on main, and the release checkout is made fresh every time.
  git -C "$deploy_dir" merge-base --is-ancestor "$commit" origin/main || { log "receipt commit ${commit:0:9} is not on origin/main: not deployed"; return 1; }
  git -C "$deploy_dir" worktree remove --force "$checkout" 2>/dev/null || true
  rm -rf "$checkout"; git -C "$deploy_dir" worktree prune
  mkdir -p "$(dirname "$checkout")"
  git -C "$deploy_dir" worktree add -q --detach "$checkout" "$commit" || { log "cannot check out $commit"; return 1; }
  touch "$cd_state/quasar-attempt-$key-$night"
  log "deploying quasar image $key from ${commit:0:9}"
  # The new container must carry the adapter token; the units that enforce it restart only after the flip (activate below).
  [[ ! -f $primary_dir/scripts/aisis_secrets.py ]] || python3 "$primary_dir/scripts/aisis_secrets.py" --no-restart init >/dev/null || log "aisis_secrets.py init failed"
  if "$checkout/services/yandex-station/bluegreen/deploy.sh" deploy --image "$image" --corpus-receipt "$receipt"; then status=0; else status=$?; fi
  if ((status == 0)); then
    touch "$cd_state/quasar-done-$key"; log "quasar image $key is live"
    # The adapter/stt/pm restart that goes with a new adapter token, when the active quasar now carries it (exit 3: not yet, harmless).
    [[ ! -f $primary_dir/scripts/aisis_secrets.py ]] || python3 "$primary_dir/scripts/aisis_secrets.py" activate || true
  else
    # deploy.sh is the rollback: it never touches the active color before the candidate passed stage and idle-color checks, and it flips back
    # itself when the switch smoke or the speaker's reconnect fails. A second, blind `rollback` here could switch onto the rejected image.
    log "quasar deploy of $key failed (exit $status); deploy.sh left or restored the previously active color ($(python3 "$here/bgctl.py" get prod active || echo unknown))"
  fi
  git -C "$deploy_dir" worktree remove --force "$checkout" 2>/dev/null || true
  return "$status"
}

main "$@"; exit $?
