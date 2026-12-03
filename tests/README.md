# Web service checks

Run commands from the repository root. The [end-to-end runbook](../deploy/PRODUCTION_RUNBOOK.md) explains when to run these checks and how to isolate a failed hop. Frontend checks use Node's test runner and Playwright; Python backend checks use the standard-library test runner. Only the local backend tests need the backend source and its installed dependencies (NumPy in the cache-only backend).

## Frontend browser regression

Install the locked Node dependencies and Chromium once, then run both frontend suites:

```sh
npm install
npx playwright install chromium
npm test
```

`npm run test:node` runs the BYOK unit suite. `npm run test:browser` uses real Chromium with intercepted HTTP and HTTPS requests that serve this checkout's static `web/` assets and mock API status. It checks mouse and keyboard switching, Escape and focus, draft reset, and cache-only restrictions without calling any live API.

## Before deploying: isolated API regression tests

```sh
python3 -B -m unittest discover -s tests -p 'test_query_server.py' -v
node --test tests/byok.test.cjs
```

The Python tests start a server on an ephemeral loopback port using temporary, synthetic FASTA, TSV, cache and raw-pair fixtures. They do not need production data or API credentials. If the backend source or NumPy is missing, these tests report a skip. To use the dependencies in an already-built API image and run the **current checkout's** backend source without external network access:

```sh
docker run --rm --network none \
  -v "$PWD/epigenome_lens:/app/epigenome_lens:ro" \
  -v "$PWD/tests:/app/tests:ro" \
  epigenome-lens-api:local \
  python -B -m unittest discover -s tests -p 'test_query_server.py' -v
```

Check that the backend tests actually run (not just skip) before deploying a backend change.

## Local BYOK mock

```sh
python3 -B -m unittest discover -s tests -p 'test_byok_backend.py' -v
node --test tests/byok.test.cjs
```

If NumPy is not installed on the host, use the read-only Docker command above and change its `-p` pattern to `test_byok_backend.py`. The local harness accepts synthetic keys only, uses a fake synchronous provider, and checks the cache recheck, missing or rejected keys, simulated timeout, upstream errors, and absence of synthetic keys from responses, application logs, and fixture files. The frontend test verifies manual-only mock behavior. No SDK, production key, public staging route, or production configuration change is needed. A simulated timeout is not a test of a real SDK deadline or network disconnect through a hosted proxy.

Run the optional loopback HTTPS suite on a host with `nginx`, `openssl`, and a Python environment with NumPy installed:

```sh
LENS_TEST_LOCAL_HTTPS=1 python3 -B -m unittest discover -s tests -p 'test_byok_https.py' -v
```

It starts a separate loopback Nginx instance with an ephemeral TLS certificate and access password, checks header forwarding and response/log sanitization with synthetic keys, and verifies that closing the HTTPS connection cancels a pending fake RPC. It does not touch the installed Nginx config. The optional SDK image (`INSTALL_BYOK_SDK=1`) also runs `test_byok_transport.py` with a local gRPC server: actual protobuf round trip, cancellation observed by the server, and verified memo hits requiring 0 or 1 outbound call. This does not exercise the production proxy chain or Google.

## After deploying: verify the HTTP path

These checks are opt-in. With only `LENS_TEST_URL` set they validate status and the suggest endpoint. Set the two public example rsIDs to also verify real, non-empty graph data, one AG2-only result and one result with an AG1 cross-check. Use examples present on the target deployment.

```sh
LENS_TEST_URL=https://epigenome-lens.cc \
LENS_TEST_WWW_URL=https://www.epigenome-lens.cc \
LENS_TEST_ORIGIN=https://epigenome-lens.cc \
LENS_TEST_CACHE_ORIGIN=cache.epigenome-lens.cc \
LENS_TEST_AG2_RSID=rs75527207 \
LENS_TEST_AG1_RSID=rs752281590 \
LENS_TEST_MISS_QUERY='chr7:117587806 G>C' \
LENS_TEST_BYOK=ready \
LENS_TEST_LIVE_CONDITIONS='EFO:0002067 EFO:0001187 EFO:0002784 EFO:0003042 EFO:0001086 EFO:0002791 EFO:0001196 EFO:0001203 EFO:0002824' \
LENS_TEST_BYOK_ALIAS=https://epigenome-lens-web.vercel.app \
LENS_TEST_BYOK_ORIGIN=https://api.epigenome-lens.cc \
LENS_TEST_PROXY=1 LENS_TEST_WEB=1 \
python3 -B -m unittest discover -s tests -p 'test_deployed_api.py' -v
```

Use `LENS_TEST_BYOK=closed` when the public readiness endpoint is expected to report `live_available: false`. If the Vercel public flag is still enabled, also set `LENS_TEST_BYOK_FLAG=on`. With the flag on, the smoke test expects `401` for a keyless live POST and `400` for a cross-origin live POST. With the flag off it expects `503` for both. When omitted, the flag expectation defaults to `on` for `ready` and `off` for `closed`.

The production example expects all nine presets. For a different expanded deployment, set `LENS_TEST_LIVE_CONDITIONS` to its whitespace-separated approved CURIEs; leave it unset for K562-only. The BYOK suite checks that the app status and cache status are independent, the private origin denies anonymous requests, preflight diagnostics are not public, the legacy alias remains cache-only, and invalid requests cannot reach prediction. Its two live-path POSTs are **keyless**; normal runs do not try to exhaust the rate limit. `LENS_TEST_CACHE_ORIGIN` checks the independent cache origin, and `LENS_TEST_MISS_QUERY` expects the known public example to remain a REF-valid cache miss with zero calls. Change that fixture if the example is deliberately cached.

### Optional Vercel rate-limit check

Run this alone, not on a schedule or while other checks are using the same IP. It sends up to eight **keyless** requests to the production live route and stops at `429`. The cache and keyless BYOK status must still work. A rate-limit response can occur sooner if the source IP already used part of its window.

```sh
LENS_TEST_URL=https://epigenome-lens.cc LENS_TEST_BYOK=ready LENS_TEST_EDGE_RATE_LIMIT=1 \
python3 -B -m unittest discover -s tests -p 'test_deployed_api.py' -k test_live_rate_limit -v
```

### Automatic shutdown regression

```sh
python3 -B -m unittest discover -s tests -p 'test_byok_health*.py' -v
python3 -B -m unittest discover -s tests -p 'test_byok_operator_lock.py' -v
```

These Linux tests use isolated temporary state and fake probes, without contacting Production or touching real gates. They cover selector and bundle failures, readiness timeouts, lock contention, operator timeouts, and protection against deleting a replacement gate.

To isolate a deployment failure, point `LENS_TEST_URL` at one hop at a time and leave `LENS_TEST_BYOK`, `LENS_TEST_BYOK_ALIAS`, and `LENS_TEST_BYOK_ORIGIN` unset unless checking the Vercel BYOK path:

| Hop | Settings |
| --- | --- |
| Docker API (`http://127.0.0.1:8780` from the VPS) | Leave `LENS_TEST_ORIGIN`, `LENS_TEST_PROXY`, and `LENS_TEST_WEB` unset. |
| nginx (`http://127.0.0.1:8781` from the VPS) or Cloudflare API hostname | Use the allowed frontend `LENS_TEST_ORIGIN` and `LENS_TEST_PROXY=1`; leave `LENS_TEST_WEB` unset. |
| Vercel frontend | Use the full command above. `LENS_TEST_WEB=1` checks that the HTML, JS and CSS are served and that HTML responses deny framing; it does not render the page in a browser. `LENS_TEST_WWW_URL` additionally checks the 308 redirect without following it. |

The deployed tests send no credentials, never trigger provider computation, and do not follow redirects. If Cloudflare challenges a request, the failure names the challenge and includes its Ray ID, rather than treating a challenge page as a valid API response or an expected proxy rejection.
