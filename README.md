# Epigenome Lens

[Epigenome Lens](https://epigenome-lens.cc/) displays precomputed variant results and, when live lookup is available, lets users run a manual AlphaGenome 2 query with their own key. It is for non-commercial research, not clinical decision-making or model training. See the [AlphaGenome usage guidance](https://www.alphagenomedocs.com/faqs.html#what-terms-of-use-apply-and-is-commercial-access-available) and [project license](LICENSE).

## Use the public site

1. On **[epigenome-lens.cc](https://epigenome-lens.cc/)**, search for `rs75527207` to view a cached AG2 graph. `rs752281590` is a cached example with an AG1 comparison. No key or login is required for cached data.
2. For a supported cache miss (a reference-verified human GRCh38 SNV in an approved cell-line preset), **Cache + BYOK Live** indicates that manual lookup is available. On the miss card, set your own AlphaGenome key for the page and select **Run AG2 BYOK Query**. To obtain a key, use the provider's [getting started guide](https://www.alphagenomedocs.com/getting_started.html); this project does not issue or share keys. If live lookup is off or the variant is unsupported, the app remains usable for keyless search and cached results.
3. **Live AG2 BYOK · Result not stored** identifies a new live result. It contains observed AG2 histone and ATAC tracks, not an AG1 prediction or a frozen MLP score. Opening, reloading, or going back to a result URL performs a cache-only lookup; it does not rerun live inference.

The app keeps the key in page memory, not browser storage. It sends the key only with an explicitly requested live query. Clearing or changing the key, or navigating away, cancels pending work where the connection allows; it does not revoke the key or undo completed provider calls. Do not paste a key into a query, URL, screenshot, issue, or chat.

The [legacy Vercel URL](https://epigenome-lens-web.vercel.app/) is a **cache-only** alias, even when live BYOK is on for the canonical site.

## Develop, test, and operate

| Task | Start here |
| --- | --- |
| Understand the complete browser → Vercel → Cloudflare → VPS deployment | [Production runbook](deploy/PRODUCTION_RUNBOOK.md) |
| Understand API requests, errors, eligibility, and credential handling | [BYOK API contract](deploy/BYOK_CONTRACT.md) |
| Run local synthetic checks or keyless production smoke tests | [Test guide](tests/README.md) |
| Install the cache-only backend and public GRCh38 reference | [Cache VPS setup](deploy/VPS_DEPLOYMENT.md), [reference setup](deploy/README.md) |
| Prepare, verify, enable, or close the live worker | [BYOK release controls](deploy/BYOK_RELEASE.md) |
| Reproduce a separate Access-protected staging test | [Staging runbook](deploy/BYOK_STAGING.md) |

`main` is the production source branch. The static frontend is in `web/`, Vercel functions are in `api/` and `lib/`, and the Python query engine is in `epigenome_lens/`. Versioned deployment scripts and templates are in `deploy/`. The cache and BYOK run as separate VPS services; a Git push updates Vercel but does not replace either VPS container. Production data, cache artifacts, installed runtime files, and credentials are not in Git.
