const { join } = require('node:path');
const { expect, test } = require('@playwright/test');

const BYOK_STATUS = { live_available: true, live_mode: 'byok' };
const ASSETS = new Map([['/', 'index.html'], ['/app.js', 'app.js'], ['/styles.css', 'styles.css']]);
test.use({ serviceWorkers: 'block' });

function makeTrack(id, mark, { kind = 'histone', imp = 'observed', core = true, delta = 0.25, bins = 128 } = {}) {
  const ref = Array.from({ length: bins }, (_, i) => Number((0.4 + (i % 5) * 0.05).toFixed(4)));
  const alt = ref.map((v) => Number((v + delta).toFixed(4)));
  const del = ref.map(() => delta);
  return {
    id, kind, mark, assay: kind === 'atac' ? 'ATAC-seq' : 'Histone ChIP-seq',
    imputation_mode: imp, endedness: 'single', core, resolution_bp: 128,
    bin_ref: 0.5, bin_alt: 0.5 + delta, bin_delta: delta,
    bin_rel_pct: Number(((delta / 0.5) * 100).toFixed(3)), bin_rel_ge_1pct: Math.abs(delta / 0.5) >= 0.01,
    peak_delta: delta, peak_pos: 8192, max_signal: 1.0, ref, alt, delta: del,
  };
}

function makeVariantPayload({
  chrom = 'chr7', pos = 117587806, ref = 'G', alt = 'C',
  condition = 'EFO:0002067', label = 'K562', rsid = 'rs75527207',
  discordant = false, withFineAtac = true, tier = 'cohort_cache',
} = {}) {
  const tracks = [
    makeTrack('histone:H3K27ac:observed:single:0', 'H3K27ac', { delta: 0.35 }),
    makeTrack('histone:H3K4me3:observed:single:1', 'H3K4me3', { delta: -0.15 }),
  ];
  if (withFineAtac) {
    tracks.push(makeTrack('atac:ATAC:observed:single:0', 'ATAC', { kind: 'atac', delta: 0.1 }));
  }
  const scores = condition === 'EFO:0002067' && !tier.startsWith('byok_') ? {
    screen_enhancer_overlap: { ref: 0.2, alt: 0.4, delta: 0.2, ref_positive: true, alt_positive: true },
    screen_promoter_overlap: { ref: 0.1, alt: 0.12, delta: 0.02, ref_positive: false, alt_positive: false },
    rechip_bivalent_overlap: { ref: 0.1, alt: 0.5, delta: 0.4, ref_positive: false, alt_positive: true },
  } : null;
  const fineAtac = withFineAtac ? {
    start: pos - 513, end: pos + 511, resolution_bp: 4,
    ref: Array(256).fill(0.5), alt: Array(256).fill(0.6), delta: Array(256).fill(0.1),
  } : null;
  return {
    status: 'ok',
    variant: {
      key: `${chrom}_${pos}_${ref}_${alt}`, chrom, pos, ref, alt, condition, condition_label: label,
      rsid, genes: ['CFTR'],
    },
    condition: { curie: condition, label, mlp_applicable: Boolean(scores) },
    sequence_context: { chrom, pos, ref, left_flank: 'ACGTACGTAC', right_flank: 'TGCATGCATG' },
    thresholds: {
      screen_enhancer_overlap: 0.15,
      screen_promoter_overlap: 0.4,
      rechip_bivalent_overlap: 0.35,
    },
    cache: {
      tier, cache_hit: tier !== 'byok_live', api_calls: tier === 'byok_live' ? 2 : 0,
      rpc: { attempts: tier === 'byok_live' ? 2 : 0, succeeded: tier === 'byok_live' ? 2 : 0, retries: 0, failed: 0, cache_hits: 0 },
    },
    ag2: {
      scores,
      tracks_bundle: {
        context: { chrom, start: pos - 8193, end: pos + 8191 },
        variant_bin: { start: Math.floor((pos - 1) / 200) * 200, end: Math.floor((pos - 1) / 200) * 200 + 200 },
        bin_bp: 128, n_bins: 128, tracks, fine_atac: fineAtac,
        provenance: { api_version: 'v2', sdk_version: '2.0.0', model_version: 'ALL_FOLDS', condition, track_policy: 'observed' },
      },
      top_perturbed: tracks.map(({ id, mark, kind, imputation_mode, bin_ref, bin_alt, bin_delta, bin_rel_pct, bin_rel_ge_1pct, peak_delta }) => ({
        id, mark, kind, imputation_mode, bin_ref, bin_alt, bin_delta, bin_rel_pct, bin_rel_ge_1pct, peak_delta,
      })),
    },
    cross_check: discordant ? {
      ag1_checked: true, ag1_supported: true, has_discrepancy: true,
      threshold_discrepancy: true, track_discrepancy: true,
      diverging_labels: [{ label: 'rechip_bivalent_overlap' }],
      diverging_tracks: [{ mark: 'H3K27ac' }],
      summary: 'Discrepancy detected: 1 chromatin threshold call differs; opposite direction on H3K27ac.',
    } : {
      ag1_checked: !tier.startsWith('byok_'), ag1_supported: !tier.startsWith('byok_'),
      has_discrepancy: false, summary: 'Concordant',
    },
    ag1: discordant ? {
      scores: {
        screen_enhancer_overlap: { ref: 0.2, alt: 0.4, delta: 0.2, ref_positive: true, alt_positive: true },
        screen_promoter_overlap: { ref: 0.1, alt: 0.12, delta: 0.02, ref_positive: false, alt_positive: false },
        rechip_bivalent_overlap: { ref: 0.1, alt: 0.2, delta: 0.1, ref_positive: false, alt_positive: false },
      },
      comparison_tracks: [{
        kind: 'histone', mark: 'H3K27ac', opposite_ge1pct: true, ag2_rel_pct: 70, ag1_rel_pct: -20,
        ag2_delta: Array(128).fill(0.35), ag1_delta: Array(128).fill(-0.1),
      }],
    } : null,
  };
}

async function openApp(page, { status = BYOK_STATUS, protocol = 'https', host = 'epigenome-lens.test', urlPath = '', apiHandler = null, expectedPill = null } = {}) {
  const origin = `${protocol}://${host}`;
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin) {
      if (apiHandler) {
        const handled = await apiHandler(route, request, url);
        if (handled) return;
      }
      if (request.method() === 'GET') {
        if (url.pathname === '/api/status') return route.fulfill({ json: status });
        const asset = ASSETS.get(url.pathname);
        if (asset) return route.fulfill({ path: join(__dirname, '../web', asset) });
      }
    }
    await route.abort();
    throw new Error(`Unexpected browser request: ${request.method()} ${url.origin}${url.pathname}`);
  });
  await page.goto(origin + urlPath);
  const ready = protocol === 'https' && status.live_available;
  await expect(page.locator('#api-status-pill')).toHaveText(expectedPill || (ready ? 'Cache + BYOK Live' : 'Cache Only'));

  const keyPanel = page.locator('#byok-header-editor');
  return {
    themeButton: page.locator('#theme-toggle'),
    themeMenu: page.locator('#theme-menu'),
    keyButton: page.locator('#byok-settings > summary'),
    keyPanel,
    keyInput: keyPanel.getByLabel('AlphaGenome API key'),
  };
}

test('mouse switches popovers and a theme choice receives the real click', async ({ page }) => {
  const { themeButton, themeMenu, keyButton, keyPanel, keyInput } = await openApp(page);
  await keyButton.click();
  await keyInput.fill('synthetic draft with spaces');
  await keyInput.press('Enter');
  await expect(keyPanel.getByRole('alert')).toBeVisible();
  await keyPanel.getByRole('button', { name: 'Show' }).click();
  await expect(keyInput).toHaveAttribute('type', 'text');

  await themeButton.click();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'true');
  await expect(keyPanel).toBeHidden();
  await themeMenu.getByRole('menuitemradio', { name: 'Dark theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(themeButton).toBeFocused();

  await themeButton.click();
  await keyButton.click();
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'false');
  await expect(keyInput).toHaveValue('');
  await expect(keyInput).toHaveAttribute('type', 'password');
  await expect(keyPanel.getByRole('button', { name: 'Show' })).toHaveAttribute('aria-pressed', 'false');
  await expect(keyPanel.getByRole('alert')).toBeHidden();
  await expect(keyPanel.getByRole('button', { name: 'Clear' })).toBeDisabled();
});

test('keyboard switches popovers and Escape restores focus without clearing the saved key', async ({ page }) => {
  const { themeButton, themeMenu, keyButton, keyPanel, keyInput } = await openApp(page);
  await keyButton.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('Tab');
  await expect(keyInput).toBeFocused();
  await keyInput.fill('synthetic-page-key');
  await page.keyboard.press('Enter');
  await expect(page.locator('#auto-live')).toBeEnabled();

  await themeButton.press('ArrowDown');
  await expect(keyPanel).toBeHidden();
  await expect(themeMenu.getByRole('menuitemradio', { name: 'System theme' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toBeFocused();

  await page.keyboard.press('Enter');
  await expect(themeMenu).toBeVisible();
  await keyButton.press('Enter');
  await expect(themeMenu).toBeHidden();
  await expect(keyPanel.getByRole('status')).toHaveText('Key set for this page.');
  await page.keyboard.press('Tab');
  await expect(keyInput).toBeFocused();
  await keyInput.fill('synthetic-replacement-draft');
  await page.keyboard.press('Escape');
  await expect(keyPanel).toBeHidden();
  await expect(keyButton).toBeFocused();
  await page.keyboard.press('Space');
  await expect(keyInput).toHaveValue('');
  await expect(page.locator('#auto-live')).toBeEnabled();
});

test('Escape dismisses the theme menu from both the trigger and outside the popover', async ({ page }) => {
  const { themeButton, themeMenu, keyButton } = await openApp(page);
  await themeButton.click();
  await expect(themeButton).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'false');
  await expect(themeButton).toBeFocused();

  await themeButton.click();
  await page.keyboard.press('Shift+Tab');
  await expect(keyButton).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(themeMenu).toBeHidden();
  await expect(keyButton).toBeFocused();
});

test('closing and reopening the key popover in the same task discards drafts', async ({ page }) => {
  const { keyButton, keyInput } = await openApp(page);
  await keyButton.click();
  for (const dismissWith of ['summary', 'Escape', 'outside click']) {
    await keyInput.fill('synthetic-unsaved-draft');
    // Do not give the browser time to dispatch a queued <details> toggle event.
    const snapshot = await keyInput.evaluate((input, action) => {
      const settings = input.closest('details');
      const summary = settings.querySelector('summary');
      if (action === 'summary') summary.click();
      else if (action === 'outside click') document.getElementById('query-input').click();
      else input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      const closed = !settings.open;
      summary.click();
      return { closed, reOpened: settings.open, draft: input.value };
    }, dismissWith);
    expect(snapshot, dismissWith).toEqual({ closed: true, reOpened: true, draft: '' });
  }
});

test('opening the header key editor from code closes the theme menu and focuses key entry', async ({ page }) => {
  const { themeButton, themeMenu, keyInput } = await openApp(page);
  await themeButton.click();
  await page.evaluate(() => focusKeyEditor());
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'false');
  await expect(keyInput).toBeFocused();
});

for (const [label, options] of [
  ['cache-only', { status: { live_available: false } }],
  ['HTTP', { protocol: 'http' }],
]) {
  test(`${label} keeps key entry and auto-live disabled`, async ({ page }) => {
    const { themeButton, themeMenu, keyButton, keyInput } = await openApp(page, options);
    await keyButton.click();
    await expect(keyInput).toBeDisabled();
    await expect(page.locator('#auto-live')).toBeDisabled();
    await themeButton.click();
    await expect(keyInput).toBeHidden();
    await expect(themeMenu).toBeVisible();
  });
}

test('discordant variant renders AG2 first, collapses AG1 by default, and toggles AG1 inspector', async ({ page }) => {
  const payload = makeVariantPayload({ discordant: true, rsid: 'rs752281590' });
  await openApp(page, {
    apiHandler: async (route, request, url) => {
      if (url.pathname === '/api/query' && request.method() === 'POST') {
        await route.fulfill({ json: payload });
        return true;
      }
      return false;
    },
  });

  await page.locator('#query-input').fill('rs752281590');
  await page.locator('#submit-btn').click();
  await expect(page.locator('#workspace')).toBeVisible();
  await expect(page.locator('#ag2-summary-cards .ag2-sum-card')).toHaveCount(3);
  await expect(page.locator('#ag1-discrepancy-section')).toBeVisible();
  await expect(page.locator('#ag1-disc-body')).toBeHidden();

  await page.locator('#ag1-disc-toggle').click();
  await expect(page.locator('#ag1-disc-body')).toBeVisible();
  await expect(page.locator('#ag1-disc-toggle')).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('#ag1-score-diff-table')).toContainText('reChIP Bivalent');

  // Focusing an evidence track updates URL and shows evidence bar; Show all tracks resets it
  await page.locator('.evidence-jump-btn').first().click();
  await expect(page.locator('#focused-track-evidence')).toBeVisible();
  await expect(page).toHaveURL(/track=histone/);
  await page.locator('#clear-evidence-focus-btn').click();
  await expect(page.locator('#focused-track-evidence')).toBeHidden();
  await expect(page).not.toHaveURL(/track=/);
});

test('histone-only cell line canvas hover maps rows accurately even on ATAC 4 bp zoom and resets on mouseleave', async ({ page }) => {
  const payload = makeVariantPayload({
    condition: 'EFO:0003042', label: 'H1-hESC', withFineAtac: false, tier: 'byok_live', rsid: null,
  });
  await openApp(page, {
    urlPath: '?chrom=chr7&pos=117587806&ref=G&alt=C&condition=EFO%3A0003042&track=nonexistent',
    apiHandler: async (route, request, url) => {
      if (url.pathname === '/api/query' && request.method() === 'POST') {
        await route.fulfill({ json: payload });
        return true;
      }
      return false;
    },
  });

  await expect(page.locator('#workspace')).toBeVisible();
  // Missing-track notice shown; dismissing preserves H1-hESC condition in URL
  await expect(page.locator('#focused-track-evidence')).toContainText('Channel Unavailable');
  await page.locator('#focused-track-evidence button', { hasText: 'Dismiss' }).click();
  await expect(page.locator('#focused-track-evidence')).toBeHidden();
  await expect(page).toHaveURL(/condition=EFO%3A0003042/);
  await expect(page).not.toHaveURL(/track=/);

  // Switch to ATAC 4 bp zoom even though fine_atac is null (H1-hESC has histone tracks only)
  await page.locator('[data-zoom="fine"]').click();
  const canvas = page.locator('#tracks-canvas');
  const box = await canvas.boundingBox();
  // Row 0 is y=[26..92), Row 1 (H3K4me3) is y=[92..158)
  await page.mouse.move(box.x + 200, box.y + 120);
  await expect(page.locator('#track-hover-readout')).toContainText('H3K4me3 @ chr7:');

  // Leaving canvas resets hover readout back to default hint
  await page.mouse.move(box.x - 10, box.y - 10);
  await expect(page.locator('#track-hover-readout')).toContainText('Hover tracks to inspect coordinates and values');
});

test('cache miss to manual BYOK live query sends key only on live route and never stores it in Web Storage', async ({ page }) => {
  const liveKey = 'placeholder-browser-byok-key-123456';
  const requests = [];
  const miss = {
    status: 'cache_miss',
    live_available: false,
    variant: { chrom: 'chr7', pos: 117587806, ref: 'G', alt: 'C', condition: 'EFO:0001187', condition_label: 'HepG2' },
    condition: { curie: 'EFO:0001187', label: 'HepG2', mlp_applicable: false },
    locus: { chrom: 'chr7', pos: 117587806, ref: 'G', left_flank: 'ACGTACGTAC', right_flank: 'TGCATGCATG' },
  };
  const livePayload = makeVariantPayload({
    condition: 'EFO:0001187', label: 'HepG2', tier: 'byok_live', rsid: null,
  });

  await openApp(page, {
    host: 'epigenome-lens.cc',
    status: { live_available: false },
    expectedPill: 'Cache + BYOK Live',
    apiHandler: async (route, request, url) => {
      if (url.pathname === '/api/byok/status' && request.method() === 'GET') {
        await route.fulfill({
          json: {
            live_available: true, live_mode: 'byok', live_manual_only: true, live_via_gateway: true,
            live_profile: 'ag2_reference', live_conditions: ['EFO:0002067', 'EFO:0001187'],
          },
        });
        return true;
      }
      if (url.pathname === '/api/status' && request.method() === 'GET') {
        await route.fulfill({ json: { live_available: false } });
        return true;
      }
      if (url.pathname === '/api/query' && request.method() === 'POST') {
        requests.push({ path: url.pathname, headers: request.headers(), body: request.postDataJSON() });
        await route.fulfill({ json: miss });
        return true;
      }
      if (url.pathname === '/api/byok/live' && request.method() === 'POST') {
        requests.push({ path: url.pathname, headers: request.headers(), body: request.postDataJSON() });
        await route.fulfill({ json: livePayload });
        return true;
      }
      return false;
    },
  });

  await expect(page.locator('#api-status-pill')).toHaveText('Cache + BYOK Live');
  await page.locator('#condition-select').selectOption('EFO:0001187');
  await page.locator('#query-input').fill('chr7:117587806 G>C');
  await page.locator('#submit-btn').click();

  await expect(page.locator('#confirm-live-query-btn')).toHaveText('Set an API key to run live');
  const inlineInput = page.locator('#feedback-area .byok-key-input');
  await inlineInput.fill(liveKey);
  await page.locator('#feedback-area .byok-save').click();
  await expect(page.locator('#confirm-live-query-btn')).toHaveText('Run AG2 BYOK Query');

  await page.locator('#confirm-live-query-btn').click();
  await expect(page.locator('#workspace')).toBeVisible();
  await expect(page.locator('#telemetry-banner')).toContainText('Live AG2 BYOK · Result not stored');
  await expect(page.locator('#mlp-scores-section')).toBeHidden();

  expect(requests.map((r) => r.path)).toEqual(['/api/query', '/api/byok/live']);
  expect(requests.map((r) => r.body.condition)).toEqual(['EFO:0001187', 'EFO:0001187']);
  expect(requests[0].headers['x-alphagenome-key']).toBeUndefined();
  expect(requests[1].headers['x-alphagenome-key']).toBe(liveKey);
  expect(requests[1].headers['x-client-session']).toBeUndefined();

  const stored = await page.evaluate(() => ({
    local: JSON.stringify(localStorage),
    session: JSON.stringify(sessionStorage),
  }));
  expect(stored.local).not.toContain(liveKey);
  expect(stored.session).not.toContain(liveKey);
});

function holdSuggestResponse() {
  let release;
  const ready = new Promise((resolve) => { release = resolve; });
  return { ready, release };
}

async function controlSuggestions(page) {
  await page.clock.install({ time: new Date('2026-01-01T00:00:00Z') });
  await page.clock.pauseAt(new Date('2026-01-01T01:00:00Z'));
  await page.evaluate(() => {
    // Observe completion after the app has parsed the mock response and handled it.
    const fetchSuggestions = window.fetchSuggestions;
    window.suggestionUpdates = new Map();
    window.fetchSuggestions = (query) => {
      const update = fetchSuggestions(query);
      window.suggestionUpdates.set(query, update);
      return update;
    };
  });
  return {
    async advanceToRequest(query, ms = 140) {
      await Promise.all([
        page.waitForRequest((request) => {
          const url = new URL(request.url());
          return url.pathname === '/api/suggest' && url.searchParams.get('q') === query;
        }),
        page.clock.runFor(ms),
      ]);
    },
    waitForUpdate: (query) => page.evaluate((q) => window.suggestionUpdates.get(q).then(() => {}), query),
  };
}

test('editing and deleting input invalidate stale suggestions during debounce', async ({ page }) => {
  const old = holdSuggestResponse();
  const cleared = holdSuggestResponse();
  const responses = new Map([['rs12', old.ready], ['rs1234', null], ['rs99', cleared.ready]]);
  const requests = [];
  await openApp(page, {
    apiHandler: async (route, request, url) => {
      if (url.pathname !== '/api/suggest' || request.method() !== 'GET') return false;
      const q = url.searchParams.get('q');
      requests.push(q);
      if (!responses.has(q)) throw new Error(`Unexpected suggestion request: ${q}`);
      await responses.get(q);
      await route.fulfill({ json: { variants: [{ rsid: q, genes: [], chrom: 'chr1', pos: 100, ref: 'A', alt: 'G' }] } });
      return true;
    },
  });
  const suggestions = await controlSuggestions(page);
  const input = page.locator('#query-input');
  const box = page.locator('#suggest-box');

  await input.fill('rs12');
  await suggestions.advanceToRequest('rs12');
  await input.fill('rs123');
  await page.clock.runFor(60);
  await input.fill('rs1234');
  old.release();
  await suggestions.waitForUpdate('rs12');
  await expect(box).toBeHidden();
  await expect(box).toBeEmpty();

  await page.clock.runFor(139);
  expect(await page.evaluate(() => [...window.suggestionUpdates.keys()])).toEqual(['rs12']);
  await suggestions.advanceToRequest('rs1234', 1);
  await suggestions.waitForUpdate('rs1234');
  await expect(box.locator('.suggest-item')).toHaveCount(1);
  await expect(box).toContainText('rs1234');
  await expect(box).toBeVisible();

  await input.fill('rs99');
  await expect(box).toBeEmpty();
  await suggestions.advanceToRequest('rs99');
  await input.fill('');
  cleared.release();
  await suggestions.waitForUpdate('rs99');
  await expect(box).toBeHidden();
  await expect(box).toBeEmpty();
  await page.clock.runFor(140);
  expect(requests).toEqual(['rs12', 'rs1234', 'rs99']);
});

test('gene matches paginate cleanly and stale suggest responses never reopen after submit', async ({ page }) => {
  const variants = Array.from({ length: 65 }, (_, i) => ({
    rsid: `rs${1000 + i}`, chrom: 'chr7', pos: 117500000 + i * 10, ref: 'A', alt: 'G', threshold_discordant: i === 0,
  }));
  const pending = holdSuggestResponse();

  await openApp(page, {
    apiHandler: async (route, request, url) => {
      if (url.pathname === '/api/suggest' && request.method() === 'GET') {
        await pending.ready;
        await route.fulfill({ json: { genes: [{ gene: 'CFTR', count: 65, discordant: 1 }], variants: [], locus: null } });
        return true;
      }
      if (url.pathname === '/api/query' && request.method() === 'POST') {
        await route.fulfill({ json: { status: 'gene_matches', gene: 'CFTR', variants } });
        return true;
      }
      return false;
    },
  });

  const suggestions = await controlSuggestions(page);
  const input = page.locator('#query-input');
  await input.fill('CFTR');
  await suggestions.advanceToRequest('CFTR');
  await input.press('Enter');
  await expect(page.locator('#gene-match-grid .gene-match-btn')).toHaveCount(60);
  await expect(page.locator('#gene-page-label')).toHaveText('Page 1 of 2');

  pending.release();
  await suggestions.waitForUpdate('CFTR');
  await expect(page.locator('#suggest-box')).toBeHidden();
  await expect(page.locator('#suggest-box')).toBeEmpty();
  await page.clock.resume();

  // Navigate to page 2 and back to page 1
  await page.locator('#gene-next-btn').click();
  await expect(page.locator('#gene-match-grid .gene-match-btn')).toHaveCount(5);
  await expect(page.locator('#gene-page-label')).toHaveText('Page 2 of 2');
  await expect(page).toHaveURL(/page=2/);

  await page.locator('#gene-prev-btn').click();
  await expect(page.locator('#gene-match-grid .gene-match-btn')).toHaveCount(60);
  await expect(page).not.toHaveURL(/page=/);
});

const K562 = 'EFO:0002067';
const HEPG2 = 'EFO:0001187';
const COHORT_EXAMPLES = [
  { rsid: 'rs75527207', chrom: 'chr7', pos: 117587806, ref: 'G', alt: 'C', genes: ['CFTR'] },
  { rsid: 'rs752281590', chrom: 'chr3', pos: 47200000, ref: 'A', alt: 'G', genes: ['ITPR1'] },
];
const COHORT_MATCHES = Array.from({ length: 61 }, (_, i) => ({
  rsid: `rs${1000 + i}`, chrom: 'chr7', pos: 117500000 + i * 10, ref: 'A', alt: 'G',
}));

function cacheOnlyLookup({ chrom, pos, ref, alt }) {
  return { chrom, pos, ref, alt, condition: K562, allow_live: false, async_mode: false };
}

async function openCohortApp(page, { miss = false } = {}) {
  const requests = [];
  const controls = await openApp(page, {
    status: { ...BYOK_STATUS, examples: COHORT_EXAMPLES },
    apiHandler: async (route, request, url) => {
      if (url.pathname === '/api/suggest' && request.method() === 'GET') {
        await route.fulfill({ json: { genes: [], variants: [], locus: null } });
        return true;
      }
      if (!['/api/query', '/api/byok/live'].includes(url.pathname) || request.method() !== 'POST') return false;
      const body = request.postDataJSON();
      requests.push({ path: url.pathname, body, key: request.headers()['x-alphagenome-key'] });
      const { chrom, pos, ref, alt, condition } = body;
      const label = condition === HEPG2 ? 'HepG2' : 'K562';
      if (url.pathname === '/api/byok/live' || body.allow_live) {
        await route.fulfill({ status: 500, json: { message: 'Unexpected live query in cohort shortcut test' } });
      } else if (body.query === 'CFTR') {
        // The API echoes the search condition even though the gene index is K562-only.
        await route.fulfill({ json: {
          status: 'gene_matches', gene: 'CFTR', condition, condition_label: label, variants: COHORT_MATCHES,
        } });
      } else {
        const variant = [...COHORT_EXAMPLES, ...COHORT_MATCHES].find((v) => v.pos === pos);
        const payload = (miss || condition !== K562) ? {
          status: 'cache_miss', live_available: true,
          variant: { chrom, pos, ref, alt, condition, condition_label: label },
        } : makeVariantPayload({ chrom, pos, ref, alt, condition, label, rsid: variant?.rsid });
        await route.fulfill({ json: payload });
      }
      return true;
    },
  });
  return { ...controls, requests, condition: page.locator('#condition-select') };
}

for (const example of COHORT_EXAMPLES) {
  test(`K562 cohort example ${example.rsid} opens a cached result while HepG2 is selected`, async ({ page }) => {
    const { requests, condition } = await openCohortApp(page);
    await condition.selectOption(HEPG2);
    await page.locator('#example-strip').getByRole('button', { name: new RegExp(example.rsid) }).click();
    await expect(condition).toHaveValue(K562);
    await expect(page.locator('#telemetry-banner')).toContainText(example.rsid);
    await expect(page.locator('#telemetry-banner')).toContainText('From Cache');
    await expect(page).toHaveURL((url) => url.searchParams.get('pos') === String(example.pos) && !url.searchParams.has('condition'));
    expect(requests).toEqual([{ path: '/api/query', body: cacheOnlyLookup(example), key: undefined }]);
  });
}

test('K562 gene match on page two uses K562 and restores pagination and variant with Back and Forward', async ({ page }) => {
  const { requests, condition } = await openCohortApp(page);
  await condition.selectOption(HEPG2);
  const input = page.locator('#query-input');
  await input.fill('CFTR');
  await input.press('Enter');
  await expect(page.getByRole('heading', { name: /61 Cached K562 Variants/ })).toBeVisible();
  await page.locator('#gene-next-btn').click();

  const lastMatch = COHORT_MATCHES.at(-1);
  const lastButton = page.locator(`[data-rsid="${lastMatch.rsid}"]`);
  const pageLabel = page.locator('#gene-page-label');
  await expect(pageLabel).toHaveText('Page 2 of 2');
  await condition.selectOption(HEPG2);
  await lastButton.click();
  await expect(condition).toHaveValue(K562);
  await expect(page.locator('#telemetry-banner')).toContainText(lastMatch.rsid);
  await expect(page).toHaveURL((url) => url.searchParams.get('pos') === String(lastMatch.pos) && !url.searchParams.has('condition'));

  await page.goBack();
  await expect(page).toHaveURL(/\?q=CFTR&page=2$/);
  await expect(lastButton).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\?q=CFTR$/);
  await expect(pageLabel).toHaveText('Page 1 of 2');
  await page.goForward();
  await expect(pageLabel).toHaveText('Page 2 of 2');
  await condition.selectOption(HEPG2);
  await page.goForward();
  await expect(page.locator('#workspace')).toBeVisible();
  await expect(page.locator('#telemetry-banner')).toContainText(lastMatch.rsid);
  await expect(condition).toHaveValue(K562);

  expect(requests).toEqual([
    { path: '/api/query', body: { query: 'CFTR', condition: HEPG2, allow_live: false, async_mode: false }, key: undefined },
    { path: '/api/query', body: cacheOnlyLookup(lastMatch), key: undefined },
  ]);
});

test('K562 shortcut cache misses do not auto-run BYOK even with a key and auto-run enabled', async ({ page }) => {
  const { requests, condition, keyButton, keyInput } = await openCohortApp(page, { miss: true });
  await keyButton.click();
  await keyInput.fill('placeholder-k562-shortcut-key');
  await keyInput.press('Enter');
  await keyButton.click();
  const autoLive = page.locator('#auto-live');
  await autoLive.check();

  const example = COHORT_EXAMPLES[0];
  await condition.selectOption(HEPG2);
  await page.locator('#example-strip').getByRole('button', { name: /rs75527207/ }).click();
  const feedback = page.locator('#feedback-area');
  await expect(feedback).toContainText('Cache Miss · 0 API Calls Sent');
  await expect(feedback).toContainText(`K562 (${K562})`);

  await condition.selectOption(HEPG2);
  const input = page.locator('#query-input');
  await input.fill('CFTR');
  await input.press('Enter');
  const firstMatch = COHORT_MATCHES[0];
  await expect(autoLive).toBeChecked();
  await page.locator(`[data-rsid="${firstMatch.rsid}"]`).click();
  await expect(feedback).toContainText('Cache Miss · 0 API Calls Sent');
  await expect(feedback).toContainText(`K562 (${K562})`);
  await expect(condition).toHaveValue(K562);
  expect(requests).toEqual([
    { path: '/api/query', body: cacheOnlyLookup(example), key: undefined },
    { path: '/api/query', body: { query: 'CFTR', condition: HEPG2, allow_live: false, async_mode: false }, key: undefined },
    { path: '/api/query', body: cacheOnlyLookup(firstMatch), key: undefined },
  ]);
});
