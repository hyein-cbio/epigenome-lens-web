'use strict';

const byId = (id) => document.getElementById(id);
const SVG_NS = 'http://www.w3.org/2000/svg';
const integer = new Intl.NumberFormat('en-US');

const LABEL_META = {
  screen_enhancer_overlap: { name: 'SCREEN Enhancer Overlap', short: 'Enhancer' },
  screen_promoter_overlap: { name: 'SCREEN Promoter Overlap', short: 'Promoter' },
  rechip_bivalent_overlap: { name: 'reChIP Bivalent Overlap', short: 'reChIP Bivalent' },
};

let serverStatus = null;
let tabApiKey = '';
let activeLiveRequest = null;
let currentPayload = null;
let trackMode = 'overlay'; // overlay | delta | ref | alt
let trackSet = 'core'; // core | observed | all
let trackFilter = '';
let trackZoom = '16384'; // '16384' | '4096' | '1024' | 'fine'
let hoverBinFrac = null;
let hoveredTrackIdx = -1;
let suggestTimer = null;
let suggestToken = 0;
let spotlightTrackId = null;
let missingTrackNotice = null;
let activePollTimer = null;
let activeJobId = null;
let ag1Expanded = false;
let navToken = 0;
const GENE_PAGE_SIZE = 60;
const geneMatchesCache = new Map();
const DEFAULT_CONDITION = 'EFO:0002067';
const CONDITION_LABELS = {
  'EFO:0002067': 'K562',
  'EFO:0001187': 'HepG2',
  'EFO:0002784': 'GM12878',
  'EFO:0003042': 'H1-hESC',
  'EFO:0001086': 'A549',
  'EFO:0002791': 'HeLa-S3',
  'EFO:0001196': 'IMR-90',
  'EFO:0001203': 'MCF-7',
  'EFO:0002824': 'HCT116',
};
let activeCondition = DEFAULT_CONDITION;

function getConditionLabel(curie) {
  return CONDITION_LABELS[curie] || curie || 'K562';
}

function getSelectedCondition() {
  return byId('condition-select')?.value || activeCondition;
}

function syncConditionUi(curie) {
  const resolved = Object.hasOwn(CONDITION_LABELS, curie) ? curie : DEFAULT_CONDITION;
  activeCondition = resolved;
  const sel = byId('condition-select');
  const pill = byId('condition-curie-pill');
  const hint = byId('condition-scope-hint');
  if (sel) sel.value = resolved;
  const label = getConditionLabel(resolved);
  if (pill) pill.textContent = resolved;
  if (hint) {
    hint.textContent = resolved === DEFAULT_CONDITION
      ? '10k cohort cache + frozen MLP available'
      : `AG2 BYOK on supported cache misses for ${label}`;
  }
}

function parsePositivePage(raw) {
  if (raw === null || raw === undefined || raw === '') return 1;
  if (!/^[1-9][0-9]*$/.test(String(raw).trim())) return 1;
  const n = Number(raw);
  return Number.isSafeInteger(n) && n >= 1 ? n : 1;
}

function beginNavigation() {
  navToken += 1;
  cancelLiveRequest();
  stopPolling();
  return navToken;
}

// Tab-local label sent as X-Client-Session. The server does not use this
// header for quotas, authorization, or job ownership; live-query limits are per client IP.
function clientSessionId() {
  try {
    let sid = sessionStorage.getItem('epigenome_lens_client_sid');
    if (!sid) {
      sid = `tab_${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36)}`;
      sessionStorage.setItem('epigenome_lens_client_sid', sid);
    }
    return sid;
  } catch {
    return 'tab_local';
  }
}

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function svgEl(tag, attrs, text) {
  const node = document.createElementNS(SVG_NS, tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  }
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function formatSig(value, signed) {
  const display = value === 0 ? '0' : Number(value.toPrecision(7)).toString();
  return signed && value > 0 ? `+${display}` : display;
}

function formatCompact(value, signed) {
  if (value === 0) return '0';
  const abs = Math.abs(value);
  let text = abs >= 0.001 ? value.toFixed(4).replace(/\.?0+$/, '') : value.toExponential(2);
  return signed && value > 0 ? `+${text}` : text;
}

function nucleotidePair(ref, alt) {
  const wrap = el('span', undefined, 'allele-pair');
  wrap.append(
    el('span', ref, `nt nt-${ref}`),
    el('span', '→', 'allele-arrow'),
    el('span', alt, `nt nt-${alt}`),
  );
  return wrap;
}

function sequenceRibbon(seqCtx, altBase) {
  const ribbon = el('div', undefined, 'seq-ribbon');
  ribbon.title = `GRCh38 local sequence (${seqCtx.chrom}:${integer.format(seqCtx.pos)})`;
  for (const ch of seqCtx.left_flank) ribbon.append(el('span', ch, `seq-base b-${ch}`));
  const center = el('span', undefined, altBase ? 'seq-center seq-center-stacked' : 'seq-center');
  if (altBase) {
    center.append(
      el('span', seqCtx.ref, `nt nt-${seqCtx.ref}`),
      el('span', '↓', 'seq-stack-arrow'),
      el('span', altBase, `nt nt-${altBase}`),
    );
  } else {
    center.append(el('span', seqCtx.ref, `nt nt-${seqCtx.ref}`));
  }
  ribbon.append(center);
  for (const ch of seqCtx.right_flank) ribbon.append(el('span', ch, `seq-base b-${ch}`));
  return ribbon;
}

/* ── Theme (Light / Dark / System — icon-only selector) ───────────── */
const THEME_STORAGE_KEY = 'epigenome_lens_studio_theme';
const THEME_LABELS = { light: 'Light', dark: 'Dark', system: 'System' };
let themePreference = 'system';
let themeMediaQuery = null;

function applyResolvedTheme() {
  const prefersDark = Boolean(themeMediaQuery && themeMediaQuery.matches);
  const resolvedDark = themePreference === 'dark' || (themePreference === 'system' && prefersDark);
  document.documentElement.dataset.themeMode = themePreference;
  if (resolvedDark) document.documentElement.dataset.theme = 'dark';
  else delete document.documentElement.dataset.theme;

  const trigger = byId('theme-toggle');
  if (trigger) trigger.setAttribute('aria-label', `Theme: ${THEME_LABELS[themePreference] || 'System'}`);
  for (const opt of document.querySelectorAll('.theme-option')) {
    opt.setAttribute('aria-checked', String(opt.dataset.themeChoice === themePreference));
  }
  if (currentPayload) {
    drawTracksCanvas();
    drawAg1OverlayCanvas();
  }
}

function setThemePreference(mode, { persist = true } = {}) {
  themePreference = mode === 'light' || mode === 'dark' || mode === 'system' ? mode : 'system';
  if (persist) {
    try { localStorage.setItem(THEME_STORAGE_KEY, themePreference); } catch {}
  }
  applyResolvedTheme();
}

function setThemeMenuOpen(open, { focusActive = false, returnFocus = false } = {}) {
  const menu = byId('theme-menu');
  const trigger = byId('theme-toggle');
  if (!menu || !trigger) return;
  if (open) setByokSettingsOpen(false);
  menu.hidden = !open;
  trigger.setAttribute('aria-expanded', String(open));
  if (open && focusActive) {
    const active = menu.querySelector('.theme-option[aria-checked="true"]') || menu.querySelector('.theme-option');
    if (active) active.focus();
  } else if (!open && returnFocus) {
    trigger.focus();
  }
}

function initTheme() {
  themeMediaQuery = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  let stored = null;
  try { stored = localStorage.getItem(THEME_STORAGE_KEY); } catch {}
  const initial = stored === 'light' || stored === 'dark' || stored === 'system' ? stored : 'system';
  setThemePreference(initial, { persist: false });

  if (themeMediaQuery) {
    const onOsChange = () => {
      if (themePreference === 'system') applyResolvedTheme();
    };
    if (themeMediaQuery.addEventListener) themeMediaQuery.addEventListener('change', onOsChange);
    else if (themeMediaQuery.addListener) themeMediaQuery.addListener(onOsChange);
  }

  const trigger = byId('theme-toggle');
  const menu = byId('theme-menu');
  const options = [...menu.querySelectorAll('.theme-option')];

  trigger.addEventListener('click', (e) => {
    e.stopPropagation();
    setThemeMenuOpen(menu.hidden);
  });

  trigger.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') {
      if (menu.hidden) {
        e.preventDefault();
        setThemeMenuOpen(true, { focusActive: true });
      }
    }
  });

  menu.addEventListener('keydown', (e) => {
    const cur = options.indexOf(document.activeElement);
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
      e.preventDefault();
      options[(cur + 1 + options.length) % options.length].focus();
    } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
      e.preventDefault();
      options[(cur - 1 + options.length) % options.length].focus();
    } else if (e.key === 'Home') {
      e.preventDefault();
      options[0].focus();
    } else if (e.key === 'End') {
      e.preventDefault();
      options[options.length - 1].focus();
    } else if (e.key === 'Tab') {
      setThemeMenuOpen(false);
    }
  });

  for (const opt of options) {
    opt.addEventListener('click', (e) => {
      e.stopPropagation();
      setThemePreference(opt.dataset.themeChoice, { persist: true });
      setThemeMenuOpen(false, { returnFocus: true });
    });
  }
}

function initHeaderPopovers() {
  const themePicker = byId('theme-picker');
  const themeMenu = byId('theme-menu');
  const settings = byId('byok-settings');

  document.addEventListener('click', (event) => {
    if (!themeMenu.hidden && !themePicker.contains(event.target)) setThemeMenuOpen(false);
    if (settings.open && !settings.contains(event.target)) setByokSettingsOpen(false);
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    const focused = document.activeElement;
    if (!themeMenu.hidden) {
      setThemeMenuOpen(false, { returnFocus: themePicker.contains(focused) });
    } else if (settings.open) {
      setByokSettingsOpen(false, { returnFocus: settings.contains(focused) });
    } else {
      return;
    }
    event.preventDefault();
  });
}

/* ── Bring your own AlphaGenome key ────────────────────────────────── */
function byokReady(status = serverStatus) {
  return location.protocol === 'https:' && status?.live_available === true
    && (status.byok_enabled === true || status.live_mode === 'byok');
}

function mockByok() {
  return serverStatus?.byok_mock === true;
}

function ag2Conditions(status = serverStatus) {
  if (status?.live_profile === 'ag2_k562') return [DEFAULT_CONDITION];
  return status?.live_profile === 'ag2_reference' && Array.isArray(status.live_conditions)
    ? status.live_conditions.filter(c => Object.hasOwn(CONDITION_LABELS, c)) : [];
}

function acceptsByokKey(key) {
  if (typeof key !== 'string') return false;
  if (mockByok()) return /^synthetic-byok-[A-Za-z0-9_-]{8,80}$/.test(key);
  if (ag2Conditions().length) return /^[A-Za-z0-9_-]{16,512}$/.test(key) && !key.startsWith('synthetic-byok-');
  return /^[!-~]{1,512}$/.test(key);
}

function manualByok() {
  return mockByok() || serverStatus?.live_manual_only === true;
}

function canOfferLive(res) {
  if (!byokReady()) return false;
  if (serverStatus?.live_via_gateway !== true) return res.live_available !== false;
  // The public cache backend always advertises false. Only offer this for a
  // validated cache miss in an advertised preset; the worker rechecks both.
  const v = res.variant;
  return res.status === 'cache_miss' && !!v && ag2Conditions().includes(v.condition)
    && /^chr(?:[1-9]|1[0-9]|2[0-2]|X|Y)$/.test(v.chrom) && Number.isSafeInteger(v.pos)
    && v.pos > 0 && /^[ACGT]$/.test(v.ref) && /^[ACGT]$/.test(v.alt) && v.ref !== v.alt;
}

function syncByokUi() {
  const ready = byokReady();
  const mock = mockByok();
  const keySet = acceptsByokKey(tabApiKey);
  const settings = byId('byok-settings');
  const autoLive = byId('auto-live');
  const apiPill = byId('api-status-pill');
  settings.toggleAttribute('data-key-set', keySet);
  settings.querySelector('summary').setAttribute('aria-label', `AlphaGenome API key settings: ${keySet ? 'key set' : 'no key set'}`);
  autoLive.disabled = manualByok() || !ready || !keySet;
  if (autoLive.disabled) autoLive.checked = false;
  apiPill.className = `api-pill ${ready ? 'live' : 'offline'}`;
  apiPill.textContent = ready ? (mock ? 'Mock BYOK · Manual' : 'Cache + BYOK Live')
    : serverStatus ? 'Cache Only' : 'BYOK Unavailable';
  apiPill.hidden = false;

  for (const editor of document.querySelectorAll('.byok-editor')) {
    const notice = editor.querySelector('.byok-transfer');
    notice.textContent = mock
      ? 'Mock mode: enter a synthetic-byok- key only, never a real API key. No requests are sent to AlphaGenome.'
      : serverStatus?.live_via_gateway === true
        ? `${notice.dataset.defaultText} For non-commercial research only. Do not use for clinical decisions or to train models.`
        : notice.dataset.defaultText;
    editor.querySelector('.byok-status').textContent = keySet
      ? (ready ? 'Key set for this page.' : 'Key set for this page; live queries unavailable.')
      : (ready ? 'No key set. Cached queries are available without a key.' : 'Live BYOK is unavailable on this deployment.');
    editor.querySelector('.byok-key-input').disabled = !ready;
    editor.querySelector('.byok-reveal').disabled = !ready;
    editor.querySelector('.byok-save').disabled = !ready;
    editor.querySelector('.byok-clear').disabled = !keySet && !editor.querySelector('.byok-key-input').value;
  }

  const runBtn = byId('confirm-live-query-btn');
  if (runBtn) {
    runBtn.disabled = !ready || runBtn.dataset.liveAllowed === 'false';
    runBtn.textContent = runBtn.disabled ? 'Live BYOK Unavailable' : keySet ? runBtn.dataset.runLabel : 'Set an API key to run live';
  }
}

function resetKeyEditor(editor) {
  const input = editor.querySelector('.byok-key-input');
  const reveal = editor.querySelector('.byok-reveal');
  const error = editor.querySelector('.byok-error');
  input.value = '';
  input.type = 'password';
  reveal.textContent = 'Show';
  reveal.setAttribute('aria-pressed', 'false');
  error.textContent = '';
  error.hidden = true;
}

function setByokSettingsOpen(open, { returnFocus = false } = {}) {
  const settings = byId('byok-settings');
  if (!settings || settings.open === open) return;
  if (open) setThemeMenuOpen(false);
  settings.open = open;
  if (!open) {
    resetKeyEditor(byId('byok-header-editor').firstElementChild);
    syncByokUi();
    if (returnFocus) settings.querySelector('summary').focus();
  }
}

function cancelLiveRequest() {
  const request = activeLiveRequest;
  activeLiveRequest = null;
  request?.abort();
}

function clearTabApiKey() {
  tabApiKey = '';
  cancelLiveRequest();
  for (const editor of document.querySelectorAll('.byok-editor')) resetKeyEditor(editor);
  syncByokUi();
}

function makeKeyEditor({ inline = false } = {}) {
  const editor = byId('byok-editor-template').content.firstElementChild.cloneNode(true);
  if (inline) editor.classList.add('byok-inline');
  const input = editor.querySelector('.byok-key-input');
  const transferNotice = editor.querySelector('.byok-transfer');
  transferNotice.dataset.defaultText = transferNotice.textContent;
  transferNotice.id = inline ? 'byok-inline-transfer' : 'byok-header-transfer';
  input.setAttribute('aria-describedby', transferNotice.id);
  const reveal = editor.querySelector('.byok-reveal');
  const save = editor.querySelector('.byok-save');
  const clear = editor.querySelector('.byok-clear');
  const error = editor.querySelector('.byok-error');
  input.addEventListener('input', () => {
    error.hidden = true;
    clear.disabled = !tabApiKey && !input.value;
  });
  reveal.addEventListener('click', () => {
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    reveal.textContent = show ? 'Hide' : 'Show';
    reveal.setAttribute('aria-pressed', String(show));
  });
  save.addEventListener('click', () => {
    if (!byokReady()) return;
    const candidate = input.value.trim();
    if (!acceptsByokKey(candidate)) {
      error.textContent = mockByok() ? 'Enter a synthetic staging key, not a real API key.' : 'Enter a valid API key without spaces.';
      error.hidden = false;
      input.focus();
      return;
    }
    if (tabApiKey !== candidate) cancelLiveRequest();
    tabApiKey = candidate;
    for (const item of document.querySelectorAll('.byok-editor')) resetKeyEditor(item);
    syncByokUi();
    const runBtn = inline && byId('confirm-live-query-btn');
    if (runBtn && !runBtn.disabled) runBtn.focus();
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      save.click();
    }
  });
  clear.addEventListener('click', () => {
    clearTabApiKey();
    if (!input.disabled) input.focus();
  });
  return editor;
}

function initByok() {
  const settings = byId('byok-settings');
  byId('byok-header-editor').append(makeKeyEditor());
  settings.querySelector('summary').addEventListener('click', (event) => {
    // Native keyboard activation dispatches a click too. Reset on close now,
    // rather than waiting for a toggle event that a quick reopen can coalesce.
    event.preventDefault();
    setByokSettingsOpen(!settings.open);
  });
  // A page restored from the back/forward cache must not keep the key.
  window.addEventListener('pagehide', clearTabApiKey);
  syncByokUi();
}

function focusKeyEditor() {
  const inlineInput = document.querySelector('#feedback-area .byok-key-input');
  if (inlineInput && !inlineInput.disabled) inlineInput.focus();
  else {
    setByokSettingsOpen(true);
    const input = byId('byok-header-editor').querySelector('.byok-key-input');
    if (!input.disabled) input.focus();
  }
}

/* ── API Helpers ──────────────────────────────────────────────────── */
async function apiGet(path) {
  const res = await fetch(path);
  const json = await res.json().catch(() => null);
  if (!res.ok) throw new Error((json && json.message) || `HTTP ${res.status}`);
  if (json === null) throw new Error(`Invalid JSON response (HTTP ${res.status})`);
  return json;
}

const LIVE_REQUEST_ERROR = 'Live query failed. Verify your AlphaGenome API key or try again later.';

class LiveQueryCancelled extends Error {}

function responseContainsKey(value, apiKey) {
  const pending = [value];
  while (pending.length) {
    const item = pending.pop();
    if (typeof item === 'string') {
      if (item.includes(apiKey)) return true;
      continue;
    }
    if (!item || typeof item !== 'object') continue;
    if (Array.isArray(item)) {
      for (let i = 0; i < item.length; i += 1) {
        const entry = item[i];
        if (typeof entry === 'string') {
          if (entry.includes(apiKey)) return true;
        } else if (entry && typeof entry === 'object') {
          pending.push(entry);
        }
      }
      continue;
    }
    for (const [name, field] of Object.entries(item)) {
      if (name.includes(apiKey)) return true;
      if (typeof field === 'string') {
        if (field.includes(apiKey)) return true;
      } else if (field && typeof field === 'object') {
        pending.push(field);
      }
    }
  }
  return false;
}

async function apiPost(path, body, { apiKey } = {}) {
  const live = body.allow_live === true;
  if (live && (path !== '/api/query' || body.async_mode !== false || !byokReady() || !acceptsByokKey(apiKey) || apiKey !== tabApiKey)) {
    throw new Error('Live queries require an API key and an HTTPS BYOK-enabled deployment.');
  }
  const options = {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Client-Session': clientSessionId(),
    },
    body: JSON.stringify(body),
  };
  if (live) {
    cancelLiveRequest();
    const request = new AbortController();
    activeLiveRequest = request;
    options.headers['X-AlphaGenome-Key'] = apiKey;
    // Never follow a redirect or surface an upstream message from a key-bearing request.
    try {
      const gateway = serverStatus?.live_via_gateway === true;
      if (gateway) delete options.headers['X-Client-Session'];
      const res = await fetch(gateway ? '/api/byok/live' : path,
        { ...options, redirect: 'error', cache: 'no-store', signal: request.signal });
      if (request.signal.aborted) throw new LiveQueryCancelled();
      if (!res.ok) {
        if (res.status === 429) return { status: 'error', message: 'Live query rate limit reached. Try again later.' };
        if (res.status === 422) return { status: 'error', message: 'No observed histone or ATAC tracks for this cell line.' };
        throw new Error(LIVE_REQUEST_ERROR);
      }
      const json = await res.json();
      if (request.signal.aborted) throw new LiveQueryCancelled();
      if (json?.status !== 'ok' || responseContainsKey(json, apiKey)) throw new Error(LIVE_REQUEST_ERROR);
      return json;
    } catch {
      if (request.signal.aborted) throw new LiveQueryCancelled();
      throw new Error(LIVE_REQUEST_ERROR);
    } finally {
      if (activeLiveRequest === request) activeLiveRequest = null;
    }
  }
  const res = await fetch(path, options);
  const json = await res.json().catch(() => null);
  if (!res.ok) {
    const err = new Error((json && json.message) || `HTTP ${res.status}`);
    err.status = res.status;
    err.payload = json;
    throw err;
  }
  if (json === null) throw new Error(`Invalid JSON response (HTTP ${res.status})`);
  return json;
}

/* ── Status, Examples & Server Cache Drawer ───────────────────────── */
async function refreshStatus() {
  try {
    const primary = 'epigenome-lens.cc';
    const productionAlias = 'epigenome-lens-web.vercel.app';
    const [cache, readiness] = await Promise.all([
      apiGet('/api/status'),
      location.hostname === primary ? apiGet('/api/byok/status').catch(() => null) : null,
    ]);
    serverStatus = cache;
    if (location.hostname === primary || location.hostname === productionAlias) {
      const conditions = ag2Conditions(readiness);
      const enabled = readiness?.live_available === true && readiness.live_via_gateway === true
        && readiness.live_mode === 'byok' && conditions.length > 0 && readiness.live_manual_only === true;
      serverStatus = { ...cache, live_available: enabled, live_via_gateway: enabled, byok_enabled: enabled,
        byok_mock: false, live_mode: enabled ? 'byok' : 'off', live_profile: enabled ? readiness.live_profile : null,
        live_conditions: enabled ? conditions : [], live_manual_only: true };
    }
    syncByokUi();
    renderExamples();
    if (serverStatus.queue) renderQueueTelemetry(serverStatus.queue);
  } catch {
    serverStatus = null;
    syncByokUi();
  }
}

function renderQueueTelemetry(q) {
  const busy = (q.running || 0) + (q.queued || 0);
  byId('queue-dot').classList.toggle('busy', busy > 0);
  byId('queue-drawer-btn').classList.toggle('busy', busy > 0);
  byId('queue-pill-text').textContent = busy > 0
    ? `Queue: ${q.running} run · ${q.queued} wait`
    : 'Queue: idle';

  const summary = byId('queue-drawer-summary');
  summary.textContent = `Backend load balancer: ${q.max_concurrency} live worker(s), max queue ${q.max_queue}, per-IP limit ${q.client_limit} uncached live queries / ${q.client_window_seconds}s. Cache hits bypass all limits.`;

  const grid = byId('queue-policy-grid');
  grid.replaceChildren();
  for (const [k, v] of [
    ['Running / Workers', `${q.running} / ${q.max_concurrency}`],
    ['Queued / Capacity', `${q.queued} / ${q.max_queue}`],
    ['Client Rate Limit', `${q.client_limit} / ${Math.round(q.client_window_seconds / 60)}m`],
    ['Coalesced (Dedup)', integer.format(q.coalesced_total || 0)],
    ['Rate-Limited (429)', integer.format(q.rate_limited_total || 0)],
    ['Completed Jobs', integer.format(q.completed_total || 0)],
  ]) {
    const box = el('div', undefined, 'policy-stat');
    box.append(el('span', k, 'policy-stat-k'), el('span', v, 'policy-stat-v'));
    grid.append(box);
  }

  const list = byId('queue-jobs-list');
  list.replaceChildren();
  const active = q.active_jobs || [];
  const recent = q.recent_jobs || [];
  if (!active.length && !recent.length) {
    list.append(el('p', 'No live jobs in queue or history yet. Cached lookups execute immediately with 0 API calls.', 'hint'));
    return;
  }

  for (const job of [...active, ...recent.slice(0, 6)]) {
    const row = el('div', undefined, 'queue-job-row');
    const v = job.variant;
    const left = el('div', undefined, 'telemetry-title-row');
    left.append(
      el('span', `${v.chrom}:${integer.format(v.pos)}`, 'num'),
      nucleotidePair(v.ref, v.alt),
      el('span', v.condition_label || getConditionLabel(v.condition || DEFAULT_CONDITION), 'badge'),
      el('span', job.status === 'queued' ? `Queued #${job.position}` : job.status, `badge${job.status === 'failed' ? ' warn' : job.status === 'completed' ? ' positive' : ' ag2'}`),
    );
    if (job.waiters > 1) left.append(el('span', `${job.waiters} coalesced`, 'badge ag1'));

    const right = el('div', undefined, 'drawer-actions');
    if (job.status === 'queued') {
      const cBtn = el('button', 'Cancel (0 API calls)', 'ghost-btn');
      cBtn.type = 'button';
      cBtn.addEventListener('click', async () => {
        try {
          await apiPost(`/api/jobs/${encodeURIComponent(job.job_id)}/cancel`, {});
          await refreshStatus();
        } catch (err) {
          console.error(err);
        }
      });
      right.append(cBtn);
    } else if (job.status === 'completed') {
      const openBtn = el('button', 'Open cached', 'ghost-btn');
      openBtn.type = 'button';
      openBtn.addEventListener('click', () => {
        byId('queue-drawer').hidden = true;
        const cond = v.condition || DEFAULT_CONDITION;
        syncConditionUi(cond);
        runVariantQuery({ chrom: v.chrom, pos: v.pos, ref: v.ref, alt: v.alt, condition: cond, allowLive: false });
      });
      right.append(openBtn);
    }
    row.append(left, right);
    list.append(row);
  }
}

function renderExamples() {
  const strip = byId('example-strip');
  strip.replaceChildren();
  strip.append(el('span', 'Try:', 'ex-label'));

  if (serverStatus && serverStatus.examples) {
    for (const ex of serverStatus.examples.filter((e) => e.rsid === 'rs75527207' || e.rsid === 'rs752281590')) {
      const btn = el('button', undefined, 'ex-chip');
      btn.type = 'button';
      btn.title = ex.note;
      const gene = ex.genes && ex.genes.length ? ex.genes[0] : ex.chrom;
      btn.append(el('span', `${ex.rsid}`), el('span', gene, 'chip-sub'));
      btn.addEventListener('click', () => runVariantQuery({
        chrom: ex.chrom, pos: ex.pos, ref: ex.ref, alt: ex.alt, condition: DEFAULT_CONDITION, allowLive: false,
      }));
      strip.append(btn);
    }
  }

  const liveDemo = el('button', undefined, 'ex-chip');
  liveDemo.type = 'button';
  liveDemo.title = 'Arbitrary GRCh38 SNV outside the 10k cohort';
  liveDemo.append(el('span', 'chr11:31806492 C>T'));
  liveDemo.addEventListener('click', () => {
    byId('query-input').value = 'chr11:31806492 C>T';
    byId('clear-input').hidden = false;
    runTextQuery('chr11:31806492 C>T');
  });
  strip.append(liveDemo);
}

/* ── Autocomplete & Instant GRCh38 Locus Resolver ─────────────────── */
function hideSuggest() {
  suggestToken += 1;
  clearTimeout(suggestTimer);
  suggestTimer = null;
  const box = byId('suggest-box');
  box.hidden = true;
  box.replaceChildren();
}

async function fetchSuggestions(raw) {
  const q = raw.trim();
  if (!q || q.length < 2) {
    hideSuggest();
    return;
  }
  const token = ++suggestToken;
  try {
    const res = await apiGet(`/api/suggest?q=${encodeURIComponent(q)}`);
    if (token !== suggestToken) return;
    const box = byId('suggest-box');
    box.replaceChildren();

    if (res.locus) {
      const card = el('div', undefined, 'suggest-locus-card');
      card.append(
        el('div', `GRCh38 Reference at ${res.locus.chrom}:${integer.format(res.locus.pos)} — choose ALT base to query:`, 'suggest-locus-title'),
        sequenceRibbon(res.locus, null),
      );
      const row = el('div', undefined, 'alt-pick-row');
      for (const alt of res.locus.alt_options) {
        const hit = (res.locus.cached_variants || []).find((c) => c.alt === alt);
        const btn = el('button', undefined, 'alt-pick-btn');
        btn.type = 'button';
        btn.append(nucleotidePair(res.locus.ref, alt));
        if (hit) btn.append(el('span', hit.rsid || 'cached', 'badge positive'));
        btn.addEventListener('mousedown', (e) => {
          e.preventDefault();
          hideSuggest();
          runVariantQuery({ chrom: res.locus.chrom, pos: res.locus.pos, ref: res.locus.ref, alt });
        });
        row.append(btn);
      }
      card.append(row);
      box.append(card);
      box.hidden = false;
      return;
    }

    if (res.variants && res.variants.length) {
      for (const v of res.variants) {
        const btn = el('button', undefined, 'suggest-item');
        btn.type = 'button';
        const left = el('span', `${v.rsid} (${v.genes.join(', ') || v.chrom})`, 'num');
        const right = el('span', `${v.chrom}:${integer.format(v.pos)} ${v.ref}→${v.alt}`, 'hint num');
        btn.append(left, right);
        btn.addEventListener('mousedown', (e) => {
          e.preventDefault();
          hideSuggest();
          runVariantQuery({ chrom: v.chrom, pos: v.pos, ref: v.ref, alt: v.alt });
        });
        box.append(btn);
      }
      box.hidden = false;
      return;
    }

    if (res.genes && res.genes.length) {
      for (const g of res.genes) {
        const btn = el('button', undefined, 'suggest-item');
        btn.type = 'button';
        btn.append(
          el('span', g.gene, 'num'),
          el('span', `${integer.format(g.count)} cached variants${g.discordant ? ` · ${g.discordant} threshold diff` : ''}`, 'hint num'),
        );
        btn.addEventListener('mousedown', (e) => {
          e.preventDefault();
          byId('query-input').value = g.gene;
          hideSuggest();
          runTextQuery(g.gene);
        });
        box.append(btn);
      }
      box.hidden = false;
      return;
    }

    hideSuggest();
  } catch {
    if (token === suggestToken) hideSuggest();
  }
}

/* ── Feedback Cards (Loading, Error, Cache-Miss Preview, Gene Matches) ─ */
function showFeedback(node) {
  const area = byId('feedback-area');
  area.replaceChildren(node);
  area.hidden = false;
}

function clearFeedback() {
  const area = byId('feedback-area');
  area.hidden = true;
  area.replaceChildren();
}

function showLoading(message) {
  const card = el('div', undefined, 'panel feedback-card');
  const row = el('div', undefined, 'feedback-head');
  const left = el('div', undefined, 'telemetry-title-row');
  left.append(el('span', undefined, 'spinner'), el('span', message, 'feedback-title'));
  row.append(left);
  card.append(row);
  showFeedback(card);
}

function formatRpcSummary(rpc) {
  if (!rpc) return '0 API calls';
  const parts = [`${rpc.attempts} API call${rpc.attempts === 1 ? '' : 's'}`, `${rpc.succeeded} ok`];
  if (rpc.retries > 0) parts.push(`${rpc.retries} retr${rpc.retries === 1 ? 'y' : 'ies'}`);
  if (rpc.failed > 0) parts.push(`${rpc.failed} failed`);
  if (rpc.cache_hits > 0) parts.push(`${rpc.cache_hits} memo hit${rpc.cache_hits === 1 ? '' : 's'}`);
  return parts.join(' · ');
}

function stopPolling() {
  if (activePollTimer) {
    clearTimeout(activePollTimer);
    activePollTimer = null;
  }
  activeJobId = null;
}

function showJobProgressCard(job, coalesced) {
  const v = job.variant;
  const card = el('div', undefined, 'panel feedback-card');
  const head = el('div', undefined, 'feedback-head');
  const left = el('div', undefined, 'telemetry-title-row');
  left.append(
    el('span', undefined, 'spinner'),
    el('h2', `${v.chrom}:${integer.format(v.pos)}`, 'telemetry-title'),
    nucleotidePair(v.ref, v.alt),
    el('span', job.status === 'queued' ? `Queued #${job.position}` : 'Running Live', 'badge ag2'),
  );
  if (coalesced || job.waiters > 1) {
    left.append(el('span', `Coalesced · ${job.waiters} shared waiter${job.waiters === 1 ? '' : 's'}`, 'badge ag1'));
  }
  head.append(left, el('span', job.job_id, 'hint num'));
  card.append(head);

  const stages = [
    ['queued', '1. Queue Slot'],
    ['fetching_ag2', '2. AG2 REF/ALT'],
    ['fetching_ag1', '3. AG1 Cross-Check'],
    ['mlp_inference', '4. K562 MLP & Cache'],
  ];
  const stageOrder = ['queued', 'fetching_ag2', 'fetching_ag1', 'mlp_inference', 'done'];
  const curIdx = Math.max(0, stageOrder.indexOf(job.stage));
  const steps = el('div', undefined, 'stage-steps');
  stages.forEach(([key, label], i) => {
    const cls = i < curIdx ? 'stage-step done' : i === curIdx ? 'stage-step active' : 'stage-step';
    steps.append(el('div', label, cls));
  });
  card.append(steps);

  if (job.status === 'queued') {
    const actions = el('div', undefined, 'feedback-actions');
    const cancelBtn = el('button', 'Cancel Queued Job (0 API calls)', 'ghost-btn');
    cancelBtn.type = 'button';
    cancelBtn.addEventListener('click', async () => {
      try {
        await apiPost(`/api/jobs/${encodeURIComponent(job.job_id)}/cancel`, {});
        stopPolling();
        clearFeedback();
        if (currentPayload) byId('workspace').hidden = false;
        refreshStatus();
      } catch (err) {
        showError(err.message, null, err.payload);
      }
    });
    actions.append(cancelBtn);
    card.append(actions);
  }
  showFeedback(card);
}

async function pollJob(jobId, coalesced, token) {
  stopPolling();
  activeJobId = jobId;

  async function tick() {
    if (token !== navToken || activeJobId !== jobId) return;
    try {
      const job = await apiGet(`/api/jobs/${encodeURIComponent(jobId)}`);
      if (token !== navToken || activeJobId !== jobId) return;
      if (job.status === 'completed' && job.result) {
        stopPolling();
        handleQueryResponse(job.result, { token });
        refreshStatus();
        return;
      }
      if (job.status === 'failed') {
        stopPolling();
        byId('workspace').hidden = true;
        showError((job.error && job.error.message) || 'Live query job failed.', null, job.error);
        refreshStatus();
        return;
      }
      if (job.status === 'canceled') {
        stopPolling();
        clearFeedback();
        if (currentPayload) byId('workspace').hidden = false;
        refreshStatus();
        return;
      }
      showJobProgressCard(job, coalesced);
      activePollTimer = setTimeout(tick, 550);
    } catch (err) {
      if (token !== navToken || activeJobId !== jobId) return;
      stopPolling();
      byId('workspace').hidden = true;
      showError(err.message, null, err.payload);
    }
  }

  await tick();
}

function showError(message, locusInfo, errPayload) {
  const card = el('div', undefined, 'panel feedback-card error-card');
  let title = 'Query Error';
  if (errPayload && errPayload.partial_failure) title = 'Live Query Incomplete (Not Cached)';
  else if (errPayload && errPayload.status === 'rate_limited') title = 'Client Live Rate Limit Reached (HTTP 429)';
  else if (errPayload && errPayload.status === 'queue_full') title = 'Live Query Queue Full (HTTP 503)';
  card.append(el('h2', title, 'feedback-title'), el('p', message));
  if (errPayload && errPayload.rpc) {
    card.append(
      el('p', `Recorded API call telemetry: ${formatRpcSummary(errPayload.rpc)} (AG2: ${formatRpcSummary(errPayload.rpc.by_api?.ag2)} | AG1: ${formatRpcSummary(errPayload.rpc.by_api?.ag1)}). Partial results were not written to the server cache.`, 'hint num'),
    );
  }
  if (locusInfo) {
    const actions = el('div', undefined, 'feedback-actions');
    actions.append(sequenceRibbon(locusInfo, null));
    for (const alt of locusInfo.alt_options) {
      const btn = el('button', `Query ${locusInfo.chrom}:${locusInfo.pos} ${locusInfo.ref}>${alt}`, 'ghost-btn');
      btn.type = 'button';
      btn.addEventListener('click', () => runVariantQuery({ chrom: locusInfo.chrom, pos: locusInfo.pos, ref: locusInfo.ref, alt }));
      actions.append(btn);
    }
    card.append(actions);
  }
  showFeedback(card);
}

function showCacheMissCard(res) {
  const v = res.variant;
  const ag2Only = ag2Conditions().length > 0;
  const plan = ag2Only ? {
    expected_prediction_rpcs: 2, breakdown: ['AG2 REF', 'AG2 ALT'],
    ag1_reason: 'AG1 and frozen MLP scores are not run for this live query.',
  } : res.expected_plan || {
    expected_prediction_rpcs: 4,
    breakdown: ['AG2 REF', 'AG2 ALT', 'AG1 REF', 'AG1 ALT'],
    ag1_reason: 'AG2 is displayed as the primary result. AG1 is requested alongside AG2 solely to cross-check concordance; AG1 results appear in the UI only when a threshold or ≥1% observed track discrepancy occurs.',
  };

  const cond = v.condition || res.condition?.curie || getSelectedCondition();
  const condName = v.condition_label || res.condition?.label || getConditionLabel(cond);

  const card = el('div', undefined, 'panel feedback-card');
  const head = el('div', undefined, 'feedback-head');
  const titleWrap = el('div', undefined, 'telemetry-title-row');
  titleWrap.append(
    el('h2', `${v.chrom}:${integer.format(v.pos)}`, 'telemetry-title'),
    nucleotidePair(v.ref, v.alt),
    el('span', `${condName} (${cond})`, 'badge ag2'),
    el('span', 'GRCh38 REF Verified ✓', 'badge positive'),
    el('span', 'Cache Miss · 0 API Calls Sent', 'badge'),
  );
  head.append(titleWrap);
  card.append(head);
  if (!canOfferLive(res)) {
    card.append(el('p', 'No cached result. Live BYOK is unavailable for this query.', 'hint'));
    if (res.locus) card.append(sequenceRibbon(res.locus, v.alt));
    return showFeedback(card);
  }

  const planBox = el('div', undefined, 'rpc-plan-box');
  const planHeader = el('div', undefined, 'rpc-plan-head');
  planHeader.append(
    el('span', ag2Only ? 'Up to 2 AG2 calls (REF and ALT)'
      : `Expected Live API Calls (${condName}): ${plan.expected_prediction_rpcs} API calls total`, 'sub-label'),
    el('span', 'Key and query results are handled separately', 'hint'),
  );
  const pills = el('div', undefined, 'rpc-plan-pills');
  for (const step of plan.breakdown) {
    const cls = step.startsWith('AG2') ? 'badge ag2' : 'badge ag1';
    pills.append(el('span', step, cls));
  }
  planBox.append(
    planHeader,
    pills,
    el('p', ag2Only ? 'The server reuses approved cached outputs when available and does not store new results.'
      : 'Each model generation evaluates REF and ALT separately (2 calls for AG2 + 2 calls for AG1 = 4 expected API calls).', 'hint'),
    el('p', plan.ag1_reason, 'hint'),
  );
  if (plan.mlp_note) {
    planBox.append(el('p', plan.mlp_note, 'hint'));
  }
  card.append(
    mockByok() ? el('p', 'This is a mock query. No upstream API calls will be made.', 'hint') : planBox,
    makeKeyEditor({ inline: true }),
  );

  const actions = el('div', undefined, 'feedback-actions');
  if (res.locus) actions.append(sequenceRibbon(res.locus, v.alt));

  const runBtn = el('button', undefined, 'primary-btn');
  runBtn.type = 'button';
  runBtn.id = 'confirm-live-query-btn';
  runBtn.dataset.runLabel = mockByok() ? 'Run Mock BYOK Query'
    : ag2Only ? 'Run AG2 BYOK Query' : `Run Live AlphaGenome Query (${condName} · ${plan.expected_prediction_rpcs} API calls)`;
  runBtn.dataset.liveAllowed = String(canOfferLive(res));
  runBtn.addEventListener('click', () => {
    runVariantQuery({ chrom: v.chrom, pos: v.pos, ref: v.ref, alt: v.alt, condition: cond, allowLive: true });
  });

  const cancelBtn = el('button', 'Cancel (0 API calls)', 'ghost-btn');
  cancelBtn.type = 'button';
  cancelBtn.id = 'cancel-live-query-btn';
  cancelBtn.addEventListener('click', () => {
    clearFeedback();
    if (currentPayload) byId('workspace').hidden = false;
  });

  actions.append(runBtn, cancelBtn);
  card.append(actions);
  showFeedback(card);
  syncByokUi();
}

function showLocusPrompt(loc) {
  const card = el('div', undefined, 'panel feedback-card');
  card.append(
    el('h2', `GRCh38 Locus ${loc.chrom}:${integer.format(loc.pos)}`, 'feedback-title'),
    el('p', `Reference base is ${loc.ref}. Choose an alternate allele to inspect AG2 scores and epigenomic perturbations:`, 'hint'),
  );
  const actions = el('div', undefined, 'feedback-actions');
  actions.append(sequenceRibbon(loc, null));
  for (const alt of loc.alt_options) {
    const hit = (loc.cached_variants || []).find((c) => c.alt === alt);
    const btn = el('button', undefined, 'alt-pick-btn');
    btn.type = 'button';
    btn.append(nucleotidePair(loc.ref, alt));
    if (hit) btn.append(el('span', hit.rsid || 'cached', 'badge positive'));
    btn.addEventListener('click', () => runVariantQuery({ chrom: loc.chrom, pos: loc.pos, ref: loc.ref, alt }));
    actions.append(btn);
  }
  card.append(actions);
  showFeedback(card);
}

function showGeneMatches(res, { requestedPage = 1, syncUrl = true } = {}) {
  const variants = res.variants || [];
  const total = variants.length;
  const totalPages = Math.max(1, Math.ceil(total / GENE_PAGE_SIZE));
  let page = Math.min(Math.max(1, parsePositivePage(requestedPage)), totalPages);
  geneMatchesCache.set(res.gene.toUpperCase(), res);
  byId('query-input').value = res.gene;
  byId('clear-input').hidden = false;
  document.title = `${res.gene} (${integer.format(total)}) · Epigenome Lens`;

  const card = el('div', undefined, 'panel feedback-card');
  card.dataset.gene = res.gene;
  card.dataset.totalMatches = String(total);

  const head = el('div', undefined, 'feedback-head');
  const titleWrap = el('div');
  titleWrap.append(
    el('h2', `${res.gene} · ${integer.format(total)} Cached K562 Variants`, 'feedback-title'),
    el('p', 'Select any variant below to inspect its AG2 chromatin scores and 16 kb track perturbations (0 API calls).', 'hint'),
  );
  const rangeBadge = el('span', '', 'badge num');
  rangeBadge.id = 'gene-match-range';
  head.append(titleWrap, rangeBadge);

  const grid = el('div', undefined, 'gene-match-grid');
  grid.id = 'gene-match-grid';

  const pager = el('nav', undefined, 'gene-pager');
  pager.id = 'gene-pager';
  pager.setAttribute('aria-label', `${res.gene} variant pages`);
  const pagerRange = el('span', '', 'hint num');
  pagerRange.id = 'gene-pager-range';
  const controls = el('div', undefined, 'gene-pager-controls');
  const prevBtn = el('button', '← Previous', 'ghost-btn');
  prevBtn.type = 'button';
  prevBtn.id = 'gene-prev-btn';
  const pageLabel = el('span', '', 'hint num');
  pageLabel.id = 'gene-page-label';
  const nextBtn = el('button', 'Next →', 'ghost-btn');
  nextBtn.type = 'button';
  nextBtn.id = 'gene-next-btn';
  controls.append(prevBtn, pageLabel, nextBtn);
  pager.append(pagerRange, controls);

  function renderPage({ push = false, replace = false } = {}) {
    const startIdx = (page - 1) * GENE_PAGE_SIZE;
    const endIdx = Math.min(total, startIdx + GENE_PAGE_SIZE);
    const slice = variants.slice(startIdx, endIdx);

    const rangeText = total
      ? `Showing ${integer.format(startIdx + 1)}–${integer.format(endIdx)} of ${integer.format(total)}`
      : 'Showing 0 of 0';
    rangeBadge.textContent = rangeText;
    pagerRange.textContent = `${rangeText} cached K562 variants`;
    pageLabel.textContent = `Page ${integer.format(page)} of ${integer.format(totalPages)}`;
    prevBtn.disabled = page <= 1;
    nextBtn.disabled = page >= totalPages;
    pager.hidden = totalPages <= 1;

    if (push || replace) {
      updateUrl({ q: res.gene, page: page > 1 ? page : null }, { replace });
    }

    grid.replaceChildren();
    for (const v of slice) {
      const btn = el('button', undefined, 'gene-match-btn');
      btn.type = 'button';
      btn.dataset.rsid = v.rsid;
      const left = el('div');
      left.append(el('div', v.rsid, 'num'), el('div', `${v.chrom}:${integer.format(v.pos)}`, 'hint num'));
      const right = el('div', undefined, 'telemetry-badges');
      right.append(nucleotidePair(v.ref, v.alt));
      if (v.threshold_discordant) right.append(el('span', 'AG1 diff', 'badge warn'));
      btn.append(left, right);
      btn.addEventListener('click', () => runVariantQuery({
        chrom: v.chrom, pos: v.pos, ref: v.ref, alt: v.alt, condition: DEFAULT_CONDITION, allowLive: false,
      }));
      grid.append(btn);
    }
  }

  prevBtn.addEventListener('click', () => {
    if (page > 1) {
      page -= 1;
      renderPage({ push: true });
    }
  });
  nextBtn.addEventListener('click', () => {
    if (page < totalPages) {
      page += 1;
      renderPage({ push: true });
    }
  });

  renderPage({ push: syncUrl, replace: !syncUrl && String(requestedPage) !== String(page) });
  card.append(head, grid, pager);
  showFeedback(card);
}

/* ── Query Execution ──────────────────────────────────────────────── */
function buildSearchParams(paramsObj) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(paramsObj)) {
    if (v !== undefined && v !== null && v !== '') p.set(k, String(v));
  }
  return p;
}

function updateUrl(paramsObj, { replace = false } = {}) {
  const p = buildSearchParams(paramsObj);
  const target = p.toString() ? `?${p}` : location.pathname;
  if (location.search !== (p.toString() ? `?${p}` : '')) {
    if (replace) history.replaceState(null, '', target);
    else history.pushState(null, '', target);
  }
}

function evidenceLinkUrl(variant, trackId) {
  const cond = variant.condition || activeCondition || DEFAULT_CONDITION;
  const p = buildSearchParams({
    chrom: variant.chrom,
    pos: variant.pos,
    ref: variant.ref,
    alt: variant.alt,
    condition: cond !== DEFAULT_CONDITION ? cond : null,
    track: trackId,
  });
  return `${location.origin}${location.pathname}?${p}`;
}

function formatOneBasedSpan(chrom, start0, end0) {
  return `${chrom}:${integer.format(start0 + 1)}–${integer.format(end0)}`;
}

async function runTextQuery(text, { allowLive, condition, requestedTrackId = null, requestedPage = 1, fromHistory = false } = {}) {
  const q = text.trim();
  if (!q) return;
  hideSuggest();
  const token = beginNavigation();
  const cond = condition || getSelectedCondition();
  syncConditionUi(cond);
  showLoading(`Looking up ${q} (${getConditionLabel(cond)})…`);
  try {
    const res = await apiPost('/api/query', { query: q, condition: cond, allow_live: false, async_mode: false });
    if (token !== navToken) return;
    handleQueryResponse(res, { requestedTrackId, requestedPage, fromHistory, token, autoRun: allowLive !== false });
  } catch (err) {
    if (token !== navToken) return;
    byId('workspace').hidden = true;
    showError(err.message, null, err.payload);
    refreshStatus();
  }
}

async function runVariantQuery({ chrom, pos, ref, alt, condition, allowLive, requestedTrackId = null, fromHistory = false }) {
  const useLive = allowLive === true;
  if (useLive && !byokReady()) return;
  if (useLive && !tabApiKey) {
    focusKeyEditor();
    return;
  }
  hideSuggest();
  const token = beginNavigation();
  const cond = condition || getSelectedCondition();
  syncConditionUi(cond);
  byId('query-input').value = `${chrom}:${pos} ${ref}>${alt}`;
  byId('clear-input').hidden = false;
  showLoading(
    useLive
      ? `Running live AlphaGenome (${getConditionLabel(cond)}) for ${chrom}:${integer.format(pos)} ${ref}>${alt}…`
      : `Loading ${chrom}:${integer.format(pos)} ${ref}>${alt} (${getConditionLabel(cond)})…`,
  );
  try {
    const res = await apiPost('/api/query', { chrom, pos, ref, alt, condition: cond, allow_live: useLive, async_mode: false },
      { apiKey: useLive ? tabApiKey : undefined });
    if (token !== navToken) return;
    handleQueryResponse(res, { requestedTrackId, fromHistory, token, autoRun: allowLive === undefined });
    if (useLive && res.status === 'ok') refreshStatus();
  } catch (err) {
    if (token !== navToken) return;
    byId('workspace').hidden = true;
    if (err instanceof LiveQueryCancelled) {
      showFeedback(el('p', 'Live query canceled in this tab.', 'hint'));
      return;
    }
    showError(useLive ? LIVE_REQUEST_ERROR : err.message, null, useLive ? null : err.payload);
    refreshStatus();
  }
}

function handleQueryResponse(res, { requestedTrackId = null, requestedPage = 1, fromHistory = false, token = navToken, autoRun = false } = {}) {
  if (token !== navToken) return;
  if (res.status === 'queued' || res.status === 'running') {
    byId('workspace').hidden = true;
    if (res.queue) renderQueueTelemetry(res.queue);
    showJobProgressCard(res.job, res.coalesced);
    pollJob(res.job_id, res.coalesced, token);
    return;
  }
  if (res.status === 'ok') {
    clearFeedback();
    currentPayload = res;
    spotlightTrackId = null;
    missingTrackNotice = null;
    hoverBinFrac = null;
    const v = res.variant;
    const cond = v.condition || res.condition?.curie || DEFAULT_CONDITION;
    syncConditionUi(cond);
    const tb = res.ag2.tracks_bundle;
    const matchedTrack = requestedTrackId ? tb.tracks.find((t) => t.id === requestedTrackId) : null;
    if (!fromHistory) {
      updateUrl({
        chrom: v.chrom,
        pos: v.pos,
        ref: v.ref,
        alt: v.alt,
        condition: cond !== DEFAULT_CONDITION ? cond : null,
        track: matchedTrack ? matchedTrack.id : null,
      });
    }
    renderWorkspace(res, { requestedTrackId });
    return;
  }
  byId('workspace').hidden = true;
  if (res.status === 'cache_miss') {
    if (autoRun && !fromHistory && res.live_available !== false && byokReady() && !manualByok() && tabApiKey && byId('auto-live').checked) {
      const { chrom, pos, ref, alt, condition } = res.variant;
      return runVariantQuery({ chrom, pos, ref, alt, condition: condition || res.condition?.curie, allowLive: true, requestedTrackId });
    }
    showCacheMissCard(res);
  } else if (res.status === 'ref_mismatch') showError(res.message, res.locus);
  else if (res.status === 'locus_prompt') showLocusPrompt(res.locus);
  else if (res.status === 'gene_matches') showGeneMatches(res, { requestedPage, syncUrl: !fromHistory });
  else showError(res.message || 'Unexpected response.');
}

/* ── Render AG2-First Workspace ───────────────────────────────────── */
function buildSingleModelTrack(score, threshold, zoomed) {
  const W = 320;
  const H = 48;
  const x0 = 10;
  const x1 = W - 10;
  const span = x1 - x0;

  let dMin = 0;
  let dMax = 1;
  if (zoomed) {
    const vMin = Math.min(score.ref, score.alt);
    const vMax = Math.max(score.ref, score.alt);
    const spread = vMax - vMin;
    const pad = spread > 0 ? spread * 0.35 : Math.max(Math.abs(vMin) * 0.25, 1e-6);
    dMin = Math.max(0, vMin - pad);
    dMax = Math.min(1, vMax + pad);
  }
  const mapX = (v) => x0 + ((Math.min(Math.max(v, dMin), dMax) - dMin) / (dMax - dMin)) * span;

  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, class: 'track-svg', role: 'img', 'aria-label': 'AG2 REF to ALT score relative to frozen threshold' });
  svg.append(svgEl('line', { x1: x0, y1: 24, x2: x1, y2: 24, stroke: 'var(--line-strong)', 'stroke-width': 2.5, 'stroke-linecap': 'round' }));

  if (threshold >= dMin && threshold <= dMax) {
    const tx = mapX(threshold);
    svg.append(
      svgEl('rect', { x: tx, y: 12, width: x1 - tx, height: 24, fill: 'var(--pos-soft)', opacity: '0.55' }),
      svgEl('line', { x1: tx, y1: 10, x2: tx, y2: 38, stroke: 'var(--accent-hot)', 'stroke-width': 1.5, 'stroke-dasharray': '3 2.5' }),
      svgEl('text', {
        x: Math.min(Math.max(tx, x0 + 22), x1 - 22),
        y: 8,
        'text-anchor': 'middle',
        fill: 'var(--accent-hot)',
        'font-size': 9,
        'font-family': 'var(--font-mono)',
        'font-weight': 700,
      }, `T=${Number(threshold.toPrecision(4))}`),
    );
  }

  const rx = mapX(score.ref);
  const ax = mapX(score.alt);
  if (Math.abs(ax - rx) >= 1) {
    svg.append(svgEl('line', { x1: rx, y1: 24, x2: ax, y2: 24, stroke: 'var(--ag2)', 'stroke-width': 4, 'stroke-linecap': 'round' }));
  }
  const refDot = svgEl('circle', { cx: rx, cy: 24, r: 5.2, fill: 'var(--surface)', stroke: 'var(--ag2)', 'stroke-width': 2.2 });
  refDot.append(svgEl('title', undefined, `AG2 REF: ${score.ref}`));
  const altDot = svgEl('circle', { cx: ax, cy: 24, r: 4.8, fill: 'var(--ag2)' });
  altDot.append(svgEl('title', undefined, `AG2 ALT: ${score.alt}`));
  svg.append(refDot, altDot);

  svg.append(
    svgEl('text', { x: x0, y: 46, fill: 'var(--muted)', 'font-size': 8.5, 'font-family': 'var(--font-mono)' }, formatCompact(dMin, false)),
    svgEl('text', { x: x1, y: 46, 'text-anchor': 'end', fill: 'var(--muted)', 'font-size': 8.5, 'font-family': 'var(--font-mono)' }, formatCompact(dMax, false)),
  );
  return svg;
}

function formatRelPct(relPct, relGe1pct) {
  if (relPct === null || relPct === undefined) return 'n/a (REF = 0)';
  const sign = relPct > 0 ? '+' : '';
  if (relGe1pct === false && Math.abs(relPct) >= 1.0) {
    return `<1% (rounds to ${sign}${relPct}%)`;
  }
  return `${sign}${relPct}%`;
}

function classifyObservedSummary(observedTracks) {
  const evaluable = [];
  const ge1 = [];
  const lt1 = [];
  const boundaryAmbiguous = [];
  const na = [];
  const naNonzero = [];

  for (const t of observedTracks) {
    const hasExactFlag = typeof t.bin_rel_ge_1pct === 'boolean';
    const isNa = t.bin_rel_ge_1pct === null || (!hasExactFlag && (t.bin_rel_pct === null || t.bin_rel_pct === undefined));
    if (isNa) {
      na.push(t);
      if (t.bin_delta !== 0) naNonzero.push(t);
      continue;
    }
    evaluable.push(t);
    if (hasExactFlag) {
      if (t.bin_rel_ge_1pct) ge1.push(t);
      else lt1.push(t);
    } else {
      // Legacy payload without unrounded bin_rel_ge_1pct: never pretend rounded 1.0% has exact precision!
      const absRounded = Math.abs(t.bin_rel_pct);
      if (absRounded > 1.0) ge1.push(t);
      else if (absRounded < 1.0) lt1.push(t);
      else boundaryAmbiguous.push(t);
    }
  }

  return { evaluable, ge1, lt1, boundaryAmbiguous, na, naNonzero };
}

function setAg1Expanded(expanded) {
  ag1Expanded = Boolean(expanded);
  const body = byId('ag1-disc-body');
  const toggle = byId('ag1-disc-toggle');
  if (body) body.hidden = !ag1Expanded;
  if (toggle) {
    toggle.setAttribute('aria-expanded', String(ag1Expanded));
    toggle.textContent = ag1Expanded ? 'Hide AG1 comparison' : 'Show AG1 comparison';
  }
  if (ag1Expanded) drawAg1OverlayCanvas();
}

function renderFocusedEvidenceBar() {
  const bar = byId('focused-track-evidence');
  bar.classList.remove('warning-bar');
  if (!currentPayload) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }

  if (missingTrackNotice) {
    bar.classList.add('warning-bar');
    bar.replaceChildren();
    const msg = el('div', undefined, 'focused-ev-metrics');
    msg.dataset.missingTrack = missingTrackNotice;
    msg.append(
      el('span', 'Channel Unavailable', 'badge warn'),
      el('span', `Requested evidence channel "${missingTrackNotice}" is not present in this variant's track bundle. Showing the AG2 200 bp variant summary without substituting another channel.`),
    );
    const dismissBtn = el('button', 'Dismiss', 'ghost-btn');
    dismissBtn.type = 'button';
    dismissBtn.addEventListener('click', () => {
      missingTrackNotice = null;
      const v = currentPayload.variant;
      const cond = v.condition || activeCondition || DEFAULT_CONDITION;
      updateUrl({ chrom: v.chrom, pos: v.pos, ref: v.ref, alt: v.alt, condition: cond !== DEFAULT_CONDITION ? cond : null }, { replace: true });
      renderFocusedEvidenceBar();
    });
    bar.append(msg, dismissBtn);
    bar.hidden = false;
    return;
  }

  if (!spotlightTrackId) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const tb = currentPayload.ag2.tracks_bundle;
  const v = currentPayload.variant;
  const track = tb.tracks.find((t) => t.id === spotlightTrackId);
  if (!track) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  bar.replaceChildren();
  const metrics = el('div', undefined, 'focused-ev-metrics');
  metrics.dataset.trackId = track.id;
  const span1 = formatOneBasedSpan(v.chrom, tb.variant_bin.start, tb.variant_bin.end);
  metrics.append(
    el('span', `${track.mark} (${track.imputation_mode})`, 'badge ag2'),
    el('span', `200 bp bin (1-based) ${span1}`, 'ev-span'),
    el('span', `REF ${formatCompact(track.bin_ref, false)}`, 'ev-ref'),
    el('span', `ALT ${formatCompact(track.bin_alt, false)}`, 'ev-alt'),
    el('span', `ALT−REF ${formatCompact(track.bin_delta, true)}`, `ev-delta ${track.bin_delta > 0 ? 'delta-pos' : track.bin_delta < 0 ? 'delta-neg' : ''}`),
    el('span', `Rel ${formatRelPct(track.bin_rel_pct, track.bin_rel_ge_1pct)}`, 'ev-rel'),
  );

  const actions = el('div', undefined, 'focused-ev-actions');
  actions.append(el('span', 'Local server link · restores REF vs ALT, 4 kb', 'focused-ev-note'));

  const copyBtn = el('button', 'Copy local evidence link', 'ghost-btn');
  copyBtn.type = 'button';
  copyBtn.id = 'copy-evidence-link-btn';
  copyBtn.title = 'Copy a local-server bookmark URL for this exact variant and channel ID (not a public share link)';
  copyBtn.addEventListener('click', async () => {
    const url = evidenceLinkUrl(v, track.id);
    try {
      await navigator.clipboard.writeText(url);
      copyBtn.textContent = 'Copied local link ✓';
      setTimeout(() => { copyBtn.textContent = 'Copy local evidence link'; }, 1800);
    } catch {
      copyBtn.textContent = 'Copy from URL bar';
      setTimeout(() => { copyBtn.textContent = 'Copy local evidence link'; }, 1800);
    }
  });

  const resetBtn = el('button', 'Show all tracks', 'ghost-btn');
  resetBtn.type = 'button';
  resetBtn.id = 'clear-evidence-focus-btn';
  resetBtn.addEventListener('click', () => {
    spotlightTrackId = null;
    missingTrackNotice = null;
    trackFilter = '';
    byId('track-filter').value = '';
    trackSet = 'all';
    syncSegButtons('[data-track-set]', 'trackSet', 'all');
    trackZoom = '16384';
    syncSegButtons('[data-zoom]', 'zoom', '16384');
    const cond = v.condition || activeCondition || DEFAULT_CONDITION;
    updateUrl({ chrom: v.chrom, pos: v.pos, ref: v.ref, alt: v.alt, condition: cond !== DEFAULT_CONDITION ? cond : null });
    renderFocusedEvidenceBar();
    updateSummaryFocusHighlight();
    drawTracksCanvas();
  });

  actions.append(copyBtn, resetBtn);
  bar.append(metrics, actions);
  bar.hidden = false;
}

function updateSummaryFocusHighlight() {
  for (const card of document.querySelectorAll('.ag2-sum-card')) {
    card.classList.toggle('focused', card.dataset.trackId === spotlightTrackId);
  }
}

function focusEvidenceTrack(trackId, { scroll = true, syncUrl = true } = {}) {
  if (!currentPayload) return false;
  const tb = currentPayload.ag2.tracks_bundle;
  const v = currentPayload.variant;
  const track = tb.tracks.find((t) => t.id === trackId);
  if (!track) {
    spotlightTrackId = null;
    missingTrackNotice = trackId;
    renderFocusedEvidenceBar();
    updateSummaryFocusHighlight();
    drawTracksCanvas();
    return false;
  }

  missingTrackNotice = null;
  spotlightTrackId = track.id;
  trackMode = 'overlay';
  syncSegButtons('[data-track-mode]', 'trackMode', 'overlay');

  const nextSet = track.imputation_mode === 'observed' ? 'observed' : 'all';
  trackSet = nextSet;
  syncSegButtons('[data-track-set]', 'trackSet', nextSet);

  trackZoom = '4096';
  syncSegButtons('[data-zoom]', 'zoom', '4096');

  trackFilter = track.mark;
  byId('track-filter').value = track.mark;

  if (syncUrl) {
    const cond = v.condition || activeCondition || DEFAULT_CONDITION;
    updateUrl({ chrom: v.chrom, pos: v.pos, ref: v.ref, alt: v.alt, condition: cond !== DEFAULT_CONDITION ? cond : null, track: track.id });
  }

  renderFocusedEvidenceBar();
  updateSummaryFocusHighlight();
  drawTracksCanvas();

  if (scroll) {
    byId('ag2-tracks-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  return true;
}

function renderAg2Summary(payload) {
  const tb = payload.ag2.tracks_bundle;
  const v = payload.variant;
  const condCurie = v.condition || payload.condition?.curie || DEFAULT_CONDITION;
  const condLabel = v.condition_label || payload.condition?.label || getConditionLabel(condCurie);
  const mlpApplicable = Boolean(payload.ag2.scores);
  byId('ag2-summary-bin-badge').textContent = formatOneBasedSpan(v.chrom, tb.variant_bin.start, tb.variant_bin.end);

  const observedTracks = tb.tracks.filter((t) => t.imputation_mode === 'observed');
  const obsHistone = observedTracks.filter((t) => t.kind === 'histone').length;
  const obsAtac = observedTracks.filter((t) => t.kind === 'atac').length;
  const eyebrow = byId('ag2-summary-eyebrow');
  if (eyebrow) eyebrow.textContent = `AG2 VARIANT SUMMARY · ${condLabel.toUpperCase()} (${condCurie}) · 200 BP VARIANT BIN`;
  const chBadge = byId('ag2-summary-channel-badge');
  if (chBadge) chBadge.textContent = `Observed ${condLabel} (${observedTracks.length} channel${observedTracks.length === 1 ? '' : 's'})`;
  const ruleEl = byId('ag2-selection-rule');
  if (ruleEl) {
    ruleEl.textContent = observedTracks.length
      ? `Selection rule: top 3 observed ${condLabel} channels ranked by largest absolute 200 bp shift (|ALT − REF|) across ${obsHistone} observed Histone ChIP-seq + ${obsAtac} observed ATAC-seq channels. Imputed tracks are excluded from this summary and remain inspectable below.`
      : `No observed ${condLabel} channels are present in this track bundle; all ${tb.tracks.length} imputed AG2 channels remain inspectable below.`;
  }
  const epAg2 = byId('epistemic-ag2-text');
  if (epAg2) epAg2.textContent = `In silico ${condLabel} sequence prediction — not experimentally measured in ALT.`;
  const epMlp = byId('epistemic-mlp-item');
  if (epMlp) epMlp.hidden = !mlpApplicable;

  const ranked = [...observedTracks].sort(
    (a, b) => Math.abs(b.bin_delta) - Math.abs(a.bin_delta) || a.mark.localeCompare(b.mark),
  );
  const top3 = ranked.slice(0, 3);
  const cls = classifyObservedSummary(ranked);
  const callout = byId('ag2-summary-callout');

  if (!ranked.length) {
    callout.className = 'summary-callout muted-shift';
    callout.textContent = `No observed ${condLabel} channels are available in this track bundle; inspect imputed AG2 tracks below.`;
  } else if (!cls.evaluable.length) {
    const lead = top3[0];
    if (cls.naNonzero.length > 0) {
      callout.className = 'summary-callout';
      callout.textContent = `Relative % change is N/A (REF = 0) for all ${ranked.length} observed ${condLabel} channels, including ${cls.naNonzero.length} channel(s) with non-zero ALT predictions (largest ALT−REF: ${lead.mark} ${formatCompact(lead.bin_delta, true)}). Cannot classify as a small shift from relative % alone.`;
    } else {
      callout.className = 'summary-callout muted-shift';
      callout.textContent = `Relative % change is N/A (REF = 0) for all ${ranked.length} observed ${condLabel} channels (REF = 0 and ALT = 0 across all observed channels).`;
    }
  } else if (cls.ge1.length > 0) {
    const lead = top3[0];
    const dir = lead.bin_delta > 0 ? 'increase' : lead.bin_delta < 0 ? 'decrease' : 'no shift';
    const extras = [];
    if (cls.na.length > 0) {
      extras.push(`${cls.na.length} N/A (REF = 0${cls.naNonzero.length > 0 ? `, ${cls.naNonzero.length} with ALT ≠ 0` : ''})`);
    }
    if (cls.boundaryAmbiguous.length > 0) {
      extras.push(`${cls.boundaryAmbiguous.length} at rounded 1.0% boundary (legacy payload precision)`);
    }
    const extraStr = extras.length ? ` (${extras.join('; ')})` : '';
    callout.className = 'summary-callout';
    callout.textContent = `${cls.ge1.length} of ${cls.evaluable.length} evaluable observed ${condLabel} channels show ≥1% predicted relative shift in the 200 bp bin${extraStr}. Largest absolute shift: ${lead.mark} (${dir}, ALT−REF ${formatCompact(lead.bin_delta, true)}, ${formatRelPct(lead.bin_rel_pct, lead.bin_rel_ge_1pct)}).`;
  } else if (cls.boundaryAmbiguous.length > 0) {
    callout.className = 'summary-callout';
    const naPart = cls.na.length > 0 ? `; ${cls.na.length} channel(s) N/A (REF = 0)` : '';
    callout.textContent = `${cls.boundaryAmbiguous.length} of ${cls.evaluable.length} evaluable observed ${condLabel} channel(s) sit at the rounded 1.0% boundary in a legacy payload without unrounded 1% flags${naPart}; cannot classify as <1% or ≥1% without unrounded values.`;
  } else if (cls.naNonzero.length > 0) {
    callout.className = 'summary-callout';
    callout.textContent = `0 of ${cls.evaluable.length} evaluable observed ${condLabel} channels reach ≥1% relative change; ${cls.na.length} channel(s) are N/A (REF = 0), including ${cls.naNonzero.length} with non-zero ALT predictions (not classified as a small shift).`;
  } else {
    callout.className = 'summary-callout muted-shift';
    const naNote = cls.na.length > 0 ? ` (${cls.na.length} channel(s) N/A with REF = 0, ALT = 0)` : '';
    callout.textContent = `Small or near-zero predicted shift: 0 of ${cls.evaluable.length} evaluable observed ${condLabel} channels reach ≥1% relative change in this 200 bp bin${naNote}. Treat these differences as minor predicted variations rather than a strong chromatin change.`;
  }

  const grid = byId('ag2-summary-cards');
  grid.replaceChildren();
  for (const t of top3) {
    const card = el('article', undefined, `ag2-sum-card${t.id === spotlightTrackId ? ' focused' : ''}`);
    card.dataset.trackId = t.id;

    const top = el('div', undefined, 'ag2-sum-top');
    const dirText = t.bin_delta > 0 ? 'Increase ↑' : t.bin_delta < 0 ? 'Decrease ↓' : 'No change —';
    const dirCls = t.bin_delta > 0 ? 'badge positive' : t.bin_delta < 0 ? 'badge warn' : 'badge';
    top.append(el('span', t.mark, 'ag2-sum-mark'), el('span', dirText, dirCls));
    card.append(top);

    const vals = el('div', undefined, 'ag2-sum-vals');
    function sCell(label, valStr, rawTitle, extraCls, relStr) {
      const c = el('div', undefined, 'ag2-sum-cell');
      c.title = rawTitle;
      c.append(el('span', label, 'ag2-sum-k'), el('span', valStr, `ag2-sum-v${extraCls ? ` ${extraCls}` : ''}`));
      if (relStr !== undefined) c.append(el('span', relStr, 'ag2-sum-rel'));
      return c;
    }
    const relDisplay = formatRelPct(t.bin_rel_pct, t.bin_rel_ge_1pct);
    vals.append(
      sCell('REF', formatCompact(t.bin_ref, false), `AG2 200 bp REF: ${t.bin_ref}`, 'sum-ref'),
      sCell('ALT', formatCompact(t.bin_alt, false), `AG2 200 bp ALT: ${t.bin_alt}`, 'sum-alt'),
      sCell(
        'ALT − REF',
        formatCompact(t.bin_delta, true),
        `AG2 200 bp ALT−REF: ${t.bin_delta} (${relDisplay})`,
        `sum-delta ${t.bin_delta > 0 ? 'delta-pos' : t.bin_delta < 0 ? 'delta-neg' : ''}`,
        relDisplay,
      ),
    );
    card.append(vals);

    const jumpBtn = el('button', `View ${t.mark} Evidence Track →`, 'evidence-jump-btn');
    jumpBtn.type = 'button';
    jumpBtn.dataset.evidenceTrackId = t.id;
    jumpBtn.addEventListener('click', () => focusEvidenceTrack(t.id, { scroll: true }));
    card.append(jumpBtn);

    grid.append(card);
  }
}

function renderWorkspace(payload, { requestedTrackId = null } = {}) {
  byId('studio-hero').classList.add('compact');
  byId('query-studio').classList.add('has-result');
  byId('workspace').hidden = false;
  spotlightTrackId = null;
  missingTrackNotice = null;
  trackFilter = '';
  byId('track-filter').value = '';
  trackMode = 'overlay';
  syncSegButtons('[data-track-mode]', 'trackMode', 'overlay');
  trackSet = 'core';
  syncSegButtons('[data-track-set]', 'trackSet', 'core');
  trackZoom = '16384';
  syncSegButtons('[data-zoom]', 'zoom', '16384');
  renderFocusedEvidenceBar();

  const v = payload.variant;
  const cc = payload.cross_check;
  const cache = payload.cache;
  const condCurie = v.condition || payload.condition?.curie || DEFAULT_CONDITION;
  const condLabel = v.condition_label || payload.condition?.label || getConditionLabel(condCurie);
  document.title = `${v.rsid || `${v.chrom}:${v.pos}`} (${v.ref}>${v.alt}) · ${condLabel} · Epigenome Lens`;

  // 1. Telemetry Banner
  const banner = byId('telemetry-banner');
  banner.replaceChildren();
  const top = el('div', undefined, 'telemetry-top');
  const left = el('div');
  const titleRow = el('div', undefined, 'telemetry-title-row');
  titleRow.append(
    el('h2', `${v.chrom}:${integer.format(v.pos)}`, 'telemetry-title'),
    nucleotidePair(v.ref, v.alt),
  );
  if (v.rsid) titleRow.append(el('span', v.rsid, 'badge'));
  left.append(titleRow);

  const meta = el('div', undefined, 'telemetry-meta');
  if (v.genes && v.genes.length) {
    for (const g of v.genes) meta.append(el('span', g, 'gene-tag'));
  }
  meta.append(el('span', `${condLabel} (${condCurie}) · 16 kb context · ${payload.ag2.tracks_bundle.tracks.length} AG2 tracks`, 'hint'));
  left.append(meta);

  const badges = el('div', undefined, 'telemetry-badges');
  // Cache provenance pill
  let cacheLabel = 'From Cache; No API calls';
  if (payload.byok_mock === true) {
    cacheLabel = 'Mock BYOK · No upstream calls · Not cached';
  } else if (cache.tier === 'byok_live') {
    cacheLabel = 'Live AG2 BYOK · Result not stored';
  } else if (cache.tier === 'byok_memo') {
    cacheLabel = 'From existing AG2 memo · No API calls';
  } else if (cache.tier === 'live_cached') {
    cacheLabel = `Live Query (${cache.elapsed_seconds}s) · ${formatRpcSummary(cache.rpc)} · Cached`;
  }
  badges.append(el('span', cacheLabel, 'badge ag2'));

  // AG1 Cross-Check pill (secondary optional disclosure)
  if (cc.has_discrepancy) {
    const discBtn = el('button', 'AG1 Discrepancy Found ↓', 'badge warn clickable');
    discBtn.type = 'button';
    discBtn.addEventListener('click', () => {
      setAg1Expanded(true);
      byId('ag1-discrepancy-section').scrollIntoView({ behavior: 'smooth' });
    });
    badges.append(discBtn);
  } else if (cc.ag1_supported === false) {
    const naBadge = el('span', cc.ag1_checked === false ? 'AG1 Cross-Check: Not run' : 'AG1 Cross-Check: No shared tracks', 'badge');
    naBadge.title = cc.summary;
    badges.append(naBadge);
  } else {
    const okBadge = el('span', 'AG1 Cross-Check: Concordant ✓', 'badge positive');
    okBadge.title = cc.summary;
    badges.append(okBadge);
  }

  top.append(left, badges);
  banner.append(top);

  if (payload.sequence_context) {
    const seqRow = el('div', undefined, 'telemetry-seq-row');
    seqRow.append(
      el('span', 'GRCh38 21 bp Sequence Context', 'hint'),
      sequenceRibbon(payload.sequence_context, v.alt),
    );
    banner.append(seqRow);
  }

  // 1b. First-Screen AG2 200 bp Summary
  renderAg2Summary(payload);

  // 2. AG2 Chromatin Score Cards (K562 Frozen MLP only)
  const mlpSection = byId('mlp-scores-section');
  const scoreGrid = byId('ag2-score-cards');
  scoreGrid.replaceChildren();
  if (payload.ag2.scores) {
    mlpSection.hidden = false;
    const discLabelSet = new Set((cc.diverging_labels || []).map((d) => d.label));

    for (const [label, threshold] of Object.entries(payload.thresholds)) {
      const metaInfo = LABEL_META[label] || { name: label, short: label };
      const sc = payload.ag2.scores[label];
      const hasLabelDisc = discLabelSet.has(label);

      const card = el('article', undefined, `score-card${hasLabelDisc ? ' has-disc' : ''}`);
      const head = el('div', undefined, 'score-card-top');
      const titleWrap = el('div');
      titleWrap.append(el('h3', metaInfo.name), el('span', `${label} · T = ${Number(threshold.toPrecision(4))}`, 'score-card-code'));
      head.append(titleWrap);
      if (hasLabelDisc) head.append(el('span', 'AG1 Diff', 'badge warn'));
      else if (sc.ref_positive !== sc.alt_positive) head.append(el('span', 'Crossing', 'badge ag2'));
      card.append(head);

      const metrics = el('div', undefined, 'score-metrics-row');
      function mBox(k, val, call, signed) {
        const box = el('div', undefined, 'metric-box');
        box.title = String(val);
        box.append(el('span', k, 'metric-k'));
        const valCls = signed ? (val > 0 ? 'metric-v delta-pos' : val < 0 ? 'metric-v delta-neg' : 'metric-v') : 'metric-v';
        box.append(el('span', formatCompact(val, signed), valCls));
        if (call !== undefined) {
          box.append(el('span', call ? '≥ Threshold' : '< Threshold', `metric-call ${call ? 'pos' : 'neg'}`));
        }
        return box;
      }
      metrics.append(
        mBox('AG2 REF', sc.ref, sc.ref_positive, false),
        mBox('AG2 ALT', sc.alt, sc.alt_positive, false),
        mBox('ALT − REF', sc.delta, undefined, true),
      );
      card.append(metrics);

      const svgWrap = el('div', undefined, 'track-svg-wrap');
      let zoomed = false;
      const bar = el('div', undefined, 'track-svg-bar');
      bar.append(el('span', '○ REF → ● ALT'));
      const zoomBtn = el('button', 'Zoom local', 'scale-btn');
      zoomBtn.type = 'button';
      bar.append(zoomBtn);
      const svgHost = el('div');
      svgHost.append(buildSingleModelTrack(sc, threshold, false));
      zoomBtn.addEventListener('click', () => {
        zoomed = !zoomed;
        zoomBtn.classList.toggle('active', zoomed);
        zoomBtn.textContent = zoomed ? 'Full [0–1]' : 'Zoom local';
        svgHost.replaceChildren(buildSingleModelTrack(sc, threshold, zoomed));
      });
      svgWrap.append(bar, svgHost);
      card.append(svgWrap);
      scoreGrid.append(card);
    }
  } else {
    mlpSection.hidden = true;
  }

  // 3. AG2 Top Perturbed Tracks Waterfall & Multi-Track Canvas
  const tb = payload.ag2.tracks_bundle;
  const coreBtn = document.querySelector('[data-track-set="core"]');
  const obsCount = tb.tracks.filter((t) => t.imputation_mode === 'observed').length;
  const coreObsCount = tb.tracks.filter((t) => t.core && t.imputation_mode === 'observed').length;
  const obsBtn = document.querySelector('[data-track-set="observed"]');
  const allBtn = document.querySelector('[data-track-set="all"]');
  if (coreBtn) coreBtn.textContent = `Core ${condLabel} (${coreObsCount || tb.tracks.filter((t) => t.core).length})`;
  if (obsBtn) obsBtn.textContent = `All Observed (${obsCount})`;
  if (allBtn) allBtn.textContent = `All AG2 Marks (${tb.tracks.length})`;
  byId('variant-bin-label').textContent = `Variant 200 bp bin (1-based): ${formatOneBasedSpan(v.chrom, tb.variant_bin.start, tb.variant_bin.end)}`;
  renderWaterfall(payload.ag2.top_perturbed);
  if (requestedTrackId) {
    const matched = focusEvidenceTrack(requestedTrackId, { scroll: true, syncUrl: false });
    if (!matched) drawTracksCanvas();
  } else {
    drawTracksCanvas();
  }

  // 4. Secondary Collapsible AG1 Discrepancy Inspector (HIDDEN WHEN CONCORDANT; COLLAPSED BY DEFAULT!)
  const discSection = byId('ag1-discrepancy-section');
  if (cc.has_discrepancy && payload.ag1) {
    discSection.hidden = false;
    setAg1Expanded(false);
    renderDiscrepancyInspector(payload);
  } else {
    discSection.hidden = true;
    setAg1Expanded(false);
  }

  // 5. Provenance & Optional ClinVar Context
  renderProvenance(payload);
}

/* ── Top Perturbed Tracks Waterfall ───────────────────────────────── */
function renderWaterfall(topList) {
  const host = byId('waterfall-list');
  host.replaceChildren();
  const maxAbs = Math.max(1e-6, ...topList.map((t) => Math.abs(t.bin_delta)));

  for (const t of topList) {
    const btn = el('button', undefined, 'wf-item');
    btn.type = 'button';
    btn.title = `${t.mark} (${t.imputation_mode}): REF ${t.bin_ref} → ALT ${t.bin_alt} (Δ ${formatCompact(t.bin_delta, true)}${t.bin_rel_pct !== null ? `, ${t.bin_rel_pct > 0 ? '+' : ''}${t.bin_rel_pct}%` : ''})`;

    const markCol = el('div', undefined, 'wf-mark');
    markCol.append(document.createTextNode(t.mark), el('span', t.imputation_mode === 'observed' ? 'observed' : 'imputed', 'wf-imp'));

    const svg = svgEl('svg', { viewBox: '0 0 100 14', class: 'wf-bar-svg', 'aria-hidden': 'true' });
    const w = t.bin_delta === 0 ? 0 : Math.max(2, (Math.abs(t.bin_delta) / maxAbs) * 48);
    const isPos = t.bin_delta >= 0;
    svg.append(svgEl('rect', {
      x: isPos ? 50 : 50 - w,
      y: 3,
      width: w,
      height: 8,
      rx: 2,
      fill: isPos ? 'var(--pos)' : 'var(--accent-hot)',
    }));

    const val = el('span', formatCompact(t.bin_delta, true), `wf-val ${t.bin_delta === 0 ? '' : isPos ? 'delta-pos' : 'delta-neg'}`);
    btn.append(markCol, svg, val);
    btn.addEventListener('click', () => focusEvidenceTrack(t.id, { scroll: false }));
    host.append(btn);
  }
}

/* ── AG2 Multi-Track HiDPI Perturbation Canvas ────────────────────── */
function visibleTracks() {
  if (!currentPayload) return [];
  const tb = currentPayload.ag2.tracks_bundle;
  if (trackZoom === 'fine' && tb.fine_atac) {
    const obsAtac = tb.tracks.find((t) => t.kind === 'atac' && t.imputation_mode === 'observed');
    return [{
      id: 'fine_atac',
      mark: 'ATAC (Fine 4 bp)',
      imputation_mode: 'observed',
      ref: tb.fine_atac.ref,
      alt: tb.fine_atac.alt,
      delta: tb.fine_atac.delta,
      bin_ref: obsAtac ? obsAtac.bin_ref : 0,
      bin_alt: obsAtac ? obsAtac.bin_alt : 0,
      bin_delta: obsAtac ? obsAtac.bin_delta : 0,
      isFine: true,
    }];
  }
  if (spotlightTrackId) {
    const exact = tb.tracks.find((t) => t.id === spotlightTrackId);
    if (exact && (!trackFilter.trim() || exact.mark.toUpperCase().includes(trackFilter.trim().toUpperCase()))) {
      return [exact];
    }
  }
  let list = tb.tracks;
  if (trackSet === 'core') {
    // Pick best representative (observed preferred, else imputed_supported e.g. H3K9me3) for each core mark
    const seen = new Set();
    list = [];
    for (const t of tb.tracks) {
      if (t.core && !seen.has(t.mark)) {
        seen.add(t.mark);
        list.push(t);
      }
    }
  } else if (trackSet === 'observed') {
    list = tb.tracks.filter((t) => t.imputation_mode === 'observed');
  }

  const f = trackFilter.trim().toUpperCase();
  if (f) list = list.filter((t) => t.mark.toUpperCase().includes(f) || t.assay.toUpperCase().includes(f));
  return list;
}

function drawTracksCanvas() {
  const canvas = byId('tracks-canvas');
  if (!canvas || !currentPayload) return;
  const tracks = visibleTracks();
  canvas.dataset.visibleTrackCount = String(tracks.length);
  const tb = currentPayload.ag2.tracks_bundle;
  const v = currentPayload.variant;

  const isFine = trackZoom === 'fine' && tb.fine_atac;
  const rowH = isFine ? 140 : (tracks.length === 1 ? 132 : 66);
  const headerH = 26;
  const footerH = 14;
  const totalH = Math.max(120, headerH + tracks.length * rowH + footerH);
  const width = Math.max(320, canvas.parentElement.clientWidth);
  const dpr = Math.min(window.devicePixelRatio || 1, 2);

  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(totalH * dpr);
  canvas.style.height = `${totalH}px`;

  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, totalH);

  const labelW = 132;
  const rightPad = 18;
  const plotW = width - labelW - rightPad;

  const rootStyle = getComputedStyle(document.documentElement);
  const readVar = (name) => rootStyle.getPropertyValue(name).trim();
  const cLine = readVar('--line');
  const cMuted = readVar('--muted');
  const cInk = readVar('--ink');
  const cAg2 = readVar('--ag2');
  const cAg2Soft = readVar('--ag2-soft');
  const cPos = readVar('--pos');
  const cHot = readVar('--accent-hot');

  if (!tracks.length) {
    ctx.fillStyle = cMuted;
    ctx.font = '600 13px -apple-system, sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('No tracks match the current filter.', width / 2, totalH / 2);
    return;
  }

  // Compute visible genomic window
  const fullStart = isFine ? tb.fine_atac.start : tb.context.start;
  const fullEnd = isFine ? tb.fine_atac.end : tb.context.end;
  const fullLen = fullEnd - fullStart;
  const zoomBp = isFine ? fullLen : Math.min(fullLen, Number(trackZoom) || fullLen);
  let winStart = Math.max(fullStart, Math.min(fullEnd - zoomBp, Math.round(v.pos - 1 - zoomBp / 2)));
  let winEnd = winStart + zoomBp;

  const nBins = tracks[0].ref.length;
  const binBp = fullLen / nBins;
  const i0 = Math.max(0, Math.floor((winStart - fullStart) / binBp));
  const i1 = Math.min(nBins, Math.ceil((winEnd - fullStart) / binBp));
  const visN = Math.max(1, i1 - i0);

  byId('track-window-range').textContent = `${formatOneBasedSpan(v.chrom, winStart, winEnd)} (${integer.format(winEnd - winStart)} bp · 1-based)`;

  // Top coordinate ruler (1-based inclusive display)
  ctx.fillStyle = cMuted;
  ctx.font = '600 10px "SF Mono", ui-monospace, Menlo, monospace';
  ctx.textBaseline = 'middle';
  for (let t = 0; t <= 4; t += 1) {
    const frac = t / 4;
    const x = labelW + frac * plotW;
    const bp = t === 0 ? winStart + 1 : Math.round(winStart + frac * (winEnd - winStart));
    ctx.textAlign = t === 0 ? 'left' : t === 4 ? 'right' : 'center';
    ctx.fillText(integer.format(bp), x, 13);
  }
  ctx.strokeStyle = cLine;
  ctx.beginPath();
  ctx.moveTo(0, headerH + 0.5);
  ctx.lineTo(width, headerH + 0.5);
  ctx.stroke();

  const snvFrac = (v.pos - 1 - winStart) / (winEnd - winStart);
  const snvX = labelW + snvFrac * plotW;

  // Soft shaded 200 bp variant bin highlight across all tracks
  const vbLeft = Math.max(0, (tb.variant_bin.start - winStart) / (winEnd - winStart));
  const vbRight = Math.min(1, (tb.variant_bin.end - winStart) / (winEnd - winStart));
  if (vbRight > vbLeft) {
    ctx.save();
    ctx.fillStyle = cAg2Soft;
    ctx.globalAlpha = 0.65;
    ctx.fillRect(labelW + vbLeft * plotW, headerH, Math.max(3, (vbRight - vbLeft) * plotW), totalH - headerH - footerH);
    ctx.restore();
  }

  // Draw each track row
  tracks.forEach((tr, rowIdx) => {
    const yTop = headerH + rowIdx * rowH;
    const yBot = yTop + rowH;
    const padY = 9;
    const plotH = rowH - padY * 2;

    // Row separator
    ctx.strokeStyle = cLine;
    ctx.beginPath();
    ctx.moveTo(0, yBot + 0.5);
    ctx.lineTo(width, yBot + 0.5);
    ctx.stroke();

    // Left track label column
    ctx.fillStyle = cInk;
    ctx.font = '700 11.5px "SF Mono", ui-monospace, Menlo, monospace';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    ctx.fillText(tr.mark, 12, yTop + 11);

    ctx.fillStyle = cMuted;
    ctx.font = '500 9.5px -apple-system, sans-serif';
    ctx.fillText(tr.imputation_mode === 'observed' ? 'observed' : 'imputed', 12, yTop + 26);

    const deltaStr = `Δ ${formatCompact(tr.bin_delta, true)}`;
    ctx.fillStyle = tr.bin_delta > 0 ? cPos : tr.bin_delta < 0 ? cHot : cMuted;
    ctx.font = '600 9.5px "SF Mono", ui-monospace, Menlo, monospace';
    ctx.fillText(deltaStr, 12, yTop + 40);

    const sliceLen = Math.max(0, i1 - i0);
    if (trackMode === 'delta') {
      let maxAbs = 1e-4;
      for (let j = 0; j < sliceLen; j += 1) {
        const a = Math.abs(tr.delta[i0 + j]);
        if (a > maxAbs) maxAbs = a;
      }
      const midY = yTop + rowH / 2;
      ctx.strokeStyle = cLine;
      ctx.beginPath();
      ctx.moveTo(labelW, midY + 0.5);
      ctx.lineTo(labelW + plotW, midY + 0.5);
      ctx.stroke();

      const barW = Math.max(1.5, plotW / visN);
      for (let j = 0; j < sliceLen; j += 1) {
        const val = tr.delta[i0 + j];
        const h = (val / maxAbs) * (plotH / 2);
        const x = labelW + (j / visN) * plotW;
        ctx.fillStyle = val >= 0 ? cPos : cHot;
        if (val >= 0) ctx.fillRect(x, midY - h, Math.max(1, barW - 0.5), Math.max(0.8, h));
        else ctx.fillRect(x, midY, Math.max(1, barW - 0.5), Math.max(0.8, -h));
      }

      // Scale hint top-right
      ctx.fillStyle = cMuted;
      ctx.font = '500 9px "SF Mono", ui-monospace, Menlo, monospace';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'top';
      ctx.fillText(`±${formatCompact(maxAbs, false)}`, labelW + plotW - 2, yTop + 4);
    } else {
      let maxVal = 1e-4;
      for (let j = 0; j < sliceLen; j += 1) {
        if (tr.ref[i0 + j] > maxVal) maxVal = tr.ref[i0 + j];
        if (tr.alt[i0 + j] > maxVal) maxVal = tr.alt[i0 + j];
      }
      const baseY = yBot - padY;

      function drawArea(arr, strokeCol, fillCol, alpha) {
        if (!sliceLen) return;
        ctx.save();
        ctx.beginPath();
        for (let j = 0; j < sliceLen; j += 1) {
          const x = labelW + ((j + 0.5) / visN) * plotW;
          const y = baseY - (arr[i0 + j] / maxVal) * plotH;
          if (j === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = strokeCol;
        ctx.lineWidth = 1.6;
        ctx.stroke();
        if (fillCol) {
          ctx.lineTo(labelW + ((sliceLen - 0.5) / visN) * plotW, baseY);
          ctx.lineTo(labelW + (0.5 / visN) * plotW, baseY);
          ctx.closePath();
          ctx.globalAlpha = alpha;
          ctx.fillStyle = fillCol;
          ctx.fill();
        }
        ctx.restore();
      }

      if (trackMode === 'ref') {
        drawArea(tr.ref, cMuted, cMuted, 0.16);
      } else if (trackMode === 'alt') {
        drawArea(tr.alt, cAg2, cAg2, 0.18);
      } else {
        drawArea(tr.ref, cMuted, cMuted, 0.12);
        drawArea(tr.alt, cAg2, cAg2, 0.16);
      }

      ctx.fillStyle = cMuted;
      ctx.font = '500 9px "SF Mono", ui-monospace, Menlo, monospace';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'top';
      ctx.fillText(`max ${formatCompact(maxVal, false)}`, labelW + plotW - 2, yTop + 4);
    }
  });

  // Vertical dashed SNV marker across all tracks
  if (snvFrac >= 0 && snvFrac <= 1) {
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = cHot;
    ctx.lineWidth = 1.25;
    ctx.beginPath();
    ctx.moveTo(snvX, headerH);
    ctx.lineTo(snvX, totalH - footerH);
    ctx.stroke();
    ctx.restore();
  }

  // Hover synchronized crosshair
  if (hoverBinFrac !== null && hoverBinFrac >= 0 && hoverBinFrac <= 1) {
    const hx = labelW + hoverBinFrac * plotW;
    ctx.save();
    ctx.strokeStyle = cInk;
    ctx.globalAlpha = 0.45;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(hx, headerH);
    ctx.lineTo(hx, totalH - footerH);
    ctx.stroke();
    ctx.restore();

    const binIdx = Math.min(i1 - 1, Math.max(i0, i0 + Math.floor(hoverBinFrac * visN)));
    const bpPos = Math.min(fullEnd, Math.max(fullStart + 1, Math.floor(fullStart + (binIdx + 0.5) * binBp) + 1));
    const activeTr = hoveredTrackIdx >= 0 && hoveredTrackIdx < tracks.length ? tracks[hoveredTrackIdx] : tracks[0];
    byId('track-hover-readout').textContent =
      `${activeTr.mark} @ ${v.chrom}:${integer.format(bpPos)} · REF ${formatCompact(activeTr.ref[binIdx], false)} · ALT ${formatCompact(activeTr.alt[binIdx], false)} · Δ ${formatCompact(activeTr.delta[binIdx], true)}`;
  }
}

/* ── Conditional AG1 Discrepancy Inspector ────────────────────────── */
function renderDiscrepancyInspector(payload) {
  const cc = payload.cross_check;
  byId('ag1-disc-summary').textContent = cc.summary;
  const reasons = [];
  if (cc.threshold_discrepancy) reasons.push('Threshold Call');
  if (cc.track_discrepancy) reasons.push('Track Direction');
  byId('ag1-disc-badge').textContent = reasons.join(' + ');

  // 1. Score & Threshold Diff Table (K562 MLP only)
  const diffPanel = byId('ag1-score-diff-panel');
  const table = byId('ag1-score-diff-table');
  table.replaceChildren();
  if (payload.ag2.scores && payload.ag1.scores) {
    if (diffPanel) diffPanel.hidden = false;
    const thead = el('thead');
    const hr = el('tr');
    for (const col of ['Label', 'Model', 'REF', 'ALT', 'ALT − REF']) {
      const th = el('th', col);
      th.scope = 'col';
      hr.append(th);
    }
    thead.append(hr);
    const tbody = el('tbody');

    const discLabelSet = new Set((cc.diverging_labels || []).map((d) => d.label));
    for (const label of Object.keys(payload.thresholds)) {
      const meta = LABEL_META[label] || { short: label };
      const isHot = discLabelSet.has(label);
      for (const [modelKey, scoresObj] of [['AG2', payload.ag2.scores[label]], ['AG1', payload.ag1.scores[label]]]) {
        const tr = el('tr', undefined, isHot ? 'row-hot' : '');
        const lblCell = el('td', modelKey === 'AG2' ? meta.short : '');
        const modCell = el('td');
        modCell.append(el('span', modelKey, `badge ${modelKey.toLowerCase()}`));

        function cCell(val, pos) {
          const td = el('td', undefined, 'num');
          td.title = String(val);
          td.append(
            el('div', formatCompact(val, false)),
            el('span', pos ? '≥ T' : '< T', `badge${pos ? ' positive' : ''}`),
          );
          return td;
        }

        const dTd = el('td', formatCompact(scoresObj.delta, true), `num ${scoresObj.delta > 0 ? 'delta-pos' : scoresObj.delta < 0 ? 'delta-neg' : ''}`);
        dTd.title = String(scoresObj.delta);
        tr.append(lblCell, modCell, cCell(scoresObj.ref, scoresObj.ref_positive), cCell(scoresObj.alt, scoresObj.alt_positive), dTd);
        tbody.append(tr);
      }
    }
    table.append(thead, tbody);
  } else if (diffPanel) {
    diffPanel.hidden = true;
  }

  // 2. AG2 vs AG1 Perturbation Track Selector & Overlay
  const sel = byId('ag1-track-select');
  sel.replaceChildren();
  const compTracks = payload.ag1.comparison_tracks || [];
  const fmtRel = (v) => (v === null || v === undefined ? 'n/a' : `${v > 0 ? '+' : ''}${v}%`);
  compTracks.forEach((tr, idx) => {
    const opt = el('option', `${tr.mark}${tr.opposite_ge1pct ? ' ★ Opposite ≥1%' : ''} (AG2 ${fmtRel(tr.ag2_rel_pct)} vs AG1 ${fmtRel(tr.ag1_rel_pct)})`);
    opt.value = String(idx);
    sel.append(opt);
  });
  sel.onchange = () => drawAg1OverlayCanvas();
  drawAg1OverlayCanvas();
}

function drawAg1OverlayCanvas() {
  const canvas = byId('ag1-overlay-canvas');
  if (!canvas || !currentPayload || !currentPayload.ag1 || byId('ag1-discrepancy-section').hidden || byId('ag1-disc-body').hidden) return;
  const compTracks = currentPayload.ag1.comparison_tracks || [];
  if (!compTracks.length) return;

  const idx = Number(byId('ag1-track-select').value) || 0;
  const tr = compTracks[idx] || compTracks[0];
  const tb = currentPayload.ag2.tracks_bundle;
  const v = currentPayload.variant;

  const wrap = canvas.parentElement;
  const width = Math.max(260, wrap.clientWidth);
  const height = Math.max(190, wrap.clientHeight);
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);

  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const pad = { top: 24, right: 16, bottom: 26, left: 48 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  // Focus on central 4 kb around SNV so divergence is super readable
  const n = tr.ag2_delta.length;
  const centerBin = Math.floor(((v.pos - 1 - tb.context.start) / (tb.context.end - tb.context.start)) * n);
  const halfBins = Math.min(Math.floor(n / 2), 20); // ~5 kb centered on SNV
  const i0 = Math.max(0, centerBin - halfBins);
  const i1 = Math.min(n, i0 + halfBins * 2);
  const d2 = tr.ag2_delta.slice(i0, i1);
  const d1 = tr.ag1_delta.slice(i0, i1);

  let maxAbs = 1e-4;
  for (let i = 0; i < d2.length; i += 1) {
    maxAbs = Math.max(maxAbs, Math.abs(d2[i]), Math.abs(d1[i]));
  }

  const midY = pad.top + plotH / 2;
  const cLine = cssVar('--line');
  const cMuted = cssVar('--muted');
  const cAg2 = cssVar('--ag2');
  const cAg1 = cssVar('--ag1');
  const cHot = cssVar('--accent-hot');

  // Zero axis + bounds
  ctx.strokeStyle = cLine;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(pad.left, midY + 0.5);
  ctx.lineTo(pad.left + plotW, midY + 0.5);
  ctx.stroke();

  ctx.fillStyle = cMuted;
  ctx.font = '10px "SF Mono", ui-monospace, Menlo, monospace';
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  ctx.fillText(`+${formatCompact(maxAbs, false)}`, pad.left - 6, pad.top + 4);
  ctx.fillText('0', pad.left - 6, midY);
  ctx.fillText(`-${formatCompact(maxAbs, false)}`, pad.left - 6, pad.top + plotH - 4);

  // SNV marker
  const snvFrac = (centerBin - i0 + 0.5) / Math.max(1, d2.length);
  const snvX = pad.left + snvFrac * plotW;
  ctx.save();
  ctx.setLineDash([4, 3]);
  ctx.strokeStyle = cHot;
  ctx.beginPath();
  ctx.moveTo(snvX, pad.top);
  ctx.lineTo(snvX, pad.top + plotH);
  ctx.stroke();
  ctx.restore();

  function drawDeltaLine(arr, color, dashed) {
    ctx.save();
    if (dashed) ctx.setLineDash([5, 3]);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.1;
    ctx.beginPath();
    for (let i = 0; i < arr.length; i += 1) {
      const x = pad.left + ((i + 0.5) / arr.length) * plotW;
      const y = midY - (arr[i] / maxAbs) * (plotH / 2 - 4);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
    ctx.restore();
  }

  drawDeltaLine(d1, cAg1, true);
  drawDeltaLine(d2, cAg2, false);

  // Legend top-left
  ctx.font = '700 10.5px -apple-system, sans-serif';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  ctx.fillStyle = cAg2;
  ctx.fillText('━ AG2 (ALT−REF)', pad.left + 4, 6);
  ctx.fillStyle = cAg1;
  ctx.fillText('╌ AG1 (ALT−REF)', pad.left + 118, 6);

  const fmtRel = (v) => (v === null || v === undefined ? 'n/a' : `${v > 0 ? '+' : ''}${v}%`);
  byId('ag1-overlay-meta').textContent =
    `${tr.mark} 200 bp variant bin · AG2: ${fmtRel(tr.ag2_rel_pct)} vs AG1: ${fmtRel(tr.ag1_rel_pct)}${tr.opposite_ge1pct ? ' (Opposite ≥1% direction)' : ''}`;
}

/* ── Provenance & ClinVar Panel ───────────────────────────────────── */
function renderProvenance(payload) {
  const panel = byId('provenance-panel');
  panel.replaceChildren();
  const grid = el('div', undefined, 'prov-grid');

  const pBox = el('div', undefined, 'prov-box');
  pBox.append(el('h3', 'AG2 Run Provenance'));
  const dl1 = el('dl', undefined, 'prov-dl');
  const p = payload.ag2.tracks_bundle.provenance;
  const condCurie = payload.variant.condition || p.condition || DEFAULT_CONDITION;
  const condLabel = payload.variant.condition_label || getConditionLabel(condCurie);
  const provRows = [
    ['Assembly', 'GRCh38 · 1-based inclusive'],
    ['API / SDK', `${p.api_version} · SDK ${p.sdk_version}`],
    ['Checkpoint', p.model_version],
    ['Condition', `${condCurie} (${condLabel})`],
    ['MLP Policy', payload.ag2.scores ? p.track_policy : (payload.cache.tier.startsWith('byok_') ? 'Not run for BYOK' : 'Omitted (frozen MLP is K562-only)')],
    ['This Request', `${payload.cache.tier} · ${formatRpcSummary(payload.cache.rpc)}`],
  ];
  if (payload.cache.origin_rpc && payload.cache.tier === 'server_cache') {
    provRows.push(['Initial Fetch', formatRpcSummary(payload.cache.origin_rpc)]);
  }
  for (const [k, val] of provRows) {
    dl1.append(el('dt', k), el('dd', String(val), 'num'));
  }
  pBox.append(dl1);
  grid.append(pBox);

  const cv = payload.variant.clinvar;
  if (cv) {
    const cBox = el('div', undefined, 'prov-box');
    cBox.append(el('h3', 'Preserved ClinVar Context (Not Model Truth)'));
    const dl2 = el('dl', undefined, 'prov-dl');
    const stars = '★'.repeat(cv.stars) + '☆'.repeat(4 - cv.stars);
    dl2.append(
      el('dt', 'Significance'), el('dd', cv.clinical_significance || '—'),
      el('dt', 'Review Status'), el('dd', `${stars} (${cv.stars}/4 · ${cv.review_status})`),
      el('dt', 'Conditions'), el('dd', (cv.phenotypes || []).slice(0, 3).join('; ') || '—'),
    );
    const linkEl = el('a', `VCV ${cv.clinvar_variation_id} ↗`);
    linkEl.href = `https://www.ncbi.nlm.nih.gov/clinvar/variation/${cv.clinvar_variation_id}/`;
    linkEl.target = '_blank';
    linkEl.rel = 'noopener noreferrer';
    dl2.append(el('dt', 'Record'), el('dd').appendChild(linkEl).parentNode);
    cBox.append(dl2);
    grid.append(cBox);
  }

  panel.append(grid);
  panel.hidden = false;
}

/* ── Control Helpers & Event Wiring ───────────────────────────────── */
function syncSegButtons(selector, dataKey, value) {
  for (const b of document.querySelectorAll(selector)) {
    b.classList.toggle('active', b.dataset[dataKey] === value);
  }
}

function bindEvents() {
  byId('brand-link').addEventListener('click', (e) => {
    e.preventDefault();
    beginNavigation();
    currentPayload = null;
    byId('workspace').hidden = true;
    byId('studio-hero').classList.remove('compact');
    byId('query-studio').classList.remove('has-result');
    clearFeedback();
    byId('query-input').value = '';
    byId('clear-input').hidden = true;
    history.pushState(null, '', location.pathname);
    document.title = 'Epigenome Lens · AlphaGenome Query & Perturbation Studio';
  });

  byId('queue-drawer-btn').addEventListener('click', () => {
    const drawer = byId('queue-drawer');
    drawer.hidden = !drawer.hidden;
    if (!drawer.hidden) refreshStatus();
  });
  byId('close-queue-drawer').addEventListener('click', () => { byId('queue-drawer').hidden = true; });
  byId('refresh-queue-btn').addEventListener('click', () => refreshStatus());

  byId('query-form').addEventListener('submit', (e) => {
    e.preventDefault();
    runTextQuery(byId('query-input').value);
  });

  const condSel = byId('condition-select');
  condSel?.addEventListener('change', () => syncConditionUi(condSel.value));

  const input = byId('query-input');
  input.addEventListener('input', () => {
    byId('clear-input').hidden = !input.value;
    hideSuggest();
    suggestTimer = setTimeout(() => fetchSuggestions(input.value), 140);
  });
  input.addEventListener('blur', () => setTimeout(hideSuggest, 150));

  byId('clear-input').addEventListener('click', () => {
    input.value = '';
    byId('clear-input').hidden = true;
    hideSuggest();
    input.focus();
  });

  byId('ag1-disc-toggle').addEventListener('click', () => {
    setAg1Expanded(!ag1Expanded);
  });

  // Track controls
  for (const btn of document.querySelectorAll('[data-track-mode]')) {
    btn.addEventListener('click', () => {
      trackMode = btn.dataset.trackMode;
      syncSegButtons('[data-track-mode]', 'trackMode', trackMode);
      drawTracksCanvas();
    });
  }
  for (const btn of document.querySelectorAll('[data-track-set]')) {
    btn.addEventListener('click', () => {
      spotlightTrackId = null;
      trackFilter = '';
      byId('track-filter').value = '';
      trackSet = btn.dataset.trackSet;
      if (trackZoom === 'fine') {
        trackZoom = '16384';
        syncSegButtons('[data-zoom]', 'zoom', trackZoom);
      }
      syncSegButtons('[data-track-set]', 'trackSet', trackSet);
      renderFocusedEvidenceBar();
      updateSummaryFocusHighlight();
      drawTracksCanvas();
    });
  }
  for (const btn of document.querySelectorAll('[data-zoom]')) {
    btn.addEventListener('click', () => {
      trackZoom = btn.dataset.zoom;
      syncSegButtons('[data-zoom]', 'zoom', trackZoom);
      drawTracksCanvas();
    });
  }
  byId('track-filter').addEventListener('input', (e) => {
    spotlightTrackId = null;
    trackFilter = e.target.value;
    renderFocusedEvidenceBar();
    updateSummaryFocusHighlight();
    drawTracksCanvas();
  });

  // Track canvas pointer hover
  const DEFAULT_HOVER_READOUT = 'Hover tracks to inspect coordinates and values · Shaded 200 bp bin';
  const clearTrackHover = () => {
    if (hoverBinFrac !== null) {
      hoverBinFrac = null;
      hoveredTrackIdx = -1;
      const readout = byId('track-hover-readout');
      if (readout) readout.textContent = DEFAULT_HOVER_READOUT;
      drawTracksCanvas();
    }
  };
  const tCanvas = byId('tracks-canvas');
  tCanvas.addEventListener('mousemove', (e) => {
    if (!currentPayload) return;
    const tracks = visibleTracks();
    if (!tracks.length) return;
    const rect = tCanvas.getBoundingClientRect();
    const labelW = 132;
    const rightPad = 18;
    const plotW = rect.width - labelW - rightPad;
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    if (plotW > 0 && mx >= labelW && mx <= labelW + plotW && my >= 26) {
      hoverBinFrac = (mx - labelW) / plotW;
      const isFine = Boolean(trackZoom === 'fine' && currentPayload.ag2?.tracks_bundle?.fine_atac);
      const rowH = isFine ? 140 : (tracks.length === 1 ? 132 : 66);
      hoveredTrackIdx = Math.floor((my - 26) / rowH);
      drawTracksCanvas();
    } else {
      clearTrackHover();
    }
  });
  tCanvas.addEventListener('mouseleave', clearTrackHover);

  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(() => {
      drawTracksCanvas();
      drawAg1OverlayCanvas();
    });
    ro.observe(byId('tracks-canvas').parentElement);
    ro.observe(byId('ag1-overlay-canvas').parentElement);
  }

  document.addEventListener('keydown', (e) => {
    const tag = e.target && e.target.tagName;
    const typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
    if (e.key === '/' && !typing) {
      e.preventDefault();
      input.focus();
      input.select();
    } else if (e.key === 'Escape') {
      hideSuggest();
      byId('queue-drawer').hidden = true;
    }
  });

  window.addEventListener('popstate', () => loadFromUrl());
}

function loadFromUrl() {
  const p = new URLSearchParams(location.search);
  const chrom = p.get('chrom');
  const pos = Number(p.get('pos'));
  const ref = p.get('ref');
  const alt = p.get('alt');
  const q = p.get('q');
  const requestedTrackId = p.get('track');
  const rawPage = p.get('page');
  const requestedPage = parsePositivePage(rawPage);
  const urlCondition = p.get('condition') || DEFAULT_CONDITION;
  if (!Object.hasOwn(CONDITION_LABELS, urlCondition)) {
    beginNavigation();
    currentPayload = null;
    byId('workspace').hidden = true;
    byId('query-input').value = chrom && pos && ref && alt ? `${chrom}:${pos} ${ref}>${alt}` : q || '';
    byId('clear-input').hidden = !byId('query-input').value;
    showError('This link uses a condition that is no longer selectable. Choose a cell line and search again.');
    return;
  }
  syncConditionUi(urlCondition);

  // If URL matches the currently loaded variant + condition, apply/clear track state locally without refetching
  if (
    currentPayload && chrom && pos && ref && alt
    && currentPayload.variant.chrom === chrom
    && currentPayload.variant.pos === pos
    && currentPayload.variant.ref === ref.toUpperCase()
    && currentPayload.variant.alt === alt.toUpperCase()
    && (currentPayload.variant.condition || DEFAULT_CONDITION) === urlCondition
  ) {
    beginNavigation();
    byId('workspace').hidden = false;
    clearFeedback();
    if (requestedTrackId) {
      focusEvidenceTrack(requestedTrackId, { scroll: true, syncUrl: false });
    } else {
      spotlightTrackId = null;
      missingTrackNotice = null;
      trackFilter = '';
      byId('track-filter').value = '';
      trackZoom = '16384';
      syncSegButtons('[data-zoom]', 'zoom', '16384');
      renderFocusedEvidenceBar();
      updateSummaryFocusHighlight();
      drawTracksCanvas();
    }
    return;
  }

  // Strictly read-only on URL open, reload, and Back/Forward (ignores #auto-live!)
  if (chrom && pos && ref && alt) {
    runVariantQuery({ chrom, pos, ref, alt, condition: urlCondition, allowLive: false, requestedTrackId, fromHistory: true });
  } else if (q) {
    byId('query-input').value = q;
    byId('clear-input').hidden = false;
    // Fast 0-call restoration on Back/Forward when this gene's variant list is already in memory
    const cachedGene = geneMatchesCache.get(q.trim().toUpperCase());
    if (cachedGene) {
      beginNavigation();
      byId('workspace').hidden = true;
      showGeneMatches(cachedGene, { requestedPage, syncUrl: false });
      return;
    }
    runTextQuery(q, { condition: urlCondition, allowLive: false, requestedTrackId, requestedPage, fromHistory: true });
  } else {
    beginNavigation();
    currentPayload = null;
    spotlightTrackId = null;
    missingTrackNotice = null;
    byId('workspace').hidden = true;
    byId('studio-hero').classList.remove('compact');
    byId('query-studio').classList.remove('has-result');
    clearFeedback();
    document.title = 'Epigenome Lens · AlphaGenome Query & Perturbation Studio';
  }
}

async function boot() {
  initTheme();
  initByok();
  initHeaderPopovers();
  bindEvents();
  await refreshStatus();
  loadFromUrl();
}

boot();
