'use strict';
const ready = document.getElementById('ready');
const run = document.getElementById('run');
const codeInput = document.getElementById('code');
const keyInput = document.getElementById('key');
const output = document.getElementById('result');
const lifecycle = new AbortController();
let code = '';
let checking = false;
let attempted = false;

window.addEventListener('pagehide', () => {
  code = '';
  codeInput.value = '';
  keyInput.value = '';
  lifecycle.abort();
});

async function request(operation, access, key) {
  const headers = { 'X-Lens-Canary-Access': access };
  const payload = operation === 'ready' ? { method: 'GET' } : {
    method: 'POST', body: JSON.stringify({ chrom: 'chr7', pos: 117587806, ref: 'G', alt: 'C',
      condition: 'EFO:0002067', allow_live: true, async_mode: false }),
  };
  if (key) Object.assign(headers, { 'Content-Type': 'application/json', 'X-AlphaGenome-Key': key });
  const r = await fetch(operation === 'ready' ? '/api/byok/status?preflight=1' : '/api/byok/live', { ...payload, headers,
    redirect: 'error', cache: 'no-store', signal: AbortSignal.any([lifecycle.signal, AbortSignal.timeout(29000)]) });
  const data = await r.json().catch(() => null);
  if (!r.ok) {
    const diagnostics = new Set(['configuration','canary_access','service_auth','origin_signature',
      'cloudflare_challenge','origin_unavailable','cache_policy','deadline']);
    throw Error('HTTP ' + r.status + (diagnostics.has(data?.reason) ? ' — ' + data.reason : ''));
  }
  const hasNoStore = (r.headers.get('Cache-Control') || '').split(',').some(v => v.trim().toLowerCase() === 'no-store');
  if (!hasNoStore) throw Error('Response lacked no-store');
  return data;
}

ready.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (code || checking || attempted) return;
  const candidate = codeInput.value;
  codeInput.value = '';
  if (!/^[a-f0-9]{64}$/.test(candidate)) { output.textContent = 'Use the temporary canary access code, not an API key.'; return; }
  const button = ready.querySelector('button');
  checking = true;
  button.disabled = true;
  output.textContent = 'Checking readiness without sending an AlphaGenome key…';
  try {
    const status = await request('ready', candidate);
    if (status?.preflight_ok !== true || status.live_profile !== 'ag2_k562') throw Error('Protected origin was not verified');
    if (status.live_available !== true) {
      output.textContent = 'PASS — production Service Auth and signed origin verified; canary is closed. No AlphaGenome key sent.';
      return;
    }
    code = candidate;
    ready.hidden = true;
    run.hidden = false;
    output.textContent = 'Ready — one real AG2 attempt.';
  } catch (error) {
    output.textContent = 'NOT READY — ' + error.message;
  } finally {
    checking = false;
    button.disabled = false;
  }
});

run.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!code || attempted) return;
  const key = keyInput.value;
  keyInput.value = '';
  if (!/^[A-Za-z0-9_-]{16,512}$/.test(key) || key.startsWith('synthetic-byok-')) {
    output.textContent = 'Key format rejected locally; nothing was sent.';
    return;
  }
  attempted = true;
  run.hidden = true;
  const access = code;
  code = '';
  output.textContent = 'Running the only allowed attempt…';
  try {
    const result = await request('run', access, key);
    const tracks = result?.ag2?.tracks_bundle?.tracks;
    const cache = result?.cache;
    if (result?.status !== 'ok' || !Array.isArray(tracks) || !tracks.length || cache?.tier !== 'byok_live' || cache.api_calls !== 2 ||
        cache.rpc?.retries !== 0) throw Error('Unexpected result, or the example was already cached');
    output.textContent = 'PASS — real AG2 canary; ' + tracks.length + ' tracks, 2 RPCs, no retries or stored result.';
  } catch (error) {
    output.textContent = 'FAIL — ' + error.message + '. Do not retry.';
  }
});
