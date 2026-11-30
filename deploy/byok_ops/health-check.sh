#!/usr/bin/env bash
# Check only standing public service. Never create a lease or pass an AlphaGenome key.
set -euo pipefail
umask 077
state="${EPIGENOME_LENS_BYOK_STATE:-$HOME/.local/state/epigenome-lens/byok}"
marker="$state/control/PUBLIC_ENABLED"
if [[ ! -e $marker && ! -L $marker ]]; then exit 0; fi
identity=$(stat -c '%d:%i:%y:%z' -- "$marker") || exit 1

verify() {
  local limit=$1
  shift
  # Bound the selector read, checksums and the whole multi-address probe together.
  EPIGENOME_LENS_BYOK_STATE="$state" timeout --kill-after=5s "$limit" bash -c '
    selector="$EPIGENOME_LENS_BYOK_STATE/runtime.commit"
    if ! [[ -f $selector && ! -L $selector ]] ||
       ! read -r ref < "$selector" ||
       ! [[ $ref =~ ^[a-f0-9]{40}$ ]] ||
       ! cmp -s -- "$selector" <(printf "%s\n" "$ref"); then
      printf "Standing BYOK runtime selector missing or invalid.\n" >&2
      exit 1
    fi
    if ! cd -- "$EPIGENOME_LENS_BYOK_STATE/runtime/$ref" ||
       ! grep -Eq "^[a-f0-9]{64}  verify-public[.]py$" SHA256SUMS ||
       ! sha256sum --strict --status -c SHA256SUMS; then
      printf "Standing BYOK runtime bundle missing or failed checksum validation.\n" >&2
      exit 1
    fi
    exec python3 -I -B ./verify-public.py "$@"
  ' byok-verify "$@"
}

# Worst-case configured waits are 2*(50+5)+15+20+(20+5)=170s.
# Keep them below the systemd unit's 180s deadline.
if verify 50s ready --flag on; then exit 0; fi
printf 'Standing BYOK health check failed; confirming without submitting a key.\n' >&2
sleep 15
if verify 50s ready --flag on; then exit 0; fi
exec 9>>"$state/control.lock"
if ! flock -w 20 9; then
  printf 'Standing BYOK could not acquire control.lock; the next health run will retry.\n' >&2
  exit 1
fi
if [[ $(stat -c '%d:%i:%y:%z' -- "$marker" 2>/dev/null || true) != "$identity" ]]; then
  printf 'Standing BYOK marker changed; leave the newer operator state alone.\n' >&2
  exit 0
fi
rm -f -- "$marker"
exec 9>&-
printf 'Standing BYOK disabled after two failed checks; cache controls unchanged.\n' >&2
verify 20s closed --flag any || true
exit 1
