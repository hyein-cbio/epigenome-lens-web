const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const KEY = 'synthetic-key-for-byok-test';
const app = readFileSync(join(__dirname, '../web/app.js'), 'utf8').replace(/\nboot\(\);\s*$/, '');
const liveBody = { allow_live: true, async_mode: false };
const cacheMiss = {
  status: 'cache_miss', live_available: true,
  variant: { chrom: 'chr1', pos: 1, ref: 'A', alt: 'C', condition: 'EFO:0002067' },
};
const liveQueryVariant = { chrom: 'chr1', pos: 101, ref: 'A', alt: 'C', condition: 'EFO:0002067' };
const liveCacheMiss = { ...cacheMiss, variant: liveQueryVariant };

function harness({ reply = () => ({ status: 'ok' }), protocol = 'https:', stubSuggestions = true } = {}) {
  const requests = [];
  const notices = [];
  const session = new Map();
  const nodes = new Map([['condition-select', {
    value: 'EFO:0002067', options: [{ value: 'EFO:0002067' }],
  }]]);
  const context = vm.createContext({
    AbortController,
    location: { protocol },
    document: { getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, {});
      return nodes.get(id);
    } },
    sessionStorage: { getItem: (name) => session.get(name), setItem: (name, value) => session.set(name, value) },
    async fetch(path, options) {
      requests.push({ path, options });
      const result = await reply(path, options);
      return { ok: !(result.http >= 400), status: result.http || 200, json: async () => result };
    },
    record: (...items) => notices.push(items),
  });
  const run = (source) => vm.runInContext(source, context);
  run(app);
  const renderCacheMissCard = context.showCacheMissCard;
  if (stubSuggestions) context.hideSuggest = () => {};
  run(`
    stopPolling = () => {};
    showLoading = () => {};
    showError = (message) => record('error', message);
    showCacheMissCard = () => record('cache miss');
    focusKeyEditor = () => record('focus');
    refreshStatus = () => {};
    syncByokUi = () => {};
  `);
  return { context, run, requests, notices, session, enable: () => run('serverStatus = { live_mode: "byok", live_available: true };'),
    setKey: () => run(`tabApiKey = ${JSON.stringify(KEY)}`), restoreCacheMissCard: () => { context.showCacheMissCard = renderCacheMissCard; } };
}

test('production gateway carries the key only on the separate live path', async () => {
  const h = harness();
  h.run('serverStatus = { live_mode: "byok", live_available: true, live_via_gateway: true, live_manual_only: true, live_profile: "ag2_k562" };');
  h.setKey();
  assert.equal(h.run(`canOfferLive(${JSON.stringify({ ...liveCacheMiss, live_available: false })})`), true);
  assert.equal(h.run(`canOfferLive(${JSON.stringify({ ...liveCacheMiss, variant: { ...liveQueryVariant, condition: 'EFO:0000000' } })})`), false);
  await h.run(`apiPost('/api/query', ${JSON.stringify({ ...liveQueryVariant, ...liveBody })}, { apiKey: tabApiKey })`);
  await h.run(`apiPost('/api/query', ${JSON.stringify({ ...liveQueryVariant, allow_live: false, async_mode: false })})`);
  assert.deepEqual(h.requests.map(r => r.path), ['/api/byok/live', '/api/query']);
  assert.equal(h.requests[0].options.headers['X-AlphaGenome-Key'], KEY);
  assert.equal(h.requests[0].options.headers['X-Client-Session'], undefined);
  assert.equal(h.requests[1].options.headers['X-AlphaGenome-Key'], undefined);
});

test('only advertised dropdown presets are offered in the expanded profile', () => {
  const h = harness();
  const html = readFileSync(join(__dirname, '../web/index.html'), 'utf8');
  const menu = html.match(/<select id="condition-select"[^>]*>([\s\S]*?)<\/select>/)[1];
  const ids = [...menu.matchAll(/<option value="([^"]+)"/g)].map(match => match[1]);
  assert.equal(ids.length, 9);
  assert.equal(new Set(ids).size, 9);
  assert.ok(ids.every(id => /^EFO:[0-9]{7}$/.test(id)));
  assert.doesNotMatch(html, /custom-condition-input/);
  h.run(`serverStatus = { live_mode: 'byok', live_available: true, live_via_gateway: true,
    live_manual_only: true, live_profile: 'ag2_reference', live_conditions: ${JSON.stringify(ids)} };`);
  for (const condition of ids) {
    const miss = {...liveCacheMiss, variant: {...liveQueryVariant, condition}};
    assert.equal(h.run(`canOfferLive(${JSON.stringify(miss)})`), true, condition);
  }
  const unknown = {...liveCacheMiss, variant: {...liveQueryVariant, condition: 'EFO:0000000'}};
  assert.equal(h.run(`canOfferLive(${JSON.stringify(unknown)})`), false);
  h.run(`serverStatus.live_conditions = ['EFO:0002067'];`);
  const unapproved = {...liveCacheMiss, variant: {...liveQueryVariant, condition: 'EFO:0001187'}};
  assert.equal(h.run(`canOfferLive(${JSON.stringify(unapproved)})`), false);
});

test('obsolete custom links do not silently query a different cell line', () => {
  const h = harness();
  h.context.URLSearchParams = URLSearchParams;
  h.run(`runTextQuery = (text, { condition, allowLive }) => record('lookup', text, condition, allowLive);`);
  h.run(`location.search = '?q=CFTR&condition=UBERON%3A0002107'; loadFromUrl();`);
  assert.match(h.notices.at(-1)[1], /condition that is no longer selectable/);
  assert.equal(h.requests.length, 0);
  h.run(`location.search = '?q=CFTR&condition=EFO%3A0001187'; loadFromUrl();`);
  assert.deepEqual(h.notices.at(-1), ['lookup', 'CFTR', 'EFO:0001187', false]);
  assert.equal(h.run('getSelectedCondition()'), 'EFO:0001187');
});

function themeHarness() {
  const makeTarget = () => ({
    attributes: {},
    listeners: new Map(),
    addEventListener(name, listener) {
      if (!this.listeners.has(name)) this.listeners.set(name, []);
      this.listeners.get(name).push(listener);
    },
    setAttribute(name, value) { this.attributes[name] = value; },
    focus() {},
  });
  const options = ['light', 'dark', 'system'].map((themeChoice) => ({
    ...makeTarget(),
    dataset: { themeChoice },
  }));
  const trigger = makeTarget();
  const settings = { open: true };
  const editor = {};
  let editorReset = false;
  const menu = Object.assign(makeTarget(), {
    hidden: true,
    querySelectorAll: () => options,
    querySelector: () => options.find((option) => option.attributes['aria-checked'] === 'true'),
  });
  const picker = { contains: (target) => target === trigger || target === menu || options.includes(target) };
  const nodes = new Map([
    ['theme-toggle', trigger],
    ['theme-menu', menu],
    ['theme-picker', picker],
    ['byok-settings', settings],
    ['byok-header-editor', { firstElementChild: editor }],
  ]);
  const document = {
    documentElement: { dataset: {} },
    activeElement: null,
    getElementById: (id) => nodes.get(id) || null,
    querySelectorAll: (selector) => selector === '.theme-option' ? options : [],
    addEventListener() {},
  };
  const context = vm.createContext({
    document,
    window: { matchMedia: () => null },
    localStorage: { getItem: () => null, setItem() {} },
  });
  const run = (source) => vm.runInContext(source, context);
  run(app);
  context.resetKeyEditor = (target) => { editorReset = target === editor; };
  context.syncByokUi = () => {};
  run('initTheme()');
  const click = (target) => {
    for (const listener of target.listeners.get('click') || []) listener({ target, stopPropagation() {} });
  };
  return { menu, settings, trigger, click, get editorReset() { return editorReset; } };
}

test('opening the theme menu closes the BYOK popover and resets the editor', () => {
  const h = themeHarness();
  h.click(h.trigger);
  assert.equal(h.settings.open, false);
  assert.equal(h.editorReset, true);
  assert.equal(h.menu.hidden, false);
});

test('cache requests and GETs do not attach a saved key', async () => {
  const h = harness();
  h.enable();
  h.setKey();
  await h.run(`apiPost('/api/query', { query: 'rs1', allow_live: false }, { apiKey: tabApiKey })`);
  await h.run(`apiGet('/api/suggest?q=rs1')`);
  assert.equal(h.requests.length, 2);
  assert.equal(JSON.stringify(h.requests).includes(KEY), false);
  assert.equal([...h.session.values()].includes(KEY), false);
});

test('auto-live does not send a second request on a cache hit', async () => {
  const h = harness({ reply: () => ({ status: 'ok', variant: cacheMiss.variant, ag2: { tracks_bundle: {} } }) });
  h.enable();
  h.setKey();
  h.run(`
    byId('auto-live').checked = true;
    clearFeedback = () => {};
    updateUrl = () => {};
    renderWorkspace = () => record('render');
  `);
  await h.run(`runTextQuery('rs1')`);
  assert.equal(h.requests.length, 1);
  assert.equal(JSON.stringify(h.requests).includes(KEY), false);
  assert.deepEqual(h.notices, [['render']]);
});

test('cache miss remains keyless without a configured key, even with auto-live checked', async () => {
  const h = harness({ reply: () => cacheMiss });
  h.enable();
  h.run(`byId('auto-live').checked = true`);
  await h.run(`runTextQuery('rs1')`);
  await h.run(`runVariantQuery({ chrom: 'chr1', pos: 1, ref: 'A', alt: 'C', allowLive: true })`);
  assert.equal(h.requests.length, 1);
  assert.equal(JSON.parse(h.requests[0].options.body).allow_live, false);
  assert.deepEqual(h.notices, [['cache miss'], ['focus']]);
});

test('auto-live sends a key only after a miss, and only in the live request header', async () => {
  const h = harness({ reply: (_path, options) => JSON.parse(options.body).allow_live ? { http: 429 } : cacheMiss });
  h.enable();
  h.setKey();
  h.run(`byId('auto-live').checked = true`);
  await h.run(`runTextQuery('rs1')`);
  await new Promise(setImmediate);
  assert.equal(h.requests.length, 2);
  const [lookup, live] = h.requests;
  assert.equal(JSON.stringify(lookup).includes(KEY), false);
  assert.equal(live.path, '/api/query');
  assert.equal(live.options.headers['X-AlphaGenome-Key'], KEY);
  assert.deepEqual(JSON.parse(live.options.body), {
    chrom: 'chr1', pos: 1, ref: 'A', alt: 'C', condition: 'EFO:0002067', ...liveBody,
  });
  assert.equal(live.options.redirect, 'error');
  assert.equal(live.options.cache, 'no-store');
  assert.deepEqual(h.notices, [['error', 'Live query rate limit reached. Try again later.']]);
});

test('mock BYOK requires manual action and only sends a synthetic key', async () => {
  const mockKey = 'synthetic-byok-frontend-fixture';
  const h = harness({ reply: (_path, options) => JSON.parse(options.body).allow_live ? { http: 429 } : cacheMiss });
  h.run('serverStatus = { live_mode: "byok", live_available: true, byok_mock: true }');
  h.setKey();
  await assert.rejects(h.run(`apiPost('/api/query', ${JSON.stringify(liveBody)}, { apiKey: tabApiKey })`));
  assert.equal(h.requests.length, 0);
  h.run(`tabApiKey = ${JSON.stringify(mockKey)}; byId('auto-live').checked = true;`);
  await h.run(`runTextQuery('rs1')`);
  assert.equal(h.requests.length, 1);
  assert.equal(JSON.stringify(h.requests[0]).includes(mockKey), false);
  assert.deepEqual(h.notices, [['cache miss']]);
  await h.run(`runVariantQuery({ chrom: 'chr1', pos: 1, ref: 'A', alt: 'C', allowLive: true })`);
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1].options.headers['X-AlphaGenome-Key'], mockKey);
  assert.equal(h.requests[1].options.body.includes(mockKey), false);
});

test('the AG2 BYOK profile is manual-only and refuses the mock key format', async () => {
  const h = harness({ reply: () => cacheMiss });
  h.run('serverStatus = { live_mode: "byok", live_available: true, live_manual_only: true, live_profile: "ag2_k562" }');
  h.run('tabApiKey = "synthetic-byok-frontend-fixture"');
  await assert.rejects(h.run(`apiPost('/api/query', ${JSON.stringify(liveBody)}, { apiKey: tabApiKey })`));
  assert.equal(h.requests.length, 0);
  h.run('tabApiKey = "local-fixture-not-a-provider-key"; byId("auto-live").checked = true;');
  await h.run(`runTextQuery('rs1')`);
  assert.equal(h.requests.length, 1);
  assert.equal(h.requests[0].options.headers['X-AlphaGenome-Key'], undefined);
});

test('history and explicitly cache-only variants never auto-run', async () => {
  const h = harness({ reply: () => cacheMiss });
  h.enable();
  h.setKey();
  h.run(`byId('auto-live').checked = true`);
  await h.run(`runTextQuery('rs1', { fromHistory: true })`);
  await h.run(`runVariantQuery({ chrom: 'chr1', pos: 1, ref: 'A', alt: 'C', allowLive: false })`);
  assert.equal(h.requests.length, 2);
  assert.equal(JSON.stringify(h.requests).includes(KEY), false);
  assert.deepEqual(h.notices, [['cache miss'], ['cache miss']]);
});

test('HTTP, legacy mode, async mode and non-query endpoints refuse key-bearing requests', async () => {
  const insecure = harness({ protocol: 'http:' });
  insecure.enable();
  insecure.setKey();
  await assert.rejects(insecure.run(`apiPost('/api/query', ${JSON.stringify(liveBody)}, { apiKey: tabApiKey })`));
  assert.equal(insecure.requests.length, 0);
  const h = harness();
  h.setKey();
  h.run('serverStatus = { live_available: true }');
  await assert.rejects(h.run(`apiPost('/api/query', ${JSON.stringify(liveBody)}, { apiKey: tabApiKey })`));
  h.enable();
  await assert.rejects(h.run(`apiPost('/api/query', { allow_live: true, async_mode: true }, { apiKey: tabApiKey })`));
  await assert.rejects(h.run(`apiPost('/api/other', ${JSON.stringify(liveBody)}, { apiKey: tabApiKey })`));
  assert.equal(h.requests.length, 0);
});

test('an alternate BYOK status flag enables a normal synchronous success', async () => {
  const h = harness();
  h.run('serverStatus = { byok_enabled: true, live_available: true }');
  h.setKey();
  const result = await h.run(`apiPost('/api/query', ${JSON.stringify(liveBody)}, { apiKey: tabApiKey })`);
  assert.equal(result.status, 'ok');
  assert.equal(h.requests[0].options.headers['X-AlphaGenome-Key'], KEY);
});

function liveResult() {
  return {
    status: 'ok',
    variant: { ...liveQueryVariant, rsid: 'rs123' },
    condition: { curie: 'EFO:0002067', label: 'K562' },
    cache: {
      tier: 'live_cached', elapsed_seconds: 1.25,
      rpc: { attempts: 4, succeeded: 4, retries: 0, failed: 0, cache_hits: 0 },
    },
    cross_check: { has_discrepancy: false, ag1_supported: true, summary: 'Concordant', diverging_labels: [] },
    thresholds: {},
    ag2: {
      tracks_bundle: {
        tracks: [{
          id: 'h3k27ac-observed', mark: 'H3K27ac', kind: 'histone', imputation_mode: 'observed',
          bin_ref: 0.2, bin_alt: 0.4, bin_delta: 0.2, bin_rel_pct: 100, bin_rel_ge_1pct: true,
        }],
        variant_bin: { start: 0, end: 200 },
        provenance: { api_version: 'v2', sdk_version: '1.0', model_version: 'test-model' },
      },
      top_perturbed: [],
    },
  };
}

function workspaceDom(h) {
  const elements = new Map();
  const createElement = (tagName) => {
    let ownText = '';
    const children = [];
    const node = {
      tagName,
      children,
      dataset: {},
      listeners: new Map(),
      className: '',
      classList: {
        add() {},
        remove() {},
        toggle() {},
      },
      append(...items) { children.push(...items); },
      replaceChildren(...items) {
        children.length = 0;
        ownText = '';
        this.append(...items);
      },
      setAttribute() {},
      addEventListener(name, listener) {
        if (!this.listeners.has(name)) this.listeners.set(name, []);
        this.listeners.get(name).push(listener);
      },
    };
    Object.defineProperty(node, 'textContent', {
      get: () => ownText + children.map((child) => child.textContent).join(''),
      set: (value) => {
        ownText = String(value ?? '');
        children.length = 0;
      },
    });
    return node;
  };
  const document = {
    title: '',
    getElementById(id) {
      if (!elements.has(id)) {
        const node = createElement('div');
        if (id === 'condition-select') {
          node.options = [{ value: 'EFO:0002067' }];
          node.value = 'EFO:0002067';
        }
        elements.set(id, node);
      }
      return elements.get(id);
    },
    createElement,
    querySelectorAll: () => [],
    querySelector: () => null,
  };
  h.context.document = document;
  h.run('drawTracksCanvas = () => {}');
  return { document, elements };
}

function assertLiveWorkspace(dom) {
  assert.equal(dom.elements.get('workspace').hidden, false);
  assert.match(dom.document.title, /rs123 \(A>C\) · K562 · Epigenome Lens/);
  assert.match(dom.elements.get('telemetry-banner').textContent, /chr1:101/);
  assert.match(dom.elements.get('telemetry-banner').textContent, /Live Query \(1.25s\) · 4 API calls · 4 ok · Cached/);
  assert.match(dom.elements.get('ag2-summary-callout').textContent, /1 of 1 evaluable observed K562 channels show/);
  assert.equal(dom.elements.get('ag2-summary-cards').children.length, 1);
  assert.match(dom.elements.get('ag2-summary-cards').textContent, /H3K27ac/);
  assert.match(dom.elements.get('provenance-panel').textContent, /AG2 Run Provenance/);
}

test('manual live confirmation after a cache miss renders the successful response', async () => {
  const responses = [liveCacheMiss, liveResult()];
  const h = harness({ reply: () => responses.shift() });
  h.enable();
  h.setKey();
  const dom = workspaceDom(h);
  h.run(`
    makeKeyEditor = () => document.createElement('div');
    showFeedback = (card) => {
      const findButton = (node) => {
        if (node.id === 'confirm-live-query-btn') return node;
        for (const child of node.children) {
          const found = findButton(child);
          if (found) return found;
        }
        return null;
      };
      globalThis.confirmedButton = findButton(card);
      record('cache miss card');
    };
    clearFeedback = () => {};
    updateUrl = () => {};
  `);
  h.restoreCacheMissCard();
  await h.run(`runTextQuery('rs1', { allowLive: false })`);
  h.run(`globalThis.confirmedButton.listeners.get('click')[0]()`);
  await new Promise(setImmediate);
  assert.equal(h.requests.length, 2);
  assert.deepEqual(JSON.parse(h.requests[0].options.body), {
    query: 'rs1', condition: liveQueryVariant.condition, allow_live: false, async_mode: false,
  });
  assert.equal(JSON.stringify(h.requests[0]).includes(KEY), false);
  assert.deepEqual(JSON.parse(h.requests[1].options.body), {
    ...liveQueryVariant, allow_live: true, async_mode: false,
  });
  assert.equal(h.requests[1].options.headers['X-AlphaGenome-Key'], KEY);
  assert.deepEqual(h.notices, [['cache miss card']]);
  assertLiveWorkspace(dom);
});

test('auto-live renders a successful response after the cache-miss lookup', async () => {
  const responses = [liveCacheMiss, liveResult()];
  const h = harness({ reply: () => responses.shift() });
  h.enable();
  h.setKey();
  const dom = workspaceDom(h);
  h.run(`
    byId('auto-live').checked = true;
    clearFeedback = () => {};
    updateUrl = () => {};
  `);
  await h.run(`runTextQuery('rs1')`);
  await new Promise(setImmediate);
  assert.equal(h.requests.length, 2);
  assert.deepEqual(JSON.parse(h.requests[0].options.body), {
    query: 'rs1', condition: liveQueryVariant.condition, allow_live: false, async_mode: false,
  });
  assert.equal(JSON.stringify(h.requests[0]).includes(KEY), false);
  assert.deepEqual(JSON.parse(h.requests[1].options.body), {
    ...liveQueryVariant, allow_live: true, async_mode: false,
  });
  assert.equal(h.requests[1].options.headers['X-AlphaGenome-Key'], KEY);
  assertLiveWorkspace(dom);
});

test('live errors, queued payloads and reflected keys are not surfaced to the UI', async () => {
  for (const response of [{ http: 502, message: KEY }, { status: 'queued', job_id: KEY }, { status: 'ok', nested: [KEY] }]) {
    const h = harness({ reply: () => response });
    h.enable();
    h.setKey();
    await h.run(`runVariantQuery({ chrom: 'chr1', pos: 1, ref: 'A', alt: 'C', allowLive: true })`);
    assert.equal(h.requests.length, 1);
    assert.deepEqual(h.notices, [['error', 'Live query failed. Verify your AlphaGenome API key or try again later.']]);
  }
});

test('clearing the key aborts an in-flight browser request and reports a cancellation', async () => {
  const h = harness({ reply: (_path, { signal }) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  }) });
  h.enable();
  h.setKey();
  h.context.document.querySelectorAll = () => [];
  h.run(`el = (_tag, text) => text; showFeedback = (message) => record('status', message);`);
  const pending = h.run(`runVariantQuery({ ...${JSON.stringify(liveQueryVariant)}, allowLive: true })`);
  assert.equal(h.requests.length, 1);
  const { signal } = h.requests[0].options;
  assert.equal(signal.aborted, false);
  h.run('clearTabApiKey()');
  await pending;
  assert.equal(signal.aborted, true);
  assert.deepEqual(h.notices, [['status', 'Live query canceled in this tab.']]);
});

test('new navigation aborts the live request and discards a late response even if fetch resolves', async () => {
  let replyToLive;
  const h = harness({ reply: (_path, options) => JSON.parse(options.body).allow_live
    ? new Promise((resolve) => { replyToLive = resolve; }) : cacheMiss });
  h.enable();
  h.setKey();
  const pending = h.run(`runVariantQuery({ ...${JSON.stringify(liveQueryVariant)}, allowLive: true })`);
  const { signal } = h.requests[0].options;
  await h.run(`runTextQuery('rs1', { allowLive: false })`);
  assert.equal(signal.aborted, true);
  assert.equal(h.requests[1].options.signal, undefined);
  replyToLive({ status: 'ok', variant: liveQueryVariant });
  await pending;
  assert.deepEqual(h.notices, [['cache miss']]);
});

test('Clear immediately prevents another live query from reusing the key', async () => {
  const h = harness();
  h.enable();
  h.setKey();
  h.context.document.querySelectorAll = () => [];
  h.run('clearTabApiKey()');
  await h.run(`runVariantQuery({ chrom: 'chr1', pos: 1, ref: 'A', alt: 'C', allowLive: true })`);
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.notices, [['focus']]);
});

test('fetchSuggestions discards out-of-order stale responses and respects hideSuggest', async () => {
  const pending = [];
  const h = harness({
    stubSuggestions: false,
    reply: (path) => new Promise((resolve) => pending.push({ path, resolve })),
  });
  const dom = workspaceDom(h);
  h.context.clearTimeout = clearTimeout;

  const first = h.run(`fetchSuggestions('rs12')`);
  const second = h.run(`fetchSuggestions('rs1234')`);
  assert.equal(pending.length, 2);

  // Resolve newer query first
  pending[1].resolve({
    variants: [{ rsid: 'rs1234', genes: ['CFTR'], chrom: 'chr7', pos: 100, ref: 'A', alt: 'G' }],
  });
  await second;
  assert.equal(dom.elements.get('suggest-box').hidden, false);
  assert.match(dom.elements.get('suggest-box').textContent, /rs1234/);

  // Stale first query resolves later -> must NOT overwrite box
  pending[0].resolve({
    variants: [{ rsid: 'rs1200', genes: ['OLD'], chrom: 'chr1', pos: 50, ref: 'C', alt: 'T' }],
  });
  await first;
  assert.match(dom.elements.get('suggest-box').textContent, /rs1234/);
  assert.doesNotMatch(dom.elements.get('suggest-box').textContent, /rs1200/);

  // hideSuggest invalidates an in-flight response.
  const third = h.run(`fetchSuggestions('rs99')`);
  h.run(`hideSuggest()`);
  assert.equal(dom.elements.get('suggest-box').hidden, true);
  pending[2].resolve({
    variants: [{ rsid: 'rs9999', genes: ['LATE'], chrom: 'chr2', pos: 80, ref: 'G', alt: 'A' }],
  });
  await third;
  assert.equal(dom.elements.get('suggest-box').hidden, true);
});

test('input immediately invalidates suggestions before the next debounce fires', async () => {
  const replies = new Map();
  const h = harness({
    stubSuggestions: false,
    reply: (path) => new Promise((resolve) => replies.set(path, resolve)),
  });
  const { document } = workspaceDom(h);
  document.addEventListener = () => {};
  h.context.window = { addEventListener() {} };
  const timers = new Map();
  h.context.setTimeout = (callback, delay) => {
    const id = Symbol();
    timers.set(id, { callback, delay });
    return id;
  };
  h.context.clearTimeout = (id) => timers.delete(id);
  h.run('bindEvents()');
  const input = document.getElementById('query-input');
  const box = document.getElementById('suggest-box');
  const edit = (value) => {
    input.value = value;
    input.listeners.get('input')[0]();
  };
  const fireDebounce = () => {
    assert.equal(timers.size, 1);
    const [[id, { callback, delay }]] = timers;
    assert.equal(delay, 140);
    timers.delete(id);
    return callback();
  };
  const reply = (q) => replies.get(`/api/suggest?q=${q}`)({ genes: [{ gene: q, count: 1 }] });

  edit('OLD');
  const stale = fireDebounce();
  edit('NEW');
  edit('NEWEST');
  reply('OLD');
  await stale;
  assert.equal(box.hidden, true);
  assert.equal(box.children.length, 0);
  assert.deepEqual(h.requests.map((r) => r.path), ['/api/suggest?q=OLD']);

  const latest = fireDebounce();
  reply('NEWEST');
  await latest;
  assert.equal(box.hidden, false);
  assert.match(box.textContent, /NEWEST/);

  edit('');
  assert.equal(box.hidden, true);
  assert.equal(box.children.length, 0);
  await fireDebounce();
  assert.deepEqual(h.requests.map((r) => r.path), ['/api/suggest?q=OLD', '/api/suggest?q=NEWEST']);
});

test('apiGet and non-live apiPost surface clean HTTP errors for non-JSON error pages', async () => {
  const h = harness();
  h.context.fetch = async () => ({
    ok: false,
    status: 502,
    json: async () => { throw new SyntaxError('Unexpected token <'); },
  });
  await assert.rejects(h.run(`apiGet('/api/status')`), /HTTP 502/);
  await assert.rejects(
    h.run(`apiPost('/api/query', { query: 'rs1', allow_live: false })`),
    (err) => err.message === 'HTTP 502' && err.status === 502 && err.payload === null,
  );

  // 200 with corrupt JSON also fails cleanly
  h.context.fetch = async () => ({
    ok: true,
    status: 200,
    json: async () => { throw new SyntaxError('Unexpected end of JSON'); },
  });
  await assert.rejects(h.run(`apiGet('/api/status')`), /Invalid JSON response \(HTTP 200\)/);
});

test('responseContainsKey detects leaked keys in strings, nested arrays, and object keys while ignoring numeric arrays', () => {
  const h = harness();
  assert.equal(h.run(`responseContainsKey({ ref: Array.from({ length: 1000 }, (_, i) => i * 0.1), ok: true }, ${JSON.stringify(KEY)})`), false);
  assert.equal(h.run(`responseContainsKey({ a: [1, 2, { b: ['prefix-' + ${JSON.stringify(KEY)} + '-suffix'] }] }, ${JSON.stringify(KEY)})`), true);
  assert.equal(h.run(`responseContainsKey({ deep: { [${JSON.stringify(KEY)}]: 1 } }, ${JSON.stringify(KEY)})`), true);
  assert.equal(h.run(`responseContainsKey(null, ${JSON.stringify(KEY)})`), false);
});

test('classifyObservedSummary, formatRelPct, and parsePositivePage handle exact and boundary cases', () => {
  const h = harness();
  // formatRelPct boundary where exact flag is false even though rounded pct is 1.0
  assert.equal(h.run(`formatRelPct(null, null)`), 'n/a (REF = 0)');
  assert.equal(h.run(`formatRelPct(1.0, false)`), '<1% (rounds to +1%)');
  assert.equal(h.run(`formatRelPct(-1.0, false)`), '<1% (rounds to -1%)');
  assert.equal(h.run(`formatRelPct(2.5, true)`), '+2.5%');

  const cls = h.run(`classifyObservedSummary([
    { mark: 'A', bin_delta: 0.2, bin_rel_pct: 5.0, bin_rel_ge_1pct: true },
    { mark: 'B', bin_delta: 0.01, bin_rel_pct: 1.0, bin_rel_ge_1pct: false },
    { mark: 'C', bin_delta: 0.02, bin_rel_pct: 1.0 },
    { mark: 'D', bin_delta: 0.3, bin_rel_pct: null, bin_rel_ge_1pct: null },
    { mark: 'E', bin_delta: 0, bin_rel_pct: null, bin_rel_ge_1pct: null },
  ])`);
  assert.equal(cls.ge1.length, 1);
  assert.equal(cls.lt1.length, 1);
  assert.equal(cls.boundaryAmbiguous.length, 1);
  assert.equal(cls.na.length, 2);
  assert.equal(cls.naNonzero.length, 1);

  for (const [raw, expected] of [
    [null, 1], ['', 1], ['0', 1], ['-3', 1], ['1.5', 1], ['abc', 1], ['999999999999999999999', 1], [' 4 ', 4], [2, 2],
  ]) {
    assert.equal(h.run(`parsePositivePage(${JSON.stringify(raw)})`), expected, String(raw));
  }
});

test('dismissing missing track notice preserves non-K562 condition in URL', () => {
  const h = harness();
  const dom = workspaceDom(h);
  const urlUpdates = [];
  h.context.recordUrl = (params, opts) => urlUpdates.push({ params, opts });
  h.run(`
    updateUrl = (params, opts) => recordUrl(params, opts);
    currentPayload = {
      variant: { chrom: 'chr7', pos: 117587806, ref: 'G', alt: 'C', condition: 'EFO:0001187' },
      ag2: { tracks_bundle: { tracks: [], variant_bin: { start: 117587800, end: 117588000 } } },
    };
    missingTrackNotice = 'missing-channel-id';
    renderFocusedEvidenceBar();
  `);
  const bar = dom.elements.get('focused-track-evidence');
  assert.equal(bar.hidden, false);
  const dismissBtn = bar.children.find((c) => c.tagName === 'button');
  dismissBtn.listeners.get('click')[0]();
  assert.equal(urlUpdates.length, 1);
  assert.equal(urlUpdates[0].params.condition, 'EFO:0001187');
  assert.equal(urlUpdates[0].opts.replace, true);
  assert.equal(bar.hidden, true);
});

test('byok-canary.js validates code/key formats, guards concurrent preflight, checks Cache-Control tokens, and clears on pagehide', async () => {
  const canarySrc = readFileSync(join(__dirname, '../web/byok-canary.js'), 'utf8');
  const makeElem = (extra = {}) => {
    const listeners = new Map();
    return {
      value: '',
      hidden: false,
      disabled: false,
      textContent: '',
      listeners,
      addEventListener(name, fn) {
        if (!listeners.has(name)) listeners.set(name, []);
        listeners.get(name).push(fn);
      },
      querySelector() { return this._button; },
      ...extra,
    };
  };
  const readyBtn = makeElem();
  const readyForm = makeElem({ _button: readyBtn });
  const runForm = makeElem({ hidden: true });
  const codeInput = makeElem();
  const keyInput = makeElem();
  const output = makeElem();
  const windowListeners = new Map();
  const fetchCalls = [];
  let fetchHandler = async () => ({ ok: true, status: 200, headers: new Headers({ 'Cache-Control': 'private, NO-STORE' }), json: async () => ({ preflight_ok: true, live_profile: 'ag2_k562', live_available: false }) });

  const ctx = vm.createContext({
    AbortController,
    AbortSignal,
    Headers,
    document: {
      getElementById(id) {
        return { ready: readyForm, run: runForm, code: codeInput, key: keyInput, result: output }[id];
      },
    },
    window: {
      addEventListener(name, fn) {
        if (!windowListeners.has(name)) windowListeners.set(name, []);
        windowListeners.get(name).push(fn);
      },
    },
    fetch: async (url, opts) => {
      fetchCalls.push({ url, opts });
      return fetchHandler(url, opts);
    },
  });
  vm.runInContext(canarySrc, ctx);

  const submit = async (form) => {
    for (const fn of form.listeners.get('submit') || []) {
      await fn({ preventDefault() {} });
    }
  };

  // Invalid code format rejected locally
  codeInput.value = 'not-a-hex-code';
  await submit(readyForm);
  assert.equal(fetchCalls.length, 0);
  assert.match(output.textContent, /temporary canary access code/);

  // Case-insensitive NO-STORE passes; closed canary keeps run hidden
  const validCode = 'ab'.repeat(32);
  codeInput.value = validCode;
  await submit(readyForm);
  assert.equal(fetchCalls.length, 1);
  assert.equal(runForm.hidden, true);
  assert.match(output.textContent, /PASS.*canary is closed/);

  // Substring false-positive cache-control header fails
  fetchHandler = async () => ({
    ok: true, status: 200,
    headers: new Headers({ 'Cache-Control': 'no-store-fake' }),
    json: async () => ({ preflight_ok: true, live_profile: 'ag2_k562', live_available: true }),
  });
  codeInput.value = validCode;
  await submit(readyForm);
  assert.match(output.textContent, /NOT READY — Response lacked no-store/);

  // In-flight ready submit guard prevents concurrent duplicate preflight
  let resolveSlow;
  fetchHandler = () => new Promise((resolve) => { resolveSlow = resolve; });
  codeInput.value = validCode;
  const firstPending = submit(readyForm);
  codeInput.value = 'bad';
  await submit(readyForm); // ignored while checking === true
  assert.equal(fetchCalls.length, 3);
  resolveSlow({
    ok: true, status: 200,
    headers: new Headers({ 'Cache-Control': 'private, no-store' }),
    json: async () => ({ preflight_ok: true, live_profile: 'ag2_k562', live_available: true }),
  });
  await firstPending;
  assert.equal(runForm.hidden, false);

  // Synthetic mock key rejected locally without fetching
  keyInput.value = 'synthetic-byok-not-allowed';
  await submit(runForm);
  assert.equal(fetchCalls.length, 3);
  assert.match(output.textContent, /Key format rejected locally/);

  // One real attempt succeeds and locks out a second attempt
  fetchHandler = async () => ({
    ok: true, status: 200,
    headers: new Headers({ 'Cache-Control': 'no-store' }),
    json: async () => ({
      status: 'ok',
      ag2: { tracks_bundle: { tracks: [{ id: 't1' }, { id: 't2' }] } },
      cache: { tier: 'byok_live', api_calls: 2, rpc: { retries: 0 } },
    }),
  });
  keyInput.value = 'placeholder-valid-key-format-12345';
  await submit(runForm);
  assert.equal(fetchCalls.length, 4);
  assert.equal(runForm.hidden, true);
  assert.match(output.textContent, /PASS — real AG2 canary; 2 tracks, 2 RPCs/);

  // Second run attempt is ignored
  keyInput.value = 'placeholder-valid-key-format-12345';
  await submit(runForm);
  assert.equal(fetchCalls.length, 4);

  // pagehide clears inputs and aborts lifecycle controller
  codeInput.value = 'leftover';
  keyInput.value = 'leftover';
  for (const fn of windowListeners.get('pagehide') || []) fn();
  assert.equal(codeInput.value, '');
  assert.equal(keyInput.value, '');
});
