#!/usr/bin/env bash
# Operator-only: no activation without an explicit mode and the Production flag.
set -euo pipefail
umask 077
state="${EPIGENOME_LENS_BYOK_STATE:-$HOME/.local/state/epigenome-lens/byok}"
read -r repo < "$state/repo.path"
read -r runtime_ref < "$state/runtime.commit"
[[ $repo = /* && $runtime_ref =~ ^[a-f0-9]{40}$ ]]
runtime="$state/runtime/$runtime_ref"
(cd "$runtime" && sha256sum --status -c SHA256SUMS)
marker="$state/control/PUBLIC_ARMED"
service="$state/control/PUBLIC_ENABLED"
unit=epigenome-lens-byok-public-expire
exec 9>>"$state/control.lock"
flock -w 10 9

# Bound external calls while holding the operator lock. Children must not
# inherit fd 9: a surviving subprocess must not keep the lock after we exit.
bounded() {
  local limit=$1 rc
  shift
  if timeout --kill-after=5s "$limit" "$@" 9>&-; then return 0; else rc=$?; fi
  if [[ $rc == 124 || $rc == 137 ]]; then
    printf 'Public BYOK operator check timed out (%s).\n' "$1" >&2
  fi
  return "$rc"
}
manager() { bounded 10s systemctl --user "$@"; }
verify() { EPIGENOME_LENS_BYOK_STATE="$state" bounded 50s python3 -I -B "$runtime/verify-public.py" "$@"; }

case "${1:-}" in
  close)
    rm -f -- "$marker" "$marker.next" "$service" "$service.next"
    if manager is-active --quiet "$unit.timer"; then manager stop "$unit.timer"; fi
    verify closed
    ;;
  dry-run|open-after-approval|open-service-after-approval)
    for gate in "$marker" "$service" "$state/control/ARMED"; do
      test ! -e "$gate" && test ! -L "$gate"
    done
    test -f "$state/receipts/spent" && test ! -s "$state/receipts/spent"
    test ! -e "$repo/data/runtime/alphagenome-v2.STOP"
    timer_state=$(manager show -p LoadState --value "$unit.timer")
    test "$timer_state" = not-found
    manager is-active --quiet epigenome-lens-byok-live.service
    manager is-active --quiet epigenome-lens-byok-origin.service
    worker=$(bounded 10s docker inspect epigenome-lens-byok-release --format '{{.State.Running}} {{index .Config.Labels "org.opencontainers.image.revision"}}')
    test "$worker" = "true $runtime_ref"
    [[ -f $state/production.commit && ! -L $state/production.commit ]]
    read -r deploy_ref < "$state/production.commit"
    [[ $deploy_ref =~ ^[a-f0-9]{40}$ ]]
    remote_main=$(bounded 20s git -C "$repo" ls-remote --exit-code origin refs/heads/main)
    test "$remote_main" = "$deploy_ref"$'\trefs/heads/main'
    if [[ $1 = dry-run ]]; then
      verify closed
      exit 0
    fi
    if [[ $1 = open-service-after-approval ]]; then
      for installed in epigenome-lens-byok-worker.service epigenome-lens-byok-live.service epigenome-lens-byok-health.timer; do
        manager is-enabled --quiet "$installed"
        manager is-active --quiet "$installed"
      done
    fi
    verify closed --flag on --probe-post
    abort() {
      rc=$?
      if [[ $rc -ne 0 ]]; then
        rm -f -- "$marker" "$marker.next" "$service" "$service.next"
        manager stop "$unit.timer" >/dev/null 2>&1 || true
        printf 'Public BYOK closed after verification failure.\n' >&2
      fi
    }
    trap abort EXIT
    if [[ $1 = open-service-after-approval ]]; then
      printf 'enabled-v1\n' > "$service.next"
      mv -f -- "$service.next" "$service"
      verify ready --flag on
      printf 'Standing public BYOK verified; no beta deadline.\n'
    else
      bounded 10s systemd-run --user --unit="$unit" --on-active=15m --collect --quiet /usr/bin/rm -f -- "$marker"
      expires=$(date -u -d '+15 minutes' +%s)
      printf '%s\n' "$expires" > "$marker.next"
      mv -f -- "$marker.next" "$marker"
      verify ready --flag on
      manager is-active --quiet "$unit.timer"
      printf 'Public beta deadline (UTC): %s\n' "$(date -u -d "@$expires" '+%Y-%m-%d %H:%M:%S')"
    fi
    trap - EXIT
    ;;
  *) printf 'Usage: %s {dry-run|open-after-approval|open-service-after-approval|close}\n' "$0" >&2; exit 2 ;;
esac
