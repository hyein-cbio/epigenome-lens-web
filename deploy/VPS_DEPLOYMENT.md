# Deploy Epigenome Lens on a Linux VPS

This guide deploys the **independent cache-only API** on a Linux VPS and connects it to the Vercel frontend. It does not install or activate the live worker; see the [end-to-end runbook](PRODUCTION_RUNBOOK.md) for both paths. Run VPS commands from the root of your checkout unless noted otherwise.

```text
Browser -> Vercel /api/* -> HTTPS public Cloudflare hostname
        -> Cloudflare Tunnel -> HTTP Nginx 127.0.0.1:8781
        -> Docker API 127.0.0.1:8780 (epigenome_lens.query_server)
```

The production frontend is `https://epigenome-lens.cc`; `https://epigenome-lens-web.vercel.app` remains an alias. Both exact HTTPS Origins are allowed by [`nginx-loopback.conf`](nginx-loopback.conf). [`vercel.json`](../vercel.json) rewrites `/api/status`, `/api/suggest`, and `/api/query` for both frontends to `https://cache.epigenome-lens.cc`, a Cloudflare Tunnel hostname mapped to `http://127.0.0.1:8781`. Successful rewritten cache API responses carry `X-Lens-Cache-Origin: cache.epigenome-lens.cc`. The Python module path never appears in the public URL.

### Attach the production custom domain

1. In **Vercel → `epigenome-lens-web` → Settings → Domains**, add `epigenome-lens.cc` to **Production**. The domain serves the current production deployment when verified; do not assign it to a Preview branch.
2. In **Cloudflare → `epigenome-lens.cc` → DNS → Records**, add the apex record at `@` that Vercel displays, typically an A record. Use **DNS only** and the project-specific target; do not assume the generic Vercel IP. If Vercel requests a TXT ownership record, add it as shown. Wait for valid DNS and HTTPS in Vercel. See [Vercel's custom domain guide](https://vercel.com/docs/domains/set-up-custom-domain).
3. Keep the old Vercel hostname working while verifying the new page, `/api/status` (`live_available: false`), suggestions, and cache-only graph POSTs for `rs75527207` and `rs752281590` on the new hostname. An unapproved Origin remains `403`. Do not redirect or remove the old hostname during verification.

Do not point the apex at the VPS or Cloudflare Tunnel. The cache API uses its own proxied `cache` hostname, and the [BYOK API](BYOK_RELEASE.md) is a separate protected service, not enabled by adding the frontend domain. Only restore `hyeincho.com`'s Bot Fight Mode after both frontend hostnames are verified against the independent cache origin; keep Bot Fight Mode off on the new zone for the Vercel server hop.

## Before you start

- Use a Linux VPS with Docker Engine and systemd, and a non-root deploy user with Docker access. The package commands below are for Ubuntu; the topology also works on other Linux distributions.
- Make sure your checkout contains [`epigenome_lens/query_server.py`](../epigenome_lens/query_server.py), the rest of the `epigenome_lens/` package, and the [Dockerfile](../Dockerfile). A frontend-only checkout cannot build the backend image.
- For a different deployment, substitute your own Vercel frontend origin and Cloudflare API hostname in Nginx, `vercel.json`, and the smoke-test commands.
- Publish only datasets and derived results you are allowed to share. The API hostname is directly reachable once the route is published. The Nginx `Origin` check and the Vercel rewrite are not authentication. If the data is private, design authentication before publishing a route. Leave AlphaGenome keys out of the deployment and do not enable live BYOK until the separate [BYOK contract](BYOK_CONTRACT.md) is met.

## 1. Build and run the backend

Skip the build if the image already exists on this VPS and neither the backend code nor the Docker build configuration has changed. The first build downloads Python and installs NumPy; later builds on the same VPS usually reuse that dependency layer.

```bash
docker build -t epigenome-lens-api:local .
```

For a first launch, make sure port `8780` is available and no container named `epigenome-lens-api` exists. Run from the repository root so `$PWD` points to the intended data and cache directories:

```bash
mkdir -p data cache
docker run -d --name epigenome-lens-api --restart unless-stopped \
  --init --network host --user "$(id -u):$(id -g)" \
  -v "$PWD/data:/app/data:ro" \
  -v "$PWD/cache:/cache:ro" \
  epigenome-lens-api:local

curl --retry 10 --retry-connrefused --retry-delay 1 -fsS \
  http://127.0.0.1:8780/api/status
```

The backend checks that the TCP peer, `Host`, and `Origin` are local. [Docker host networking](https://docs.docker.com/engine/network/drivers/host/) lets host Nginx reach the backend on `127.0.0.1:8780` without changing these checks. Do not bind the API to `0.0.0.0`, add `-p`, or open inbound ports `8780` and `8781`.

Expect HTTP `200` and `live_available: false`. `cohort_variants: 0` is normal before loading the cohort; `fasta_available` is `true` if the reference FASTA is present. If startup fails, run `docker logs epigenome-lens-api`.

**Upgrading an existing instance:** Rebuild the image and recreate the container with the same data and cache mounts. `docker restart` does not switch an existing container to a new image. If you use a command override (for example, in Compose or systemd), use `python -m epigenome_lens.query_server` or drop the override to use the image's default command. Keep the previous container or image until loopback smoke tests pass. The module move does not require migrating `/app/data` or `/cache`.

## 2. Place the reference, cohort, and example results

All paths below are relative to the repository root. `data/` and `cache/` are excluded from Git and the Docker build context. Do not place artifacts or credentials in `web/` or commit them alongside deployment configuration.

| Purpose | Files or directories |
| --- | --- |
| Coordinate and REF lookup | `data/reference/hg38/`, with `hg38.chr25.fa` and `hg38.chr25.fa.fai` side by side. Reuse an existing verified directory, or follow the [GRCh38 preparation instructions](README.md#prepare-a-checkout-with-no-reference-files). |
| Cohort search | `data/experiments/clinvar_k562_10000/cohort/variants.tsv` and `data/alphagenome_v2/downstream/ag1_ag2_10000_offline/inference/scores.tsv`. If you publish a subset, filter both TSVs to the same cases. |
| Example graphs | Place each compatible `result.v3.json` at `cache/variants/<key>/result.v3.json`, preserving its original key directory and cache schema version `3`. Alternatively, provide the AG1 and AG2 raw artifacts in the cohort layout expected by the backend. A working raw-artifact lookup does not need a separate JSON cache entry. |

If you use raw cohort artifacts, preserve the directory layout used by `epigenome_lens/query.py`: the AG2 `complete.json` is under `data/alphagenome_v2/campaigns/ag1_manifest_10000_20261113T104100Z/jobs/<case>/` and its `raw` path must resolve on the VPS. The AG1 raw directory is under `data/experiments/clinvar_k562_10000/run_v1/jobs/<case>/attempt_*/raw/`. Copy the files referenced by each `pair.json` along with it, not just the manifest.

The TSVs are loaded at startup. After adding or replacing them, run `docker restart epigenome-lens-api` and check that `/api/status` reports the expected cohort size. Only `result.v3.json` entries with schema version `3` are read; legacy JSON files are not migrated or rewritten. Compatible JSON cache entries are read on request and do not require a restart. Neither change requires an image rebuild.

A successful status response or a search hit does not prove that tracks are available. Select at least one public example that has either a compatible JSON cache entry or both required raw artifacts. The cohort search can expose entries without graphs, so restrict the TSVs themselves if you want only a subset to be discoverable.

### Seven-day derived-cache retention

A cache image built with the seven-day policy treats `cache/variants/<key>/result.v3.json` as expired 168 hours after its filesystem modification time, even before it is physically deleted. A Git or Vercel deployment does not upgrade the executing cache image or install or enable the timer. Confirm the image and maintenance timer separately before relying on expiration or deletion. Reading an entry does not extend its lifetime. Keep durable public examples as approved cohort artifacts rather than relying on this cache. The API mount remains read-only. The separate maintenance command deletes only expired regular v3 result files in canonical variant directories; it does not follow symlinks or delete raw artifacts, legacy files, reference data, RPC memos, or directories.

Run a dry run as the deploy user before enabling deletion. The same command with `--apply` deletes eligible files; avoid running it while another process is replacing cache entries.

```bash
python3 -B -m epigenome_lens.cache_lifecycle --cache-dir "$PWD/cache"
```

To schedule hourly deletion, install the supplied **user** service and timer from the repository root. Set `EPIGENOME_LENS_CACHE_DIR` to the writable host path mounted read-only at `/cache`, not to a data or RPC memo directory. Run under the deploy user that owns the cache. For checkouts with spaces in the path, keep these values quoted in the environment file.

```bash
install -d -m 0700 "$HOME/.config/epigenome-lens"
install -d "$HOME/.config/systemd/user"
printf 'EPIGENOME_LENS_DIR="%s"\nEPIGENOME_LENS_CACHE_DIR="%s"\n' "$PWD" "$PWD/cache" \
  > "$HOME/.config/epigenome-lens/cache-prune.env"
install -m 0644 deploy/epigenome-lens-cache-prune.{service,timer} "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now epigenome-lens-cache-prune.timer
systemctl --user list-timers epigenome-lens-cache-prune.timer
```

The user systemd manager must stay running for the timer to run while the deploy user is logged out. If required, have the VPS administrator configure user lingering. Check the pruning log with `journalctl --user -u epigenome-lens-cache-prune.service`.

## 3. Configure the loopback Nginx proxy

Reuse an existing Nginx installation if available. Keep unrelated sites and listeners intact. For a fresh Ubuntu installation, the following installs Nginx without starting its packaged default site on port `80`. If a service-start policy already exists, use that policy instead of overwriting it.

```bash
sudo apt-get update
(
  set -eu
  policy=/usr/sbin/policy-rc.d
  if sudo test -e "$policy" || sudo test -L "$policy"; then
    printf '%s\n' 'A service-start policy already exists; review it before installing.' >&2
    exit 1
  fi
  tmp=$(mktemp)
  trap 'rm -f -- "$tmp"' EXIT
  printf '%s\n' '#!/bin/sh' \
    'case "$1" in nginx|nginx.service) exit 101 ;; esac' 'exit 0' > "$tmp"
  sudo install -o root -g root -m 0755 "$tmp" "$policy"
  trap 'sudo unlink "$policy"; rm -f -- "$tmp"' EXIT
  sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
    apt-get install -y --no-install-recommends nginx
  default_site=/etc/nginx/sites-enabled/default
  if [ -L "$default_site" ] &&
     [ "$(readlink -f "$default_site")" = /etc/nginx/sites-available/default ]; then
    sudo unlink "$default_site"
  fi
)
```

For a new listener, make sure `127.0.0.1:8781` is available. Install the [loopback configuration](nginx-loopback.conf) into Nginx's `http` context. If the destination already exists, compare and back up the installed file before applying the update. In the `map` block, use your exact Vercel production origin, including `https://` but no path or trailing slash. The checked-in value is already correct for production.

```bash
sudo install -m 0644 deploy/nginx-loopback.conf \
  /etc/nginx/conf.d/epigenome-lens.conf
sudoedit /etc/nginx/conf.d/epigenome-lens.conf
sudo nginx -t && sudo systemctl enable --now nginx && sudo systemctl reload nginx
curl -fsS http://127.0.0.1:8781/api/status
```

The proxy accepts only `/api/status`, `/api/suggest`, and `/api/query`. It accepts the configured production `Origin` or an omitted `Origin`, then sends a loopback `Host` and clears `Origin` before forwarding. Nginx does not cache these responses or forward `X-AlphaGenome-Key` to Python. An unapproved `Origin` should return `403`, and paths outside the allowlist should return `404`. Verify this local proxy before publishing a tunnel route.

## 4. Publish the API through Cloudflare Tunnel

Install `cloudflared` on the **VPS host** using the [official Cloudflare package instructions](https://pkg.cloudflare.com/). On Ubuntu, if the Cloudflare APT source is not configured yet, use the signed stable repository:

```bash
(
  set -eu
  keyring=/etc/apt/keyrings/cloudflared.gpg
  tmp=$(mktemp)
  trap 'rm -f -- "$tmp"' EXIT
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o "$tmp"
  sudo install -d -m 0755 /etc/apt/keyrings
  sudo install -m 0644 "$tmp" "$keyring"
  printf 'deb [arch=%s signed-by=%s] https://pkg.cloudflare.com/cloudflared any main\n' \
    "$(dpkg --print-architecture)" "$keyring" |
    sudo tee /etc/apt/sources.list.d/cloudflared.list >/dev/null
)
sudo apt-get update
sudo apt-get install --no-install-recommends cloudflared
```

1. In the [Cloudflare dashboard](https://dash.cloudflare.com/?to=/:account/tunnels), open **Networking -> Tunnels** and create a [remotely managed tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/get-started/create-remote-tunnel/), for example `epigenome-lens-api-prod`. The tunnel name is independent of its DNS hostname.
2. Choose the Linux connector instructions and run the dashboard's `sudo cloudflared service install` command on the VPS. Check `systemctl is-active cloudflared` and wait for the dashboard to show a healthy connector. Keep the token out of Git, logs, and chat. If it is exposed, [rotate the token and disconnect existing connections](https://developers.cloudflare.com/tunnel/reference/tunnel-tokens/#rotate-a-token) before registering the replacement. Running a plain Docker connector would put `127.0.0.1` in the connector's own network namespace; this guide uses the host service instead.
3. In the tunnel's **Routes -> Add route -> Published application**, select your Cloudflare-managed domain, choose the `cache` subdomain, and leave **Path** blank. Set the service type to **HTTP** and the URL to `127.0.0.1:8781`. The public address remains **HTTPS**; only the final hop to loopback Nginx is HTTP.

Test Nginx and the **public API hostname** directly before testing Vercel. Substitute a public example you actually deployed, or omit `--example` to check status only:

```bash
API_BASE=https://cache.epigenome-lens.cc
FRONTEND_ORIGIN=https://epigenome-lens.cc
EXAMPLE_RSID=rs75527207

python3 deploy/smoke_api.py http://127.0.0.1:8781 "$API_BASE" \
  --origin "$FRONTEND_ORIGIN" --example "$EXAMPLE_RSID"
```

Confirm the reported cohort size matches what you deployed. The smoke test requires uncached JSON responses, `live_available: false`, and non-empty AG2 tracks for the example. It sends no credentials and never requests live computation.

## 5. Connect the Vercel frontend and test the full path

The production [external rewrite](https://vercel.com/docs/routing/rewrites#rewrites-to-external-origins) is already in [`vercel.json`](../vercel.json). Neither the Vercel rewrite nor the Cloudflare Tunnel route changes when the Python module moves. For a different deployment, replace the destination hostname rather than adding a competing rule. Preserve the static `web/` output and keep `/api/` in the destination path:

```json
{
  "rewrites": [
    { "source": "/api/status", "destination": "https://cache.epigenome-lens.cc/api/status" },
    { "source": "/api/suggest", "destination": "https://cache.epigenome-lens.cc/api/suggest" },
    { "source": "/api/query", "destination": "https://cache.epigenome-lens.cc/api/query" }
  ]
}
```

If you changed `vercel.json`, redeploy from the project's configured production branch. An in-place backend upgrade using the existing hostname does not require a new Vercel build. Verify the rewrite by testing the **Vercel frontend hostname**, not the Cloudflare hostname:

```bash
python3 deploy/smoke_api.py "$FRONTEND_ORIGIN" \
  --origin "$FRONTEND_ORIGIN" --example "$EXAMPLE_RSID"
```

Open a deployed example in the browser to confirm the graph renders. If the Vercel smoke test reports a Cloudflare challenge, follow the steps below; rebuilding the container or redeploying the same rewrite will not resolve it.

### Troubleshooting

| Symptom | What to check |
| --- | --- |
| Public API returns `502`, but loopback Nginx returns `200` | Check connector health and the route's origin: **HTTP** `127.0.0.1:8781`, not `https://127.0.0.1:8781`. |
| Public API works directly, but the Vercel URL returns `403` with [`cf-mitigated: challenge`](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/) | The Cloudflare security policy is challenging the Vercel server-to-server request. See the dashboard steps below. |
| `/api/status` works, but an example `POST` reaches Nginx and returns `403` | Check that the exact production frontend `Origin` is in the Nginx map, that it has no trailing slash, and that Nginx has reloaded the config. A preview URL will not match the production origin. |
| Vercel returns `404` for `/api/status` | Check that the running deployment includes the rewrite and the destination still contains `/api/`. If Nginx received the request, check its route allowlist. |
| An example is searchable but has no graph | Check the variant key, requested cell type, and schema version for the JSON cache, or verify the corresponding AG1 and AG2 raw artifacts. The TSVs alone cannot provide tracks. |

#### Resolve a Cloudflare challenge on the Vercel rewrite

1. Copy the `cf-ray` from the client that received the `403`. Cloudflare may challenge one client even if another passes; for example, compare the smoke test with `curl -sS -D - -o /dev/null "$FRONTEND_ORIGIN/api/status"`. In the Cloudflare dashboard for the zone, use **Security Events** to find the product and rule that issued the challenge.
2. Adjust only the matching rule or product, if supported. Scope any exception to the public API hostname and the three paths exposed by Nginx. For this deployment the scope is:

   ```text
   (http.host eq "cache.epigenome-lens.cc" and
    http.request.uri.path in {"/api/status" "/api/suggest" "/api/query"})
   ```

   Use [the product-specific options](https://developers.cloudflare.com/waf/feature-interoperability/). For example, edit the condition of a custom challenge rule to exclude this scope, or use a narrowly scoped Skip rule if the product supports it. Regular Bot Fight Mode cannot be skipped with a custom rule. Do not disable protection for the entire zone to fix this rewrite.
3. Repeat the Vercel smoke test and verify an example graph in the browser. Changing a Cloudflare security rule does not require restarting Nginx, `cloudflared`, or the container.
