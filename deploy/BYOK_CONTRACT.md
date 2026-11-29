# Production cache and AlphaGenome BYOK API contract

The [end-to-end runbook](PRODUCTION_RUNBOOK.md) shows which service handles each request. The cache-only VPS process never receives a provider key. Production live lookup is a separate, manually invoked AG2 path exposed only on the canonical site, `https://epigenome-lens.cc`.

## Public frontend endpoints

| Method and path | Responsibility | Credential |
| --- | --- | --- |
| `GET /api/status` | Cache, reference and cohort readiness. `live_available: false` is expected even if BYOK is on. | None |
| `GET /api/suggest?q=…` | Search the available index or return locus suggestions. | None |
| `POST /api/query` | Cache hit, miss, or other keyless lookup. UI sends `allow_live: false` and `async_mode: false`. | None |
| `GET /api/byok/status` | Canonical live readiness. A disabled or unhealthy origin produces `{"live_available": false}`. | None |
| `POST /api/byok/live` | Manual, same-origin synchronous lookup. Cache and REF are checked again at the worker. | User's own `X-AlphaGenome-Key` header only |

The old Vercel alias always reports live unavailable. A ready public status includes `live_available: true`, `live_mode: "byok"`, `live_profile: "ag2_k562"`, `live_manual_only: true`, and `live_via_gateway: true`. An explicitly expanded worker instead uses `live_profile: "ag2_reference"` with `live_conditions` listing its approved preset CURIEs. `ag2_k562` remains the legacy and default K562-only profile. Readiness depends on both the Production gateway flag and its matching VPS gate. `/api/byok/status?preflight=public` is an operator-only diagnostic, not a public readiness API. Cloudflare's private host path `/api/byok/query` is **not** a browser endpoint.

### Live request shape

Send only this set of fields, with no query string. This is a format example, not an instruction to submit a fresh provider request.

```json
{
  "chrom": "chr7",
  "pos": 117587806,
  "ref": "G",
  "alt": "C",
  "condition": "EFO:0002067",
  "allow_live": true,
  "async_mode": false
}
```

The JSON is for a human GRCh38 SNV: `pos` is a positive one-based integer, the chromosome is `chr1`–`chr22`, `chrX`, or `chrY`, and `ref` and `alt` are different uppercase single bases. K562 (`EFO:0002067`) is the default; expanded live inference is restricted to dropdown presets advertised by the worker. `Custom…` is not an additional live condition. The worker validates the reference, approved condition and supported bin bounds. Raw sequence uploads, arbitrary conditions, multi-base alleles, queue submission, and sharing provider keys are not part of this API.

The browser first checks the cache and offers a live action for a supported miss in an enabled deployment. It never automatically runs live on URL open, refresh, or history navigation. A concurrent cache fill can still turn a live-path request into a cache hit with no provider calls; on a real live miss the worker produces observed AG2 histone and ATAC tracks from two calls, without AG1 or frozen MLP scores. The frontend labels the latter **Live AG2 BYOK · Result not stored**. New live results are not written to disk or to a shared cache.

| Response | Meaning |
| --- | --- |
| `200` on a cache lookup | Read the payload status: it can still be a cache miss, REF mismatch, locus prompt, or other non-graph result. |
| `200` on a live query | Synchronous, validated result, from cache or fresh AG2. Never a queued job. |
| `400` or `405` | Unsupported request shape, Origin, or method. |
| `401` | No usable AlphaGenome key, or the provider rejected the supplied key. |
| `403` | Protected preflight or private origin authorization failed. |
| `422` | No observed core histone or ATAC tracks for that cell line. The worker never substitutes another condition or imputed tracks. |
| `429` | Edge, worker, or provider capacity. Respect a valid `Retry-After` if present. Do not retry automatically. An edge error need not have the same JSON shape as an app response. |
| `502`, `503`, `504` | The live operation could not complete, was unavailable, or met a deadline. The app does not return raw origin/provider errors. Check status and diagnostics without retrying with a key. |

## Credential, privacy, and stop boundaries

1. The user's key stays in page memory, not in Web Storage or cookies. Send it only in the HTTPS header of the manual live POST. The browser refuses redirects and aborts pending work when the key is cleared or changed, a new query starts, or the user leaves. Canceling a request does not revoke the key or undo completed work.
2. Vercel sends only allowlisted headers and a bounded body to the Access-protected origin. Service Auth and the worker's signed request checks are independent; a browser `Origin` check is not authentication. The signed envelope uses a nonce and timestamp and binds request data; neither the key nor the envelope belongs in telemetry. The cache path strips the key header. Unrelated incoming cookies, auth headers, and browser session identifiers do not go to the provider.
3. There is no server provider key, key pool, request coalescing across users, queue, retry, or result/memo write. The active provider reuses the archived REF/ALT and K562 track contract with a request-owned TLS channel. The shared RPC deadline is 20 seconds for the two calls. Vercel uses a 26-second upstream abort signal and has a 30-second function limit; the live and ingress Nginx read timeouts are 24 and 25 seconds respectively (read timeouts are not overall deadlines). Nginx does not retry or ignore a client abort. Verify cancellation across the actual path rather than assuming a browser abort reached gRPC.
4. Use `Cache-Control: no-store` on API responses, host-specific edge cache bypass, and no logging/export of credentials, signatures, cookies, or raw query/result bodies. The VPS uses short-lived network grouping for rate limits, not raw client addresses or provider keys. Current admission and operational stops are documented in [BYOK release controls](BYOK_RELEASE.md).
5. Keep `PUBLIC_ENABLED` removal and the existing global `data/runtime/alphagenome-v2.STOP` available independently of Vercel deployment. Enabling the frontend flag alone does not activate the worker. Preserve the independent cache path during any rollback.

## Staging and test boundaries

The [separate staging runbook](BYOK_STAGING.md) covers Access, synthetic keys, and historical real-key canaries. The cache-only Docker entry point never enables a live or mock provider. The optional staging module switch `--enable-byok` is **not** the production worker command; staging can optionally read approved legacy memos, but the standing production worker does not use a memo root. Do not expose a staging listener without Access or import staging/Vercel Preview credentials into Production.

Use synthetic keys only in isolated Mock tests, and use the [Production smoke suite](../tests/README.md#after-deploying-verify-the-http-path) with no provider key. A synthetic integration can exercise cancellation and failures, while the protected canary verifies real provider interoperability. These are different checks. [Reuse audit](BYOK_RELEASE_REUSE.md) describes which inference code was adapted rather than rewritten.
