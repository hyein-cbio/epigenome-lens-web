# Cloudflare Access BYOK staging runbook

This runbook covers the **separate staging environment**, not the [live or cache Production paths](PRODUCTION_RUNBOOK.md). Preview branches are for testing; do not merge their static Mock configs into `main` or reuse their secrets in Production. The staging browser and `/api/*` requests use the same Access-protected hostname and go directly to Cloudflare Tunnel → loopback Nginx → the staging Python server. The first gate is **Mock only**. Do not connect a real provider or ask for a real key until the verification and administrator checks below pass. For API behavior and key lifetime, see the [BYOK contract](BYOK_CONTRACT.md).

## Deployment inventory

| Item | Staging value or where to find it |
| --- | --- |
| Browser hostname and Access application | `byok-staging.hyeincho.com`, entire hostname (no Path restriction) |
| Tunnel published route | New route on the VPS's existing managed Tunnel; service `http://127.0.0.1:18881`; HTTP Host Header `byok-staging.hyeincho.com` |
| Access rule | A staging-only Allow policy linked to the application; include only approved testers or a narrow identity group |
| Team name | The prefix of the actual login domain, `<team>.cloudflareaccess.com`. It is **not** the staging hostname or subdomain. |
| Application Audience (AUD) Tag | **Zero Trust → Access controls → Applications → Edit staging app → Additional settings**. Not the Allow policy ID. |
| VPS origin | Loopback-only Nginx `18881`; Mock Python `18880`. The real pilot, if approved, uses its own loopback Python port `18882`. |
| VPS state | The provisioned origin configs, fixture launcher and static stage site are local to `~/.local/state/epigenome-lens-cleanup/epigenome-lens-byok-managed/`. Despite the parent name, this is an active runtime; do not prune it with archived backups. The user service is `epigenome-lens-byok-managed.service`; the mock Docker container is `epigenome-lens-byok-managed`. These are not automatically created by a Git checkout. |

Keep the authoritative Access app, policy, team and audience mappings in the account dashboard or private operator inventory. Do not commit or share connector or service tokens, API keys, Access JWTs/cookies, internal proxy credentials, login codes, or tester emails. Never put credentials in a URL. Record the frontend commit and backend image ID accompanying a test; evidence should contain only a sanitized result and date, not a browser HAR or request dump.

## 1. Prepare the isolated Mock origin

Use a distinct loopback listener and container. The stage must start with synthetic data and no production data/cache mounts, SDK/credentials or live provider. The existing [fixture helpers](../tests/test_query_server.py) create synthetic FASTA, TSV and raw pair data. The [mock integration tests](../tests/test_byok_backend.py) show the `make_handler(engine, byok_mock=...)` contract: explicitly inject a synthetic callback, returning a synthetic payload only. The normal production command does not enable this. The staged web assets come from `web/` with an unmistakable mock-only notice.

Keep the following properties in the staging Nginx config:

- Listen on `127.0.0.1:18881` only; insist on the exact staging host. Serve the three frontend artifacts and allow only `/api/status`, `/api/suggest`, and `/api/query` to the loopback Python service. Check the browser `Origin` when present; this is not authentication.
- Require the Tunnel to validate the Access JWT before forwarding. A local check for the presence of `Cf-Access-Jwt-Assertion` is only defense in depth, **not JWT verification**. Never expose the loopback origin directly.
- In Mock mode, forward only the explicitly allowed synthetic test header values, and only on `POST /api/query`. Strip incoming `Authorization`, `Cookie`, Access JWT, Access user email and Access service credentials before Python; set the upstream `Host` to the expected loopback address and clear the validated `Origin`.
- Use `private, no-store` for the staging response; `proxy_cache off`, `proxy_buffering off`, `proxy_max_temp_file_size 0`, `proxy_next_upstream off`, and `proxy_ignore_client_abort off`. Keep the maximum accepted body and memory buffer aligned (`client_max_body_size 16k` and `client_body_buffer_size 16k`, `client_body_in_file_only off`). Do not enable request/response dump middleware or log formats that contain headers, cookies, or bodies. The access log needs only status and upstream status. Keep debug logging off.

On the provisioned VPS, check the stage independently from production:

```sh
systemctl --user is-active epigenome-lens-byok-managed.service
docker ps --filter name=epigenome-lens-byok-managed
ss -ltn '( sport = :18880 or sport = :18881 )'
```

## 2. Add the Access app before publishing the route

1. In **Zero Trust → Access controls → Applications → Add an application → Self-hosted**, add the exact staging hostname and leave Path blank. Attach the staging Allow policy. Verify that the policy is **used by** the application; creating a reusable policy by itself does not protect a hostname. Do not use Everyone or Bypass.
2. Copy the staging app's **Application Audience (AUD) Tag** from **Edit → Additional settings** and get the team name from the actual Access login domain. [Official AUD lookup](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/#get-your-aud-tag).
3. In **Networking → Tunnels → existing VPS Tunnel → Routes → Add route → Published application**, use the inventory values above. Do not edit the production route. Under **Additional application settings**, set the HTTP Host Header and enable [**Protect with Access**](https://developers.cloudflare.com/tunnel/reference/origin-parameters/#access). Enter the team prefix and add the application AUD to the saved tag list (use Add/Enter if the UI requires it). Do not publish without the protection option.
4. Verify DNS resolves. Without a logged-in session, `https://byok-staging.hyeincho.com/` and `/api/status` should redirect to your Access team login or be denied. An invalid JWT must also be denied or redirected. A browser challenge page is not evidence of Access protection. Once logged in using an allowlisted account, continue with the synthetic checks below.

## 3. Dashboard privacy checks before a real key

Perform these in the correct `hyeincho.com` zone/account. These settings cannot be audited from the VPS code alone. Check effective settings for the staging hostname, including account-wide jobs or wildcard routes, without disabling protections globally.

| Where | What to verify for staging |
| --- | --- |
| **Rules → Cache Rules** | Exact `Hostname equals byok-staging.hyeincho.com` with **Cache eligibility → Bypass cache**. Check for a later/conflicting rule that makes the authenticated stage cacheable. [Dashboard guide](https://developers.cloudflare.com/cache/how-to/cache-rules/create-dashboard/) |
| [Logpush (zone)](https://dash.cloudflare.com/?to=/:account/:zone/analytics/logs) and [Logpush (account)](https://dash.cloudflare.com/?to=/:account/logs) | Open enabled **HTTP Requests** jobs that include this hostname. Inspect the filter and selected output fields and, if custom fields are used, the raw and transformed request header and cookie selections. In particular check `RequestHeaders`, `Cookies`, and any response or custom fields. Do not export BYOK or service headers, Authorization, cookies, or request/response bodies. If a job captures these for another site, exclude this hostname or remove the sensitive fields for this scope rather than disabling unrelated logging. [Custom fields](https://developers.cloudflare.com/logs/logpush/logpush-job/custom-fields/) |
| **Workers & Pages → matching Worker → Settings → Domains & Routes** | Check exact and wildcard rules (for example `*.hyeincho.com/*`) and Custom Domains. If nothing runs on this hostname, there is no Worker logger to configure. If a Worker matches, inspect its code, Observability logs and any exports: no `console.log(request.headers…)`, raw request URL with credentials, `request.text()/json()` dumps, or forwarded copies of keys, cookies or bodies. Check log/tail consumers too. [Routes](https://developers.cloudflare.com/workers/configuration/routing/routes/) · [Workers Logs](https://developers.cloudflare.com/workers/observability/logs/workers-logs/) |
| **Security rules → Managed rules** (if payload logging is available/configured) | Check that applicable rules do not enable payload or matched-data recording for staging credential-bearing requests. Do not enable payload logging to debug a real-key failure. Keep ordinary WAF and Access sign-in audit logs; turn off or scope only payload capture. [Payload logging](https://developers.cloudflare.com/waf/payload-logging/configure/) |
| VPS **cloudflared**, Nginx, app and SDK | Keep Tunnel log levels non-debug (Cloudflare documents that debug logs all request and response headers). No raw traces/body dumps. Check a **synthetic** sentinel against any configured local or exported sinks without exposing the matches. Do not test this by sending a real key to the mock. [Tunnel loglevel](https://developers.cloudflare.com/tunnel/reference/run-parameters/#loglevel) |

No matching HTTP Logpush job, Worker, or payload capture is a valid finding; do not create such a job to do this check. Report whether each is absent, filtered out, or redacted, without sharing screenshots containing keys or cookies.

## 4. Validate and promote one step at a time

- **Mock through Access:** Sign in with an approved tester account. `rs990000001` should show a keyless synthetic cache hit. `chr1:9201 A>C` should show a keyless miss. Enter `synthetic-byok-preview-fixture` and select **Run Mock BYOK Query**. Expect tracks plus **Mock BYOK · No upstream calls · Not cached**. Missing/wrong keys must not run; test with a fake key only. Verify the response is `no-store`, not a cached result, and check local/exported logs for the synthetic sentinel. No HAR, Tail dump, or screenshots with credentials.
- **Opt-in, direct Access real pilot:** Only after the dashboard checks are confirmed, switch the staging origin to the independently verified, one-attempt AG2 candidate. The historical candidate is under `~/.local/state/epigenome-lens-cleanup/epigenome-lens-byok-managed/pilot/`; it is **not the active config**. Review the historical files for old absolute paths before reusing them. It reuses the pinned optional SDK and the real `make_live_provider`, with no production cache writes, key file, or shared memo. The approved public example is `chr7:117587806 G>A` (rs75527207), with K562 and no derived cache in the candidate. Confirm `401` on a keyless miss and the expected `live_profile: ag2_k562` in an authenticated status response. The tester enters their own key only in the protected staging page. Expect non-empty AG2 tracks, at most two RPCs, no AG1/MLP or stored result. Stop after the one allowed attempt. Report the status and outcome only.
- **Vercel is a separate gate:** A Vercel Preview login does not automatically authorize its proxy to a Cloudflare Access origin. Do not turn off Access or add a Bypass policy to make rewrites work. An approved server-side staging bridge may need a narrowly scoped **Service Auth** policy and a service token stored in a Preview-only server secret store, never in `web/` or `vercel.json`. Re-test **fake keys first**, including disconnects, deadlines, logs and cache isolation along that exact path. Direct Access success, or an SSH HTTPS pilot, does not validate Vercel handling of real keys. [Service tokens](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)

### Verified staging milestones

- **Direct Cloudflare Access, real key:** the approved tester confirmed AG2 tracks and the no-storage badge for the one-attempt public example. The live staging origin returned to Mock afterward.
- **Protected Vercel Preview, real key (2026-11-29 UTC):** the same public example returned six AG2 tracks and two RPCs; the pilot created no result cache and was closed after verification. A separate synthetic run verified browser abort propagation to the VPS (the socket closed in 2,299 ms; nginx recorded `499`).
- **Standard UI Mock rehearsal (2026-11-29 UTC):** the tester confirmed keyless cache hit and synthetic tracks, and the VPS logged the expected `429` for the request limit. The branch's `deploy/BYOK_ROLLOUT.md` records the preview setup and admission limits. No public live traffic was enabled.

For the separate production origin, completed operator checks, and activation controls, see [edge security](BYOK_EDGE_SECURITY.md) and the [production BYOK release runbook](BYOK_RELEASE.md). This staging procedure does not activate public BYOK. Review the [AlphaGenome FAQ](https://www.alphagenomedocs.com/faqs.html#what-terms-of-use-apply-and-is-commercial-access-available) and [terms](https://alphagenome.google/terms) before exposing real prediction as an unauthenticated feature; the provider describes direct API outputs as non-commercial research only.

The historical Vercel Preview rehearsal used a separate signed Mock route and was retired after production verification. The basic Access-protected staging UI and its `/api/status`, `/api/suggest`, and `/api/query` routes remain available; the retired `/api/rollout/*` routes are not served.

## 5. Diagnose and roll back

| Observation | First check |
| --- | --- |
| `502` after a successful Access login, or signature key endpoint is `404` | Compare the configured **Team name** to the prefix of the actual `*.cloudflareaccess.com` login domain. Do not use `byok-staging` just because it is the service subdomain. Check the app AUD and ensure it was added to the saved tag list. |
| Origin `404` after authentication | Check the exact HTTP Host Header and the separate `18881` HTTP origin. Do not point the stage to `8780` or `8781`. |
| Login prompt never appears for a signed-out session | Check exact hostname/path match and that the Allow policy is attached. If an unauthenticated request gets application content, stop the pilot and remove/disable only the staging route until Access is fixed. |
| Real request fails or stalls | Do not retry automatically. Check status/deadline and generic logs under the no-capture policy. Keep the single-run limit. |

To roll back, restore the tested Mock config and its synthetic backend on `18880`; do not change the production route or remove Access. If in doubt, stop the staging service and remove its published route, or stop the pilot backend immediately. Verify the public production `/api/status` remains `live_available: false`. Keep rollback configs, tokens, and credentials in private infrastructure storage, not in Git.
