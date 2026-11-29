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
exec 9>"$state/control.lock"
flock -w 10 9
verify() { EPIGENOME_LENS_BYOK_STATE="$state" python3 -I -B "$runtime/verify-public.py" "$@"; }

case "${1:-}" in
  close)
    rm -f -- "$marker" "$marker.next" "$service" "$service.next"
    if systemctl --user is-active --quiet "$unit.timer"; then systemctl --user stop "$unit.timer"; fi
    verify closed
    ;;
  dry-run|open-after-approval|open-service-after-approval)
    for gate in "$marker" "$service" "$state/control/ARMED"; do
      test ! -e "$gate" && test ! -L "$gate"
    done
    test -f "$state/receipts/spent" && test ! -s "$state/receipts/spent"
    test ! -e "$repo/data/runtime/alphagenome-v2.STOP"
    test "$(systemctl --user show -p LoadState --value "$unit.timer")" = not-found
    systemctl --user is-active --quiet epigenome-lens-byok-live.service
    systemctl --user is-active --quiet epigenome-lens-byok-origin.service
    test "$(docker inspect epigenome-lens-byok-release --format '{{.State.Running}} {{index .Config.Labels "org.opencontainers.image.revision"}}')" = "true $runtime_ref"
    read -r deploy_ref < "$state/production.commit"
    [[ $deploy_ref =~ ^[a-f0-9]{40}$ ]]
    test "$(git -C "$repo" ls-remote --exit-code origin refs/heads/main | cut -f1)" = "$deploy_ref"
    if [[ $1 = dry-run ]]; then
      verify closed
      exit 0
    fi
    if [[ $1 = open-service-after-approval ]]; then
      for installed in epigenome-lens-byok-worker.service epigenome-lens-byok-live.service epigenome-lens-byok-health.timer; do
        systemctl --user is-enabled --quiet "$installed"
        systemctl --user is-active --quiet "$installed"
      done
    fi
    verify closed --flag on --probe-post
    abort() {
      rc=$?
      if [[ $rc -ne 0 ]]; then
        rm -f -- "$marker" "$marker.next" "$service" "$service.next"
        systemctl --user stop "$unit.timer" >/dev/null 2>&1 || true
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
      systemd-run --user --unit="$unit" --on-active=15m --collect --quiet /usr/bin/rm -f -- "$marker"
      expires=$(date -u -d '+15 minutes' +%s)
      printf '%s\n' "$expires" > "$marker.next"
      mv -f -- "$marker.next" "$marker"
      verify ready --flag on
      systemctl --user is-active --quiet "$unit.timer"
      printf 'Public beta deadline (UTC): %s\n' "$(date -u -d "@$expires" '+%Y-%m-%d %H:%M:%S')"
    fi
    trap - EXIT
    ;;
  *) printf 'Usage: %s {dry-run|open-after-approval|open-service-after-approval|close}\n' "$0" >&2; exit 2 ;;
esac
