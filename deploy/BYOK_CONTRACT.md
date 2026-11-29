# AlphaGenome BYOK integration contract

The frontend supports BYOK, but the current cache-only VPS setup does **not** support user API keys. Its [Nginx configuration](nginx-loopback.conf) strips the `X-AlphaGenome-Key` header before forwarding requests to Python. Keep it in cache-only mode until the backend and proxy chain satisfy and pass the checks below. The optional Python runner is not enabled by the production command or image.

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

## Restricted staging runner

The optional runner adapts the archived `epigenomic_pair.allele_sequences` and `safe_alphagenome.ConservativeClient` protocol. It supports only manual, reference-validated human GRCh38 K562 SNVs and the observed AG2 histone/ATAC tracks. It does not run AG1 or the frozen MLP. It never reads a server key file, queues work, or writes new results or memo records. A request-owned TLS channel shares a 20-second RPC deadline across the missing REF/ALT calls, with no retries and at most two concurrent live requests. The archived stop file `data/runtime/alphagenome-v2.STOP` is checked before each outbound call. If the loopback proxy closes the upstream HTTP connection, the request thread cancels a pending gRPC call and does not start the next allele. This requires the proxy to propagate the disconnect; do not infer that from the browser closing its request.

- Existing `result.v3.json` and cohort hits are read first without a key. Optionally, `--byok-read-memo PATH` reads a pre-existing, operator-approved AG2 memo (`PATH/ag2/`), checking the archived sequence/interval/model identity and checksums. Mount it read-only and only supply artifacts you are authorized to expose to staging users. A verified memo hit skips that allele's RPC. Missing entries are never created; corrupt entries fail closed.
- Build a **separate** image with `docker build --build-arg INSTALL_BYOK_SDK=1 -t epigenome-lens-api:byok-staging .`. Run the normal module with `--enable-byok`, a separate loopback port, and the usual read-only FASTA/index and cache mounts. There is no key at startup. Never add this flag to the production command. Do not publish this service without independent access control. Server `Origin` checks are not authentication.
- Before exposing even a restricted HTTPS staging route to real keys, verify header handling and cache bypass at each proxy, end-to-end timeout and client disconnect behavior, and provider terms. Keep Nginx upstream retry disabled for key-bearing POSTs and `proxy_ignore_client_abort off`. A bounded RPC is not proof that disconnects propagate immediately through an external rewrite. For the current public frontend, keep key forwarding and live capability flags disabled.

## Local mock checkpoint (not an enable switch)

The local HTTP test harness injects a synchronous mock into `make_handler`. Only that handler advertises `byok_mock: true`, which makes the frontend manual-only. Both sides reject keys outside the `synthetic-byok-` test format. The normal Docker entry point installs no mock, and the production proxy still strips the header. There are no SDK calls, queued jobs, or writes of mock results.

Run the checks in [tests/README.md](../tests/README.md#local-byok-mock). Optional tests exercise authenticated loopback Nginx HTTPS with generated credentials and real protobuf/gRPC on an isolated loopback server. These validate local key forwarding and cancellation, not a Cloudflare or Vercel disconnect path, Google provider behavior, or infrastructure key retention. Production capability flags must remain off until those checks pass in a separate protected HTTPS staging deployment.
