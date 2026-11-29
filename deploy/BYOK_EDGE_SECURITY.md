# BYOK edge security on free plans

The protected Vercel → Cloudflare → VPS path passed the one-attempt real-key pilot. The separate synthetic rehearsal passed cache-first, request admission and disconnect checks. This document describes prerequisites for **public** BYOK, not permission to enable it. The public cache API stays in place without forwarding keys or advertising live availability.

## Two viable layouts

1. **Same zone, free plan, no new domain:** keep standard Bot Fight Mode off for the zone and deliberately replace the needed protections with narrowly scoped WAF rules, a separate Tunnel/Access-protected live origin, and browser-facing rate limiting at Vercel. This is not equivalent to zone-wide bot detection. Decide whether this reduced zone-wide protection is acceptable for unrelated `hyeincho.com` sites before committing to it.
2. **Independent zone:** use another owned registered domain as a separate Cloudflare zone for the live origin and keep standard Bot Fight Mode enabled on `hyeincho.com`. Add the second zone on Cloudflare Free and apply the same Access/WAF controls there. A second hostname _under_ `hyeincho.com` is not an independent zone; Cloudflare's managed [subdomain setup](https://developers.cloudflare.com/dns/zone-setups/subdomain-setup/) is Enterprise-only. A new domain may incur registration fees. If a paid Cloudflare plan is acceptable, [Super Bot Fight Mode](https://developers.cloudflare.com/bots/get-started/super-bot-fight-mode/) instead permits narrowly scoped rules without a second zone.

[Standard Bot Fight Mode](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/#limitations) is not bypassed by WAF custom-rule Skip or Page Rules. Do not broadly allowlist Vercel IP ranges or accept a header/UA as authentication. An IP Access allow rule is broad and can skip other WAF protections; Vercel Hobby has no dedicated [static egress IPs](https://vercel.com/pricing). Do not put JavaScript challenges on the machine-facing API. No existing zone-wide rules need to be turned off for a diagnosis.

## Chosen rollout: separate `epigenome-lens.cc` zone

| Host | Role during and after migration |
| --- | --- |
| `epigenome-lens.cc` | Frontend. Attach the apex to the existing Vercel Production deployment using Vercel's exact DNS record, **DNS only**. |
| `cache.epigenome-lens.cc` | Public, read-only cache API. Add a **new** Published application route to the existing VPS Tunnel with `http://127.0.0.1:8781`. Do not attach Access on this cache-only route. The deployed origin strips the AlphaGenome key header and remains cache-only. |
| `api.epigenome-lens.cc` | Future live origin. Protect the entire host with a new Self-hosted Access app and an exact production service token using **Service Auth**. Do not publish this host until the isolated live origin is prepared. When publishing, enable **Protect with Access** with that app's AUD. Never use the cache port for this route. |

Keep **Bot Fight Mode off on `epigenome-lens.cc`** so the Vercel machine hop remains usable. Add host-specific cache-bypass rules for the backend URLs as they are provisioned. Leave `hyeincho.com` and existing Tunnel routes unchanged until the replacement cache origin serves `/api/status`, `/api/suggest`, and cache graph POSTs; then change Vercel's production rewrite and test both frontend addresses. Only restore Bot Fight Mode on `hyeincho.com` after proving the production site no longer depends on that zone. The old `byok-staging.hyeincho.com` Preview machine hop may be challenged again, so retire or migrate it if it is still needed. Check production again after toggling the old zone.

### Verified independent origin (2026-11-29 UTC)

The public Vercel deployment uses `cache.epigenome-lens.cc` and still reports `live_available: false`. The isolated `api.epigenome-lens.cc` Tunnel validates Access for a separate Mock backend, and the protected `preview/byok-origin` deployment verified machine authentication and a signed synthetic query with zero provider calls. The VPS logs checked did not contain the fake key or signing secret. Stopping only the isolated Mock ingress left both production addresses and cached graph retrieval healthy. Mock ingress was restored after that check. A later code-protected Production canary through `api.epigenome-lens.cc` succeeded on 2026-11-29 at 21:52 UTC: six AG2 tracks, two RPCs, and zero retries. The worker recorded an empty single-use receipt and the reference example remained a cache miss. The lease was removed immediately after verification; Production remained cache-only for unauthenticated users. This did not activate anonymous BYOK. The subsequent Vercel Production Firewall check returned six disabled-route `503` responses and then `429` on the seventh keyless `POST /api/byok/live`. Status, suggestions, and cached graphs still succeeded. The first public beta ran in a bounded 15-minute window and automatically closed. The scheduled postcheck verified cache-only behavior and intact cached graphs after expiry. This is not a permanent public enablement; see the [production controls](BYOK_RELEASE.md).

The operator reports that the project is non-commercial and that the production logging/export integrations under review do not collect the relevant request data. This is an administrator confirmation, not proof that platform metadata logs are absent. Keep credential/body capture disabled and verify the final production path with synthetic requests.

Before anonymous real-key activation, confirm how the current AlphaGenome API terms apply to a public application forwarding each end user's own key. The public FAQ states non-commercial research limitations but does not establish permission for this particular proxy; do not substitute the model-parameters license for the direct API terms. Key ownership and user consent do not establish that all obligations fall on the user rather than on the operator. Keep production cache-only if the intended proxy use remains unresolved.

## Proposed controls

| Layer | Control |
| --- | --- |
| Browser and Vercel | A separate live endpoint (proposed browser path `/api/byok/live`) receives the key only for a manual, same-origin POST on a supported cache miss. Status and cache traffic are independent. Use **Vercel → Project → Firewall** to rate-limit only the production live path + `POST` by client IP. [Hobby currently includes one rule](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting), subject to the plan's included usage and other rules. Keep both the VPS global and per-network/concurrency budgets; Vercel edge limiting protects function capacity but does not replace authoritative admission before provider RPCs. |
| Cloudflare origin identity | For `api.epigenome-lens.cc`, create a dedicated **Self-hosted Access** app with **Service Auth** accepting only the production Vercel service token, and Tunnel **Protect with Access** using the origin application's AUD. No public `Allow` or `Bypass`, no reuse of Preview tokens. Keep the upstream loopback-only at the VPS; do not open a public VPS port. Origin restrictions and signed gateway requests are independent of CORS and browser checks. |
| Cloudflare WAF | In **Security rules → Create rule → Custom rules**, use a **Block** rule matching the exact new hostname and any request _other than_ the expected method and path (proposed `GET /api/byok/status`, `POST /api/byok/query`). This is a negative rule, not an allowlist that skips Access, WAF, or other protections. Leave unrelated hosts and browser endpoints unchanged. [Free allows five Custom Rules](https://developers.cloudflare.com/waf/custom-rules/). |
| Cloudflare rate limiting | The [Free zone rate rule](https://developers.cloudflare.com/waf/rate-limiting-rules/) is IP-counted and matches by path (not hostname on Free). Cloudflare sees Vercel egress on the live server hop, not individual browser clients; do not use this as the user quota. If later used as an origin safety ceiling, reserve a unique path, allow normal shared-egress load, and test the failure mode first. |
| Caching and logs | Host-only cache bypass; `Cache-Control: private, no-store` on every live response even for failures. No key, service token, cookies, assertions, raw body, or gateway-signature fields in logs, error reporting, traces, or retained result metadata. Check effective settings for **production** separately from Preview and staging. |
| Optional browser bot check | [Turnstile Free](https://developers.cloudflare.com/turnstile/plans/) can protect the anonymous live action without challenging the Vercel server hop. Validate short-lived tokens with [Siteverify](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/) on Vercel, with expected hostname and action, before accepting a key-bearing request. Keep the third-party script off the key-entry document and never send keys or variant queries to Siteverify. Do not require this for keyless cache reads. |

An example rule **after the origin host and API paths are provisioned and verified**:

```text
(http.host eq "api.epigenome-lens.cc" and not (
  (http.request.method eq "GET" and http.request.uri.path eq "/api/byok/status") or
  (http.request.method eq "POST" and http.request.uri.path eq "/api/byok/query")
))
```

Before enabling real keys: test allowed and refused methods/paths, missing/bad Access credentials, cache bypass, synthetic key forwarding with zero secret echoes, edge and origin throttling, and cancellation/timeout through the **exact** planned production path. Run the kill-switch exercise: live status disappears and upstream RPCs stop, while keyless cache lookup continues. Do not publish until the deployment owner has approved the layout and use restrictions and the operator has confirmed the production log settings.
