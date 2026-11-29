#!/usr/bin/env bash
# Start a pinned BYOK worker without reading source files from a checkout.
set -euo pipefail
umask 077
args=(-d)
if [[ ${1:-} = --foreground && $# -eq 1 ]]; then args=(); elif [[ $# -ne 0 ]]; then
  printf 'Usage: %s [--foreground]\n' "$0" >&2
  exit 2
fi
state="${EPIGENOME_LENS_BYOK_STATE:-$HOME/.local/state/epigenome-lens/byok}"
name=epigenome-lens-byok-release
read -r repo < "$state/repo.path"
read -r ref < "$state/runtime.commit"
[[ $repo = /* && $ref =~ ^[a-f0-9]{40}$ ]]
runtime="$state/runtime/$ref"
read -r image < "$runtime/image.id"
[[ $image =~ ^sha256:[a-f0-9]{64}$ ]]
(cd "$runtime" && sha256sum --status -c SHA256SUMS)
for dir in "$repo/data" "$repo/cache" "$state/control" "$state/receipts"; do test -d "$dir"; done
test -s "$state/signing-key"
if docker inspect --type container "$name" >/dev/null 2>&1; then
  printf 'Worker container already exists; refuse to replace it.\n' >&2
  exit 1
fi
exec docker run "${args[@]}" --rm --name "$name" --init --network host --read-only --cap-drop=ALL --security-opt=no-new-privileges \
  --ulimit core=0 --pids-limit=128 --user "$(id -u):$(id -g)" --tmpfs /tmp:rw,nosuid,nodev,size=96m -e HOME=/tmp -e PYTHONPATH=/app \
  --label "org.opencontainers.image.revision=$ref" \
  -v "$repo/data:/app/data:ro" -v "$repo/cache:/cache:ro" \
  -v "$runtime/byok_live_origin.py:/release/byok_live_origin.py:ro" -v "$runtime/byok_admission.py:/release/byok_admission.py:ro" \
  -v "$state/control:/byok-state:ro" -v "$state/receipts:/byok-receipts:rw" -v "$state/signing-key:/byok-signing-key:ro" \
  "$image" python -B /release/byok_live_origin.py
