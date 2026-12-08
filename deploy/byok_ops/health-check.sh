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
      printf "BYOK_PROBE_FAILED step=runtime http=none reason=invalid_selector\n" >&2
      exit 1
    fi
    if ! cd -- "$EPIGENOME_LENS_BYOK_STATE/runtime/$ref" ||
       ! grep -Eq "^[a-f0-9]{64}  verify-public[.]py$" SHA256SUMS ||
       ! sha256sum --strict --status -c SHA256SUMS; then
      printf "BYOK_PROBE_FAILED step=runtime http=none reason=invalid_bundle\n" >&2
      exit 1
    fi
    tools="$EPIGENOME_LENS_BYOK_STATE/health-tools"
    # A separately installed health-only bundle lets us update diagnostics without changing the worker.
    if [[ -e $tools || -L $tools ]]; then
      if ! [[ -d $tools && ! -L $tools ]] || ! cd -- "$tools" ||
         ! grep -Eq "^[a-f0-9]{64}  verify-public[.]py$" SHA256SUMS ||
         ! sha256sum --strict --status -c SHA256SUMS; then
        printf "BYOK_PROBE_FAILED step=runtime http=none reason=invalid_health_tools\n" >&2
        exit 1
      fi
    fi
    exec python3 -I -B ./verify-public.py "$@"
  ' byok-verify "$@"
}

probe() {
  local wait=$1 output rc line diagnostic='step=verifier http=none reason=check_failed'
  local pattern='^BYOK_PROBE_FAILED (step=[a-z_]{1,24} http=(none|[1-5][0-9]{2}) reason=[a-z_]{1,32})$'
  shift
  if output=$(verify "$wait" "$@" 2>&1); then
    if [[ -n $output ]]; then printf '%s\n' "$output" >&2; fi
    return 0
  else
    rc=$?
  fi
  if [[ $rc = 124 || $rc = 137 ]]; then
    diagnostic='step=verifier http=none reason=check_timeout'
  else
    while IFS= read -r line; do
      if [[ $line =~ $pattern ]]; then diagnostic=${BASH_REMATCH[1]}; break; fi
    done <<< "$output"
  fi
  printf 'Standing BYOK check failed: %s\n' "$diagnostic" >&2
  printf '%s' "$diagnostic"
  return 1
}

notify_close() {
  [[ -d $state/slack-alerts ]] || return 0
  # One attempt after actually removing the gate. Never hold the operator lock during notification.
  EPIGENOME_LENS_BYOK_STATE="$state" timeout --kill-after=1s 8s bash -c '
    tools="$EPIGENOME_LENS_BYOK_STATE/health-tools"
    if ! [[ -d $tools && ! -L $tools ]] || ! cd -- "$tools" ||
       ! grep -Eq "^[a-f0-9]{64}  slack-alert[.]py$" SHA256SUMS ||
       ! sha256sum --strict --status -c SHA256SUMS; then
      printf "BYOK Slack alert failed: reason=invalid_health_tools\n" >&2
      exit 1
    fi
    exec python3 -I -B ./slack-alert.py auto-close "$1"
  ' byok-alert "$1"
}

# Worst-case configured waits are 2*(50+5)+15+20+(8+1)+(15+5)=174s.
# Keep them below the systemd unit's 180s deadline.
if probe 50s ready --flag on >/dev/null; then exit 0; fi
printf 'Standing BYOK health check failed; confirming without submitting a key.\n' >&2
sleep 15
if failure=$(probe 50s ready --flag on); then exit 0; fi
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
notify_close "$failure" || printf 'Standing BYOK alert was not confirmed.\n' >&2
probe 15s closed --flag any >/dev/null || true
exit 1
