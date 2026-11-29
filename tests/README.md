# Web service checks

Run commands from the repository root. Frontend checks use Node's test runner and Playwright; Python backend checks use the standard-library test runner. Only the local backend tests need the backend source and its installed dependencies (NumPy in the cache-only backend).

## Frontend browser regression

Install the locked Node dependencies and Chromium once, then run both frontend suites:

```sh
npm install
npx playwright install chromium
npm test
```

`npm run test:node` runs the BYOK unit suite. `npm run test:browser` serves this checkout's static `web/` assets on a test-owned loopback server using an OS-assigned port, then uses a real Chromium browser to click the BYOK and theme controls.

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
LENS_TEST_URL=https://epigenome-lens-web.vercel.app \
LENS_TEST_ORIGIN=https://epigenome-lens-web.vercel.app \
LENS_TEST_AG2_RSID=rs75527207 \
LENS_TEST_AG1_RSID=rs752281590 \
LENS_TEST_PROXY=1 LENS_TEST_WEB=1 \
python3 -B -m unittest discover -s tests -p 'test_deployed_api.py' -v
```

To isolate a failure, point `LENS_TEST_URL` at one hop at a time:

| Hop | Settings |
| --- | --- |
| Docker API (`http://127.0.0.1:8780` from the VPS) | Leave `LENS_TEST_ORIGIN`, `LENS_TEST_PROXY`, and `LENS_TEST_WEB` unset. |
| nginx (`http://127.0.0.1:8781` from the VPS) or Cloudflare API hostname | Use the allowed frontend `LENS_TEST_ORIGIN` and `LENS_TEST_PROXY=1`; leave `LENS_TEST_WEB` unset. |
| Vercel frontend | Use the full command above. `LENS_TEST_WEB=1` checks that the HTML, JS and CSS are served; it does not render the page in a browser. |

The deployed tests send no credentials, never request live computation and do not follow redirects. If Cloudflare challenges a request, the failure names the challenge and includes its Ray ID, rather than treating a challenge page as a valid API response or an expected proxy rejection.
