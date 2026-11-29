#!/usr/bin/env bash
# Check only standing public service. Never create a lease or pass an AlphaGenome key.
set -euo pipefail
umask 077
state="${EPIGENOME_LENS_BYOK_STATE:-$HOME/.local/state/epigenome-lens/byok}"
marker="$state/control/PUBLIC_ENABLED"
if [[ ! -e $marker && ! -L $marker ]]; then exit 0; fi
identity=$(stat -c '%d:%i:%y' -- "$marker") || exit 0
read -r ref < "$state/runtime.commit"
[[ $ref =~ ^[a-f0-9]{40}$ ]]
runtime="$state/runtime/$ref"
verify() {
  (cd "$runtime" && sha256sum --status -c SHA256SUMS) &&
    EPIGENOME_LENS_BYOK_STATE="$state" python3 -I -B "$runtime/verify-public.py" "$@"
}
if verify ready --flag on; then exit 0; fi
printf 'Standing BYOK health check failed; confirming without submitting a key.\n' >&2
sleep 15
if verify ready --flag on; then exit 0; fi
exec 9>"$state/control.lock"
flock -w 5 9
if [[ $(stat -c '%d:%i:%y' -- "$marker" 2>/dev/null || true) != "$identity" ]]; then
  printf 'Standing BYOK marker changed; leave the newer operator state alone.\n' >&2
  exit 0
fi
rm -f -- "$marker"
printf 'Standing BYOK disabled after two failed checks; cache controls unchanged.\n' >&2
verify closed --flag any || true
exit 1
