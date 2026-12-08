#!/usr/bin/env bash
# Create an immutable runtime bundle from tracked Git blobs, not working-tree files.
set -euo pipefail
umask 077
if [[ $# -ne 2 ]]; then
  printf 'Usage: %s <git revision> <pinned Docker image ID>\n' "$0" >&2
  exit 2
fi
repo="$(cd -- "$(dirname -- "$0")/../.." && pwd -P)"
state="${EPIGENOME_LENS_BYOK_STATE:-$HOME/.local/state/epigenome-lens/byok}"
ref=$(git -C "$repo" rev-parse --verify --end-of-options "$1^{commit}")
image=$2
[[ $image =~ ^sha256:[a-f0-9]{64}$ ]]
test "$(docker image inspect "$image" --format '{{.Id}}')" = "$image"
[[ $state = /* && ! -L $state && ! -L $state/runtime ]]
install -d -m 0700 "$state" "$state/runtime"
target="$state/runtime/$ref"
inputs=(
  deploy/byok_live_origin.py
  deploy/byok_admission.py
  deploy/nginx-byok-live.conf
  deploy/epigenome-lens-byok-live.service
  deploy/epigenome-lens-byok-worker.service
  deploy/epigenome-lens-byok-health.service
  deploy/epigenome-lens-byok-health.timer
  deploy/byok_ops/run-worker.sh
  deploy/byok_ops/public-beta.sh
  deploy/byok_ops/verify-public.py
  deploy/byok_ops/health-check.sh
  deploy/byok_ops/slack-alert.py
)
if [[ -e $target || -L $target ]]; then
  test -d "$target" && test ! -L "$target"
  test "$(<"$target/image.id")" = "$image"
  (cd "$target" && sha256sum --status -c SHA256SUMS)
  for path in "${inputs[@]}"; do git -C "$repo" show "$ref:$path" | cmp -s - "$target/${path##*/}"; done
  printf '%s\n' "$target"
  exit 0
fi
stage=$(mktemp -d "$state/runtime/.prepare.XXXXXXXX")
cleanup() { if [[ -d $stage ]]; then chmod u+w "$stage"; rm -r -- "$stage"; fi; }
trap cleanup EXIT
for path in "${inputs[@]}"; do git -C "$repo" show "$ref:$path" > "$stage/${path##*/}"; done
printf '%s\n' "$image" > "$stage/image.id"
# The stage contains only the listed Git blobs and the pinned image ID.
files=()
for path in "${inputs[@]}"; do files+=("${path##*/}"); done
(cd "$stage" && sha256sum "${files[@]}" image.id > SHA256SUMS)
chmod 0400 "$stage/"*
chmod 0500 "$stage" "$stage/"{run-worker.sh,public-beta.sh,health-check.sh}
# Fail rather than replace an existing version, including during a competing prepare.
mv -T --no-clobber -- "$stage" "$target"
test ! -e "$stage"
printf '%s\n' "$target"
