# Production runbook: end-to-end deployment and operation

This is the entry point for the current production architecture. Use the [API contract](BYOK_CONTRACT.md) for request and privacy details, the [BYOK release guide](BYOK_RELEASE.md) for runtime installation and activation, and the [test guide](../tests/README.md) for verification commands. A working frontend deployment does not by itself enable live lookups.

## 1. Follow the request

```text
Cache or search (no key)
Browser -> Vercel Production -> cache.epigenome-lens.cc -> Cloudflare Tunnel
        -> loopback nginx :8781 -> cache Docker API :8780

Manual live (only on epigenome-lens.cc)
Browser -> Vercel /api/byok/live -> api.epigenome-lens.cc (Access Service Auth)
        -> Cloudflare Tunnel -> loopback nginx :18886 -> live nginx :18888
        -> signed BYOK worker :18889 -> AlphaGenome 2
```

- The **canonical frontend** is `https://epigenome-lens.cc`. Vercel redirects `www.epigenome-lens.cc` to the canonical host with HTTP 308, preserving the path and query string. The Vercel alias `https://epigenome-lens-web.vercel.app` always serves cache-only, even if canonical BYOK is enabled. The apex uses the Vercel-assigned DNS record, **DNS only**; the API subdomains are proxied via Cloudflare.
- [Vercel rewrites](../vercel.json) send only `/api/status`, `/api/suggest`, and `/api/query` to the independent cache origin. It returns `X-Lens-Cache-Origin: cache.epigenome-lens.cc`; the cache Nginx strips `X-AlphaGenome-Key`. `GET /api/status` reporting `live_available: false` is **always expected** there.
- `/api/byok/status` and `/api/byok/live` are Vercel functions, **not** cache rewrites. The canonical UI advertises live only if `/api/byok/status` reports readiness. Browser history, URL opens, and preflight lookups stay keyless. The worker validates the variant and checks the local cache again before contacting AlphaGenome.
- The public worker advertises `ag2_reference` with all nine named dropdown presets; the single-attempt canary stays K562-only. The initial expansion checked provider metadata for all nine and verified a protected HepG2 prediction with seven observed tracks, two RPCs, zero retries, and no cache write. H1-hESC and HeLa-S3 have no observed ATAC tracks; no imputed or other-cell-line tracks are substituted. For condition approval and rollback, see [BYOK release controls](BYOK_RELEASE.md#approve-built-in-live-cell-lines).
- The entire `api.epigenome-lens.cc` host requires Cloudflare Access. `cloudflared` verifies the Access JWT and the app audience before forwarding. The `:18886` Nginx is installed under the private `byok/ingress/` directory and sends release-envelope requests to the live lane only. The retired Preview Mock workers are not part of production; basic Access-protected Mock staging remains separate. A signature header is not authentication by itself: the worker verifies the signed request, freshness, and one-use nonce. Keep all VPS listeners loopback-only.

## 2. Know which version is running

Run from the **`main` checkout** (`~/orca/projects/epigenome-lens-web` on the current VPS). Do not deploy by merging an old Mock Preview branch into production. The repo is the source for `web/`, `api/`, `lib/`, `epigenome_lens/`, and `deploy/`. A Git push to `main` creates a Vercel Production deployment; it does **not** build or restart a VPS container.

```sh
git status --short --branch
git rev-parse HEAD
git ls-remote origin refs/heads/main
state="$HOME/.local/state/epigenome-lens/byok"
printf 'Vercel commit: '; cat "$state/production.commit"
printf 'BYOK runtime:  '; cat "$state/runtime.commit"
systemctl --user is-active epigenome-lens-byok-origin.service \
  epigenome-lens-byok-live.service epigenome-lens-byok-worker.service
systemctl is-active cloudflared nginx docker
```

- `production.commit` records the verified Vercel revision. `runtime.commit` selects the installed read-only VPS bundle (worker and operator scripts plus pinned Docker image ID). They can differ, for example after a tests-only deployment. The image revision and the bundle revision are separate; inspect the running container's image to determine which Python package it actually uses.
- The canonical private state is `~/.local/state/epigenome-lens/byok/`. It contains selectors, status-only logs, control gates, a spent canary receipt, and secret files. Do not include it in Git, Vercel's static output, a Docker build context, a support archive, or a request dump.
- `data/` and `cache/` are host paths mounted **read-only** by both the cache process and live worker. The seven-day derived-cache policy is in source. Its effect depends on the deployed cache image, and physical pruning requires a separately installed and enabled timer. Never assume a Git push starts pruning. See [cache lifecycle setup](VPS_DEPLOYMENT.md#seven-day-derived-cache-retention).

For changes to the Python package, compare the affected Git blobs with the files in both running containers. Get the expected blob with `git rev-parse "$revision:epigenome_lens/$file"`. Read the deployed blob with `docker cp "$container_id:/app/epigenome_lens/$file" - | tar -xOf - "$file" | git hash-object --stdin` in a shell with `pipefail` enabled. Check for mounts over the package and confirm the container ID, image ID, and start time before and after the reads. Inspect the image's OCI revision separately from the BYOK container's bundle label and compare the running worker image ID with the bundle's `image.id`.

## 3. Deploy by layer, verify before opening live

| Change | Deploy action | Proof before marking done |
| --- | --- | --- |
| Web UI, Vercel functions, or rewrite | Test locally, then push the reviewed `main` commit. Check the Production deployment, not a Preview URL. | Public status, search, cache graph, and expected live readiness from the canonical hostname; cache-only alias still works. |
| Cache engine, image, or approved data mounts | Use the [cache VPS procedure](VPS_DEPLOYMENT.md); preserve the previous image, same host paths, and the cache-only command. | Loopback API, the cache hostname, and both frontends. Verify both the AG2-only example and the AG1-comparison example. |
| BYOK worker or its deployment scripts | Prepare a checksum-verified bundle from the intended Git commit and separately pin the Docker image. Switch the bundle and recheck the worker **while the live gate is closed**. See [release controls](BYOK_RELEASE.md). | Local worker and Nginx, signed keyless production preflight, and cache independence before deliberately reopening live. |
| Cloudflare or Vercel security policy | Scope to the exact hostname or API path. Protect the Access audience before introducing a route. Confirm no-store, no credential logging, and the live-only rule. | Unauthenticated direct origin denied, authorized keyless preflight succeeds, edge limit does not affect cache traffic. |

1. Run the [local synthetic checks](../tests/README.md#before-deploying-isolated-api-regression-tests) and the [keyless Production suite](../tests/README.md#after-deploying-verify-the-http-path). Use `LENS_TEST_BYOK=closed` or `ready` according to the intended state. Run the [optional edge limit check](../tests/README.md#optional-vercel-rate-limit-check) only when deliberately checking the rule, not in scheduled smoke tests.
2. From the VPS, run the pinned verifier. It sends an operator code only to the protected **keyless** diagnostic; it sends **no AlphaGenome key**. Public smoke tests do not use even the operator code.

   ```bash
   state="$HOME/.local/state/epigenome-lens/byok"
   read -r ref < "$state/runtime.commit"
   python3 -I -B "$state/runtime/$ref/verify-public.py" closed
   # Use "ready --flag on" in place of "closed" for an intended live service.
   ```

3. For a live release, confirm the dedicated Vercel Production flag, private Access app, cache bypass, scoped Firewall rule, and requested activation mode. Use the pinned release scripts, not a hand-edited container or Preview deployment. An enabled gateway flag is not sufficient: the worker gate must confirm readiness. Do not remove a spent canary receipt to open public BYOK.

**Evidence boundaries:** The protected Production canary completed a real AG2 result with two RPCs, no retry, and no result cache. A separate synthetic test observed cancellation all the way to the VPS. Public smoke tests check routing and fail-closed behavior and never dispatch provider requests; they do not establish that real inference or transport cancellation was exercised after each deployment.

### Enforce HTTPS on the public cache hostname (Cloudflare)

In the `epigenome-lens.cc` zone, confirm `cache.epigenome-lens.cc` is proxied and already serves `https://cache.epigenome-lens.cc/api/status` successfully. Scope both rules to the cache hostname; leave the apex DNS, private BYOK Access policy, and Tunnel's loopback HTTP service unchanged.

1. Open **Rules → Overview → Create rule → Redirect Rule** ([Cloudflare instructions](https://developers.cloudflare.com/rules/url-forwarding/single-redirects/create-dashboard/)). Choose **Wildcard pattern**. Set **Request URL** to `http://cache.epigenome-lens.cc/*` and **Target URL** to `https://cache.epigenome-lens.cc/${1}`. Enable **Preserve query string**. Start with **307** while testing; then switch to **308** once verified. Both preserve the method for clients that follow redirects, including cache POSTs. Clients should use HTTPS directly; a redirect cannot protect a request already sent over HTTP.
2. Under **Rules → Overview → Create rule → Response Header Transform Rule** ([Cloudflare instructions](https://developers.cloudflare.com/rules/transform/response-header-modification/create-dashboard/)), use the custom filter `(http.host eq "cache.epigenome-lens.cc" and ssl)`. Select **Set static** and set `Strict-Transport-Security` to `max-age=86400`. Increase the value after confirming HTTPS is stable. Do not enable `includeSubDomains` or `preload` for this change.
3. Verify the HTTP redirect, the HTTPS header, and the existing Vercel cache rewrite. Use the GET requests below without following redirects:

   ```sh
   curl -sS -D - -o /dev/null 'http://cache.epigenome-lens.cc/api/status?check=1'
   curl -sS -D - -o /dev/null 'https://cache.epigenome-lens.cc/api/status'
   curl -fsS 'https://epigenome-lens.cc/api/status'
   ```

   Expect 307 during testing (308 after making it permanent) with `Location: https://cache.epigenome-lens.cc/api/status?check=1`, then 200 with `Strict-Transport-Security: max-age=86400` on the cache HTTPS response. The Vercel API should still return cache-only JSON. If rolling back HSTS, first serve `max-age=0` over HTTPS; simply removing the rule does not clear existing browser policies immediately.

## 4. Observe the safe signals

```bash
systemctl --user list-timers epigenome-lens-byok-health.timer --no-pager
journalctl --user -u epigenome-lens-byok-health.service --since '1 hour ago' --no-pager
journalctl --user -u epigenome-lens-byok-worker.service --since '1 hour ago' --no-pager -o cat \
  | awk '/BYOK public: HTTP [1-5][0-9][0-9]$/ {n[$NF]++} END {for (s in n) print s, n[s]}'
```

Use safe status counts, timings, and Cloudflare Ray IDs when diagnosing. The worker counters cover only requests that reach the worker; look at Vercel **Firewall** for edge throttles. Never enable request/response dumps, credential header tracing, or body capture. The health timer checks readiness and the independent cache every five minutes while standing live service is active. Two failed checks remove the unchanged standing gate; the timer never reopens it. The health log records the failed step, HTTP status when available, and a fixed failure label. When [Slack DM is configured](BYOK_RELEASE.md#update-health-diagnostics-and-slack-dm-without-restarting-the-worker), the VPS attempts a single operator notification after it removes the gate.

| Symptom | Triage |
| --- | --- |
| `/api/status` false but `/api/byok/status` true | Normal: the former is the cache engine and never accepts live work. |
| Both false or the UI says **Cache Only** | Check the canonical host, Production flag, installed worker, health log, gate file, and shared STOP. A closed or auto-disabled gate is not a cache outage. Do not reopen automatically. |
| `401` on the live POST | Missing, malformed, or provider-rejected key. Never ask a user to share it. |
| `429` on the live POST | Edge or VPS limit, or provider capacity. Verify cache queries still succeed; do not add automatic retries. |
| `502`/`504` only on the live path | Check the signed-origin path and request deadlines. A Cloudflare `cf-mitigated: challenge` indicates an edge rule, not evidence that the provider rejected a key. |
| Cached graph fails but status works | Check the same public example at `:8780`, then `:8781`, the cache hostname, then Vercel. A loaded cohort index does not prove raw artifacts or tracks are present. |

## 5. Stop or roll back

- **Stop standing live immediately:** remove `~/.local/state/epigenome-lens/byok/control/PUBLIC_ENABLED`. If a temporary public beta is also configured, remove its `PUBLIC_ARMED` lease; do not change unrelated production hostnames. The worker stops admitting queries and cancels outstanding provider work where possible. Already completed calls cannot be undone.
- Run the pinned `public-beta.sh close` and confirm `/api/byok/status` is false while both cached example graphs still load. For a sustained disable, unset `BYOK_PUBLIC_ENABLED` and redeploy Vercel. That flag change is **not** the immediate stop mechanism on an existing deployment.
- For a bad release, restore the known-good Vercel revision and/or pinned VPS bundle for the affected layer. Keep the live gate closed through the rollback, verify cache + authenticated keyless readiness, and update the relevant revision record only after verification. Do not restore the old cache hostname or loosen Access as a shortcut.
- For suspected credential capture, close live first. Do not request a copy of the key or session. Rotate the affected operator credential at its source; users must revoke their own AlphaGenome keys with the provider. Treat platform log/export checks as independent from the app's no-retention behavior.
