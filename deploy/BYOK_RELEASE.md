# BYOK release candidate — one protected canary, disabled by default

This release keeps the production cache independent. It adds `/api/byok/status` and `POST /api/byok/live` on the canonical Vercel site, `https://epigenome-lens.cc`; both require a valid canary code. The public UI and the old Vercel alias stay cache-only. Existing `/api/status`, `/api/suggest`, and `/api/query` continue to rewrite to `cache.epigenome-lens.cc` without a key. The separate `/byok-canary.html` page has no key field until a keyless readiness check succeeds. The [reuse audit](BYOK_RELEASE_REUSE.md) maps active implementation to the local archive.

## Separate operator controls

- The Vercel function is disabled unless `BYOK_LIVE_ENABLED=1`, `VERCEL_ENV=production`, `VERCEL_GIT_COMMIT_REF=main`, and the request uses the exact canonical HTTPS origin. Even then, both endpoints require the temporary canary access code, and the gateway accepts only the fixed K562 `chr7:117587806 G>C` example (verified as a REF-valid cache miss before deployment). Do not set the enable flag when entering credentials. The candidate is incapable of serving real BYOK on Preview or offering it anonymously.
- The worker on loopback `18889`, behind Nginx `18888`, is disarmed unless its read-only control directory contains `ARMED` with a valid Unix expiration timestamp at most 30 minutes in the future and the existing `data/runtime/alphagenome-v2.STOP` is absent. Removing `ARMED` or reaching its deadline stops admissions and cancels ongoing provider work. Mount the directory, not a bind mount of the individual file. A separate writable `/byok-receipts` mount holds one empty, exclusive `spent` marker so a restart cannot permit a second attempt. It never holds keys, addresses, input, or results. Configure a timed Tunnel rollback in addition to the worker lease. Keep the Cloudflare `api` route on the verified Mock port `18886` until a cutover is scheduled.
- The worker reuses `QueryEngine` with the same read-only data and `/cache` mounts as production. It revalidates REF, checks the cache first, and calls the existing `make_live_provider` without a memo root. No key file, synchronous provider retries, queue, or newly stored result. Admission admits at most two requests in flight, three starts per network group and twelve overall per rolling minute; no raw IP or key is retained in admission state. This is a single-worker budget and resets on restart. The front door should also throttle `POST /api/byok/live` in **Vercel → Project → Firewall**; do not throttle the cache methods with the live rule.
- Cloudflare Access must still protect the entire `api.epigenome-lens.cc` host with Tunnel JWT validation and a dedicated production Service Auth token. Signed requests include a short validity window and one-use random nonce; the live origin never uses browser cookies or caller-supplied forwarding headers. No BYOK key, token, signed envelope, or request/response contents may be recorded by gateway logs, traces, or drains. Require no-store at both layers and no redirects or proxy retries.

## Production-only credentials (store without enabling)

| Vercel variable | Source |
| --- | --- |
| `BYOK_LIVE_CF_CLIENT_ID` | Fresh production-only Service Auth token Client ID for `api.epigenome-lens.cc` |
| `BYOK_LIVE_CF_CLIENT_SECRET` | Same token's Client Secret |
| `BYOK_LIVE_SIGNING_KEY` | Private VPS `~/.local/state/epigenome-lens-byok-release/signing-key`; same key in the worker |
| `BYOK_LIVE_NETWORK_KEY` | Distinct private VPS `~/.local/state/epigenome-lens-byok-release/network-key`; only the Vercel function needs it |
| `BYOK_CANARY_CODE_SHA256` | Private VPS `~/.local/state/epigenome-lens-byok-release/canary-code.sha256`, not the browser access code |

Set only on Production (not Preview), use Secret, copy the 64 lowercase hex characters without the trailing newline, and do not share the values. The existing rehearsal Access token/signing key are not production credentials. Do not set `BYOK_LIVE_ENABLED` or create `ARMED` until the protected one-attempt canary window is explicitly scheduled. The tester enters the separate `canary-code` only in the readiness form; it is never logged or sent upstream. No anonymous live enable switch exists in this release. Do not claim the user BYOK policy was independently verified if only the project owner's assumption is available.

## Test and rollback

Run `node --test tests/byok.test.cjs tests/byok-live-gateway.test.mjs` and `python -m unittest discover -s tests -p 'test_byok_live_origin.py'` (latter needs backend dependencies). The origin test uses an injected provider and can run in a network-disabled container. Verify `/api/byok/status` false and `/api/byok/live` closed with the linked services still disarmed. On rollback remove `ARMED`, unset the Vercel flag, and confirm cache-only search and both example graphs on both frontend aliases. Restoring the Mock Tunnel port also removes any route to the real worker. Keep the cache hostname and rewrite unchanged.
