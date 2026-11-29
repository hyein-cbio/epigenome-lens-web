# Public BYOK release candidate — disabled by default

This branch keeps the production cache independent. It adds `/api/byok/status` and `POST /api/byok/live` on the canonical Vercel site, `https://epigenome-lens.cc`; the old Vercel alias keeps cache-only behavior. Existing `/api/status`, `/api/suggest`, and `/api/query` continue to rewrite to `cache.epigenome-lens.cc` without a key. The web UI uses the existing cache-miss confirmation and renderer. The [reuse audit](BYOK_RELEASE_REUSE.md) maps active implementation to the local archive.

## Separate operator controls

- The Vercel function is disabled unless `BYOK_LIVE_ENABLED=1`, `VERCEL_ENV=production`, `VERCEL_GIT_COMMIT_REF=main`, and the request uses the exact canonical HTTPS origin. Do not set the enable flag when entering credentials. The candidate branch is incapable of forwarding an AlphaGenome key on Vercel Preview.
- The live worker on loopback `18889`, behind a separate Nginx listener `18888`, is disarmed unless its read-only control directory contains `ARMED` and the existing `data/runtime/alphagenome-v2.STOP` is absent. Removing `ARMED` immediately stops admissions and makes ongoing provider calls observe a disconnect; keep the directory mounted, not a one-off bind mount of the file. For a planned canary, configure a timed rollback and a restricted test before any anonymous activation. Keep the Cloudflare `api` route on the previously verified Mock port `18886` until a cutover is explicitly scheduled.
- The worker reuses `QueryEngine` with the same read-only data and `/cache` mounts as production. It revalidates REF, checks the cache first, and calls the existing `make_live_provider` without a memo root. No key file, synchronous provider retries, queue, or newly stored result. Admission admits at most two requests in flight, three starts per network group and twelve overall per rolling minute; no raw IP or key is retained in admission state. This is a single-worker budget and resets on restart. The front door should also throttle `POST /api/byok/live` in **Vercel → Project → Firewall**; do not throttle the cache methods with the live rule.
- Cloudflare Access must still protect the entire `api.epigenome-lens.cc` host with Tunnel JWT validation and a dedicated production Service Auth token. Signed requests include a short validity window and one-use random nonce; the live origin never uses browser cookies or caller-supplied forwarding headers. No BYOK key, token, signed envelope, or request/response contents may be recorded by gateway logs, traces, or drains. Require no-store at both layers and no redirects or proxy retries.

## Production-only credentials (store without enabling)

| Vercel variable | Source |
| --- | --- |
| `BYOK_LIVE_CF_CLIENT_ID` | Fresh production-only Service Auth token Client ID for `api.epigenome-lens.cc` |
| `BYOK_LIVE_CF_CLIENT_SECRET` | Same token's Client Secret |
| `BYOK_LIVE_SIGNING_KEY` | Private VPS `~/.local/state/epigenome-lens-byok-release/signing-key`; same key in the worker |
| `BYOK_LIVE_NETWORK_KEY` | Distinct private VPS `~/.local/state/epigenome-lens-byok-release/network-key`; only the Vercel function needs it |

Set only on Production (not Preview), use Secret, copy the 64 lowercase hex characters without the trailing newline, and do not share the values. The existing rehearsal Access token/signing key are not production credentials. Do not set `BYOK_LIVE_ENABLED` or create `ARMED` until authorization, logs, kill-switch, and end-to-end canary checks are complete; do not claim the user BYOK policy was independently verified if only the project owner's assumption is available.

## Test and rollback

Run `node --test tests/byok.test.cjs tests/byok-live-gateway.test.mjs` and `python -m unittest discover -s tests -p 'test_byok_live_origin.py'` (latter needs backend dependencies). The origin test uses an injected provider and can run in a network-disabled container. Verify `/api/byok/status` false and `/api/byok/live` closed with the linked services still disarmed. On rollback remove `ARMED`, unset the Vercel flag, and confirm cache-only search and both example graphs on both frontend aliases. Restoring the Mock Tunnel port also removes any route to the real worker. Keep the cache hostname and rewrite unchanged.
