# AlphaGenome BYOK integration contract

The frontend supports BYOK, but the current cache-only VPS setup does **not** support user API keys. Its [Nginx configuration](nginx-loopback.conf) strips the `X-AlphaGenome-Key` header before forwarding requests to Python. Keep it in cache-only mode until the backend and proxy chain satisfy and pass the checks below. The Python backend has no live prediction path.

## API

- `GET /api/status` advertises `live_available: true` and either `live_mode: "byok"` or `byok_enabled: true` only when the entire HTTPS deployment supports this contract. `live_available: true` by itself does not enable BYOK. An explicit `live_available: false` in a cache-miss response suppresses the live action for that query.
- A normal `POST /api/query` uses `allow_live: false` and `async_mode: false`. Cached hits, miss previews, suggestions, locus lookup, and status never need a key. The frontend obtains a miss preview before a manual or automatic live request. URL opens and browser history loads are always cache-only.
- A confirmed miss uses same-origin HTTPS `POST /api/query` with `allow_live: true`, `async_mode: false`, and header `X-AlphaGenome-Key`. The key is never in the JSON body or the URL. The browser will not follow redirects on this request. Recheck the cache on the server before making any upstream call.
- Live responses are synchronous: return the usual `{"status":"ok", ...}` result or a credential-free HTTP error. Do not return queued jobs or put the credential on a background job that outlives the request. Verify proxy timeouts before advertising availability; a timed-out request must not leave detached work holding the key.
- The browser keeps the key only in page memory, not in Web Storage or cookies. Clear stops reuse in subsequent requests, but does not revoke the key at Google or recall an already-sent request.

## Before enabling live traffic

1. Require the key on the live branch; never fall back to a shared server key. Use it only for the request and do not retain it in any client pool, job history, traces, exception details, database, disk, RPC memo, or cache key/metadata. Never echo it in responses. Do not coalesce live work across credentials.
2. Verify that Vercel, Cloudflare, the tunnel, Nginx, and the app pass the header to the intended backend without logging, capturing, or persisting it. Disable header capture in observability and error reporting. Use `Cache-Control: no-store` on API responses and bypass shared proxy caching for key-bearing requests.
3. Using a synthetic sentinel and mocked upstream, check cache hit, missing-key refusal, successful live query, rejected key, upstream failure, timeout/cancellation, and redirects. Verify that the sentinel is absent from logs, traces, job state, and persisted files. Confirm the public cache-only paths never receive it.
4. Review storage and publication rules for **results separately from key handling**. Only after verifying the no-retention policy in the deployed code and infrastructure should the status endpoint advertise BYOK and the UI's conditional no-storage notice apply.

## Local mock checkpoint (not an enable switch)

The local HTTP test harness injects a synchronous mock into `make_handler`. Only that handler advertises `byok_mock: true`, which makes the frontend manual-only. Both sides reject keys outside the `synthetic-byok-` test format. The normal Docker entry point installs no mock, and the production proxy still strips the header. There are no SDK calls, queued jobs, or writes of mock results.

Run the checks in [tests/README.md](../tests/README.md#local-byok-mock). They verify mock failures and emitted responses/logs, not real upstream deadlines, aborted-client cancellation, VPS, or provider key handling. Production capability flags must remain off until those checks pass in a separate HTTPS staging deployment.
