# BYOK release controls — standing public service opt-in

Use the [Production runbook](PRODUCTION_RUNBOOK.md) for the complete request path, smoke tests, and troubleshooting. This page covers installing and activating the live worker without touching the independent cache process. `/api/byok/status` and `POST /api/byok/live` run on the canonical Vercel site, `https://epigenome-lens.cc`. Public and one-attempt canary requests use separate signed scopes and activation controls. The public UI stays cache-only unless both public controls are on; the old Vercel alias is always cache-only. Existing `/api/status`, `/api/suggest`, and `/api/query` continue to rewrite to `cache.epigenome-lens.cc` without a key. The separate `/byok-canary.html` page has no key field until a keyless readiness check succeeds. The [reuse audit](BYOK_RELEASE_REUSE.md) maps active implementation to the local archive.

## Separate operator controls

- Both scopes require `VERCEL_ENV=production`, `VERCEL_GIT_COMMIT_REF=main`, and the exact canonical HTTPS origin. The protected canary additionally requires `BYOK_LIVE_ENABLED=1` and its temporary code, and accepts only the fixed K562 `chr7:117587806 G>C` example. The passed canary is now closed and its receipt remains spent. The public scope requires a **different** `BYOK_PUBLIC_ENABLED=1` and either `PUBLIC_ARMED` (temporary beta) or `PUBLIC_ENABLED` (standing service). Neither is enabled by the canary flag. Real BYOK cannot run in Preview.
- The worker on loopback `18889`, behind Nginx `18888`, is disarmed unless the requested scope has a valid gate and `data/runtime/alphagenome-v2.STOP` is absent. `ARMED` is the one-attempt canary lease; `PUBLIC_ARMED` is the public beta lease. Their Unix expiration timestamps must be at most 30 minutes in the future. Removing a gate or reaching its deadline stops admissions and cancels ongoing provider work. Mount the directory, not a bind mount of the individual file. Canary and beta leases use bounded timestamps. Standing service uses an independent `PUBLIC_ENABLED` file with the exact line `enabled-v1`; conflicts between gate files and the existing global STOP fail closed. A separate writable `/byok-receipts` mount holds one empty, exclusive `spent` marker so a restart cannot permit a second attempt. It never holds keys, addresses, input, or results. Keep the Cloudflare `api` route on `18886`. The production ingress forwards only requests with a release envelope to the `18888` live proxy; the shape check is not authentication. Cloudflare Access and the worker verify authentication independently. Remove the appropriate gate to stop live use without changing Cloudflare.
- The worker reuses `QueryEngine` with the same read-only data and `/cache` mounts as production. It revalidates REF, checks the cache first, and calls the existing `make_live_provider` without a memo root. No key file, synchronous provider retries, queue, or newly stored result. Admission admits at most two requests in flight, three starts per network group and twelve overall per rolling minute; no raw IP or key is retained in admission state. This is a single-worker budget and resets on restart. The front door should also throttle `POST /api/byok/live` in **Vercel → Project → Firewall**; do not throttle the cache methods with the live rule.
- Cloudflare Access must still protect the entire `api.epigenome-lens.cc` host with Tunnel JWT validation and a dedicated production Service Auth token. Signed requests include a short validity window and one-use random nonce; the live origin never uses browser cookies or caller-supplied forwarding headers. No BYOK key, token, signed envelope, or request/response contents may be recorded by gateway logs, traces, or drains. Require no-store at both layers and no redirects or proxy retries.

## Production-only credentials (store without enabling)

| Vercel variable | Source |
| --- | --- |
| `BYOK_LIVE_CF_CLIENT_ID` | Fresh production-only Service Auth token Client ID for `api.epigenome-lens.cc` |
| `BYOK_LIVE_CF_CLIENT_SECRET` | Same token's Client Secret |
| `BYOK_LIVE_SIGNING_KEY` | Private VPS `~/.local/state/epigenome-lens/byok/signing-key`; same key in the worker |
| `BYOK_LIVE_NETWORK_KEY` | Distinct private VPS `~/.local/state/epigenome-lens/byok/network-key`; only the Vercel function needs it |
| `BYOK_CANARY_CODE_SHA256` | Private VPS `~/.local/state/epigenome-lens/byok/canary-code.sha256`, not the browser access code |

Set only on Production (not Preview), use Secret, copy the 64 lowercase hex characters without the trailing newline, and do not share the values. The existing rehearsal Access token/signing key are not production credentials. Do not set `BYOK_LIVE_ENABLED` or create `ARMED` until the protected one-attempt canary window is explicitly scheduled. The tester can enter the separate `canary-code` on `/byok-canary.html` before enabling anything. Its authorized, keyless `GET /api/byok/status?preflight=1` must report **PASS — production Service Auth and signed origin verified; canary is closed.** The code is never logged or sent upstream. Do not claim the user BYOK policy was independently verified if only the project owner's assumption is available.

## Public deployment gate

1. In **Vercel → epigenome-lens-web → Firewall**, add a custom rule matching **Production AND POST AND Request Path equals `/api/byok/live`**. Use **Rate Limit → IP → 6 requests per 60 seconds → 429**. Do not include any cache routes. If the allocated Hobby rate-limit rule is already in use, review that rule rather than replacing established protection without approval. See [Vercel WAF limits](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting).
2. With the rule enabled, use only keyless requests to check the exact live route is throttled and cache status/search remain available. The authorized diagnostics at `/api/byok/status?preflight=public` verify the signed scope with no provider key. While the worker is closed they should report `preflight_ok: true` and `live_available: false`. `public_flag` independently reports the deployed Vercel flag and may already be `true` even while live is closed.
3. Only when an operator is ready to monitor, install the separate Production flag. For a time-bounded window use `public-beta.sh open-after-approval`. For standing service install and enable the pinned worker, live Nginx, and health timer, ensure the existing Access ingress starts at boot, and use `public-beta.sh open-service-after-approval`. The UI shows **Cache + BYOK Live** only after the protected origin confirms readiness. Limits stay at 3 provider-query starts per network group and 12 overall per minute, 2 concurrent, and at most two provider RPCs per admitted cache miss.
4. Stop live immediately by removing `PUBLIC_ENABLED` (and `PUBLIC_ARMED` if doing a beta). The worker stops new dispatch and cancels pending provider work. Use `public-beta.sh close` to verify closure and cache lookup, then unset `BYOK_PUBLIC_ENABLED` if retiring the feature. Leave `ARMED` absent and never delete the prior canary receipt to publish the service.

## Approve built-in live cell lines

The public worker recognizes the same nine presets as the browser: K562, HepG2, GM12878, H1-hESC, A549, HeLa-S3, IMR-90, MCF-7, and HCT116. The browser does not offer arbitrary conditions. The default worker remains K562-only. Before expanding it, confirm actual AG2 support and observed core histone/ATAC coverage with the provider. Run the read-only metadata check in a trusted interactive terminal using your own key; it sends no sequences or predictions and prints only per-preset counts. Do not send the key or copy it into the command line or logs.

```bash
state="$HOME/.local/state/epigenome-lens/byok"
read -r ref < "$state/runtime.commit"
read -r image < "$state/runtime/$ref/image.id"
docker run -it --rm --read-only --cap-drop=ALL --security-opt=no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,size=32m -e HOME=/tmp -e PYTHONPATH=/check \
  -v "$PWD/epigenome_lens:/check/epigenome_lens:ro" \
  -v "$PWD/deploy/byok_ops/check-preset-coverage.py:/check/check.py:ro" \
  "$image" python -B /check/check.py
```

After passing the coverage check and a protected prediction check, approve only validated presets in the private `control/LIVE_CONDITIONS` file (one CURIE per line, with K562 included). Close live before writing the file and restarting the updated worker. New Python source requires a new **BYOK** image; a Vercel or Git deployment cannot replace it. Do not rebuild or prune the independent cache because of this upgrade. The worker refuses unknown or duplicate entries, keeps the original K562-only canary route, and reports approved presets to Vercel as `ag2_reference`. The pinned verifier checks the advertised list against the file. Validate it while the live gate is closed before reopening. Removing the file and restarting the worker restores K562-only. The worker does not fill gaps with imputed tracks or tracks from a different condition.

## Source checkout and installed runtime

Edit only the `main` checkout. [`byok_ops/prepare-runtime.sh`](byok_ops/prepare-runtime.sh) copies the worker, launchers, verifier, and Nginx/systemd templates from an approved **Git commit** into `~/.local/state/epigenome-lens/byok/runtime/<commit>/`. Supply the pinned local Docker image ID separately; the copy does not rebuild the image, deploy, or alter activation controls. Runtime files are read-only and have a checksum manifest. Do not edit a runtime bundle in place.

The private BYOK directory also keeps `repo.path` (the checkout that supplies read-only `data/` and `cache/` mounts), `runtime.commit` (the installed bundle), and `production.commit` (the verified Vercel commit). A Git push does not upgrade the pinned worker image. Keep keys, status-only logs, leases, and the spent receipt in this private directory, outside the repo. The live Nginx unit uses this directory as its prefix; the Tunnel ingress has a separate `ingress/` prefix below it. The worker unit runs the pinned launcher in the foreground and supervises container restarts. The health timer runs every five minutes while scheduled, sending no AlphaGenome key; for standing service it tests readiness and the separate cache. Each readiness check has a 50-second limit plus up to five seconds to terminate. A missing or invalid runtime selector or failed checksum counts as a failed check. After two failed checks it removes the unchanged standing marker under the operator lock without touching the cache service. If the lock is busy for 20 seconds, the health unit fails and the next scheduled run checks again. The operator script bounds its network and service-manager commands while holding the lock and keeps subprocesses from inheriting it. If lock failures recur, check the lock holder; for an immediate stop, use the standing-gate removal in the [runbook](PRODUCTION_RUNBOOK.md#5-stop-or-roll-back). The worker journal records only fixed labels and status codes for authenticated public POSTs. Vercel edge requests limited before the worker must be inspected via Vercel's Firewall counts, not inferred from the worker log.

### Install or replace only the Tunnel ingress

The production templates are [`nginx-byok-ingress.conf`](nginx-byok-ingress.conf) and [`epigenome-lens-byok-origin.service`](epigenome-lens-byok-origin.service). Install the config from the reviewed revision as `~/.local/state/epigenome-lens/byok/ingress/nginx.conf` (private directory and file), and the unit as `~/.config/systemd/user/epigenome-lens-byok-origin.service`. The unit name and Cloudflare route stay unchanged. Back up the prior unit and config. Run `nginx -t -p "$HOME/.local/state/epigenome-lens/byok/ingress/" -c nginx.conf` before `systemctl --user daemon-reload` and restarting just the ingress unit. Verify signed keyless readiness and the independent cache; if verification fails, restore the known-good ingress config and unit. Never re-enable a retired Mock lane as part of a worker rollback.

### Upgrade an existing worker with the gate closed

1. Close live with the currently installed bundle and keep its files, image and unit configs for rollback. Confirm the independent cache works before stopping any BYOK process.
2. Build a new bundle only from a reviewed Git revision. Supply a locally available image ID; use the running worker image ID only when intentionally keeping its Python dependencies and package unchanged.

   ```bash
   state="$HOME/.local/state/epigenome-lens/byok"
   read -r previous < "$state/runtime.commit"
   bash "$state/runtime/$previous/public-beta.sh" close
   revision=$(git rev-parse HEAD)
   image=$(docker inspect epigenome-lens-byok-release --format '{{.Image}}')
   bundle=$(deploy/byok_ops/prepare-runtime.sh "$revision" "$image")
   ```

3. Review the unit and Nginx changes; stop only the live worker and its live Nginx before selecting the new runtime. Back up the installed `nginx.conf`, unit files, `health-check.sh`, and `runtime.commit`. Do not change the cache process or the upstream Tunnel port. The worker unit selects the bundle named by `runtime.commit`; the live Nginx unit uses the private runtime prefix and the installed `nginx.conf` there.
4. Install approved differing files from the bundle. After verifying `SHA256SUMS`, install `$bundle/health-check.sh` at `$state/health-check.sh` with mode `0500` (stage it in `$state` and rename it into place). The health unit starts this copy directly so it can close standing BYOK even if the selector cannot load a bundle. Validate Nginx with `/usr/sbin/nginx -t -p "$state/" -c nginx.conf`, update `runtime.commit` to the full bundle revision, reload the user unit manager, and start the worker and live Nginx. Confirm the closed path with `python3 -I -B "$bundle/verify-public.py" closed`. If the upgrade fails, restore the prior selector, images and installed files, including the health script and its matching unit, restart only the affected BYOK units, and recheck the independent cache before reopening.
5. A push to `main` deploys the Vercel portion independently. Update `production.commit` only after its deployment and keyless tests succeed. To request a live release, use the chosen `public-beta.sh` activation mode after the closed checks; don't create or renew gate files from a health job.

`public-beta.sh dry-run` verifies a closed operator setup. `public-beta.sh close` removes public gates and checks cache-only fallback. `run-worker.sh` refuses to replace an existing container. Packaging, switching the runtime, and opening live are separate actions.

## Test and rollback

Run `node --test tests/byok.test.cjs tests/byok-live-gateway.test.mjs` and `python -m unittest discover -s tests -p 'test_byok_live_origin.py'` (latter needs backend dependencies). The origin test uses an injected provider and can run in a network-disabled container. On Linux run `python3 -m unittest discover -s tests -p 'test_byok_health*.py'` and `python3 -m unittest discover -s tests -p 'test_byok_operator_lock.py'` to exercise health-unit failures and operator timeouts with temporary state and mocked probes. Verify `/api/byok/status` false and `/api/byok/live` closed with the linked services still disarmed. On rollback remove the relevant gate (`PUBLIC_ENABLED`, `PUBLIC_ARMED`, or `ARMED`), unset its Vercel flag, and confirm cache-only search and both example graphs on both frontend aliases. If the ingress itself is at fault, restore the last verified ingress unit and config. The Tunnel's local port stays `18886`; the retired Preview Mock lane is not required for rollback. Keep the cache hostname and rewrite unchanged.
