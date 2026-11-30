import { createHash, createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { isIP } from 'node:net';

const PUBLIC = 'https://epigenome-lens.cc';
const ORIGIN = 'https://api.epigenome-lens.cc';
const LIVE_KEY = /^[A-Za-z0-9_-]{16,512}$/;
const HEX = /^[a-f0-9]{64}$/;
const CANARY = { chrom: 'chr7', pos: 117587806, ref: 'G', alt: 'C', condition: 'EFO:0002067' };
const headers = { 'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff' };
const json = (code, data, extras = {}) => Response.json(data, { status: code, headers: { ...headers, ...extras } });
const fail = (code, message) => json(code, { status: 'error', message });
const unavailable = () => json(200, { live_available: false });
const sha = text => createHash('sha256').update(text).digest('hex');
const mac = (key, text) => createHmac('sha256', key).update(text).digest('hex');

export function networkGroup(ip) {
  if (typeof ip !== 'string') return '';
  if (isIP(ip) === 4) return ip;
  if (isIP(ip) !== 6 || ip.includes('%')) return '';
  const [left, right] = new URL(`http://[${ip}]/`).hostname.slice(1, -1).split('::');
  const head = left ? left.split(':') : [], tail = right ? right.split(':') : [];
  const parts = right === undefined ? head : [...head, ...Array(8 - head.length - tail.length).fill('0'), ...tail];
  if (parts.slice(0, 5).every(part => part === '0') && parts[5] === 'ffff') {
    const high = parseInt(parts[6], 16), low = parseInt(parts[7], 16);
    return [high >> 8, high & 255, low >> 8, low & 255].join('.');
  }
  return parts.slice(0, 4).join(':') + '::/64';
}

async function read(message, cap) {
  if (!message.body || Number(message.headers.get('content-length')) > cap) throw Error();
  let size = 0, text = '';
  const decoder = new TextDecoder('utf-8', { fatal: true });
  const reader = message.body.getReader();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return text + decoder.decode();
      size += value.byteLength;
      if (size > cap) { await reader.cancel(); throw Error(); }
      text += decoder.decode(value, { stream: true });
    }
  } finally { reader.releaseLock(); }
}

function normalizeVariant(x) {
  const names = ['chrom', 'pos', 'ref', 'alt', 'condition', 'allow_live', 'async_mode'];
  if (!x || typeof x !== 'object' || Array.isArray(x) || Object.keys(x).length !== names.length || names.some(k => !Object.hasOwn(x, k))) return null;
  if (x.allow_live !== true || x.async_mode !== false || typeof x.condition !== 'string' || !/^EFO:[0-9]{7}$/.test(x.condition)) return null;
  if (typeof x.chrom !== 'string' || !/^chr(?:[1-9]|1[0-9]|2[0-2]|X|Y)$/.test(x.chrom) || !Number.isSafeInteger(x.pos) || x.pos <= 0 || x.pos > 250000000 ||
    typeof x.ref !== 'string' || !/^[ACGT]$/.test(x.ref) || typeof x.alt !== 'string' || !/^[ACGT]$/.test(x.alt) || x.ref === x.alt) return null;
  return Object.fromEntries(names.map(k => [k, x[k]]));
}

function liveProfile(result) {
  if (result.live_profile === 'ag2_k562') return { live_profile: 'ag2_k562' };
  const list = result.live_conditions;
  if (result.live_profile !== 'ag2_reference' || !Array.isArray(list) || !list.includes('EFO:0002067') ||
      new Set(list).size !== list.length || list.some(c => typeof c !== 'string' || !/^EFO:[0-9]{7}$/.test(c))) return null;
  return { live_profile: 'ag2_reference', live_conditions: list };
}

export function makeHandler(endpoint, env = process.env, send = globalThis.fetch, clock = Date.now) {
  if (!['status', 'live'].includes(endpoint)) throw Error('Unknown BYOK handler');
  return async function handle(request) {
    const isStatus = endpoint === 'status';
    const url = new URL(request.url);
    const key = request.headers.get('X-AlphaGenome-Key');
    const preflight = isStatus && ['?preflight=1', '?preflight=public'].includes(url.search);
    const canaryHeader = request.headers.get('X-Lens-Canary-Access');
    const scope = url.search === '?preflight=public' || (url.search !== '?preflight=1' && canaryHeader === null) ? 'public' : 'canary';
    const enabled = env[scope === 'public' ? 'BYOK_PUBLIC_ENABLED' : 'BYOK_LIVE_ENABLED'] === '1';
    const auditError = (code, reason) => json(code, { status: 'error', reason });
    if (request.method !== (isStatus ? 'GET' : 'POST')) return fail(405, 'Method not allowed.');
    if ((url.search && !preflight) || (isStatus && key !== null)) return fail(400, 'Invalid BYOK request.');
    if (url.origin !== PUBLIC || env.VERCEL_ENV !== 'production' || env.VERCEL_GIT_COMMIT_REF !== 'main') {
      return isStatus ? unavailable() : fail(503, 'Live BYOK is unavailable.');
    }
    if (!preflight && !enabled) return isStatus ? unavailable() : fail(503, 'Live BYOK is unavailable.');
    // Diagnostics remain code-protected even for the public lane, and never carry a provider key.
    const canary = canaryHeader || '';
    if (preflight || scope === 'canary') {
      const canaryDigest = env.BYOK_CANARY_CODE_SHA256 || '';
      if (preflight && (canaryDigest.length !== 64 || !HEX.test(canaryDigest))) return auditError(503, 'configuration');
      if (canary.length !== 64 || canaryDigest.length !== 64 || !HEX.test(canary) || !HEX.test(canaryDigest) ||
          !timingSafeEqual(Buffer.from(sha(canary), 'hex'), Buffer.from(canaryDigest, 'hex'))) {
        return preflight ? auditError(403, 'canary_access') : isStatus ? unavailable() : fail(403, 'Canary access required.');
      }
    }
    const id = env.BYOK_LIVE_CF_CLIENT_ID || '', secret = env.BYOK_LIVE_CF_CLIENT_SECRET || '';
    const signing = env.BYOK_LIVE_SIGNING_KEY || '', networkSecret = env.BYOK_LIVE_NETWORK_KEY || '';
    if (![id, secret].every(s => /^[!-~]{1,512}$/.test(s) && s === s.trim()) ||
        ![signing, networkSecret].every(s => s.length === 64 && HEX.test(s)) || signing === networkSecret) {
      return preflight ? auditError(503, 'configuration') : isStatus ? unavailable() : fail(503, 'Live BYOK is unavailable.');
    }
    let body = '', bucket = '-', requestedCondition;
    if (!isStatus) {
      if (request.headers.get('Origin') !== PUBLIC ||
          (request.headers.get('Content-Type') || '').split(';', 1)[0].trim().toLowerCase() !== 'application/json') return fail(400, 'Invalid BYOK request.');
      if (!key || key !== key.trim() || !LIVE_KEY.test(key) || key.startsWith('synthetic-byok-')) return fail(401, 'An AlphaGenome key is required.');
      // This Vercel edge header is overwritten by the platform. No caller-supplied fallback.
      const network = networkGroup(request.headers.get('x-vercel-forwarded-for') || '');
      if (!network) return fail(503, 'Live BYOK is temporarily unavailable.');
      try {
        const variant = normalizeVariant(JSON.parse(await read(request, 1024)));
        if (!variant || (scope === 'canary' && Object.entries(CANARY).some(([name, value]) => variant[name] !== value))) throw Error();
        body = JSON.stringify(variant);
        requestedCondition = variant.condition;
      } catch { return fail(400, scope === 'canary' ? 'Only the fixed canary example is available.' : 'Live BYOK requires a human SNV and a supported preset condition.'); }
      bucket = mac(networkSecret, 'lens/byok/network/v1\n' + network);
    }
    const method = isStatus ? 'GET' : 'POST', target = isStatus ? '/api/status' : '/api/query';
    const stamp = String(Math.floor(clock() / 1000)), nonce = randomBytes(16).toString('hex');
    const protocol = scope === 'public' ? 'lens/byok/public/v1' : 'lens/byok/live/v1';
    const signature = mac(signing, [protocol, stamp, nonce, method, target, bucket, sha(body), sha(key || '')].join('\n'));
    const outgoing = { Accept: 'application/json', 'CF-Access-Client-Id': id, 'CF-Access-Client-Secret': secret,
      'X-Lens-Live-Time': stamp, 'X-Lens-Live-Nonce': nonce, 'X-Lens-Live-Bucket': bucket, 'X-Lens-Live-Signature': signature };
    if (scope === 'public') outgoing['X-Lens-Live-Scope'] = 'public';
    if (!isStatus) Object.assign(outgoing, { 'Content-Type': 'application/json', 'X-AlphaGenome-Key': key });
    const signal = AbortSignal.any([request.signal, AbortSignal.timeout(isStatus ? 3500 : 26000)]);
    try {
      const res = await send(`${ORIGIN}/api/byok/${isStatus ? 'status' : 'query'}`, {
        method, headers: outgoing, body: body || undefined, signal, cache: 'no-store', redirect: 'manual',
      });
      const noStore = (res.headers.get('Cache-Control') || '').split(',').some(v => v.trim().toLowerCase() === 'no-store');
      const signedOrigin = res.headers.get('X-Lens-Byok-Origin') === 'signed-live-v1';
      const cached = /\b(?:HIT|STALE|UPDATING|REVALIDATED)\b/i.test(res.headers.get('CF-Cache-Status') || '');
      if (preflight) {
        const reason = res.headers.get('cf-mitigated') === 'challenge' ? 'cloudflare_challenge'
          : signedOrigin && res.status === 403 ? 'origin_signature'
          : [301, 302, 303, 307, 308, 401, 403].includes(res.status) ? 'service_auth'
          : res.status !== 200 || !signedOrigin ? 'origin_unavailable'
          : !noStore || cached ? 'cache_policy' : null;
        if (reason) { await res.body?.cancel(); return auditError(502, reason); }
      }
      if (!noStore || !signedOrigin || cached) {
        await res.body?.cancel();
        return isStatus ? unavailable() : fail(502, 'Live BYOK origin unavailable.');
      }
      if (res.status !== 200) {
        await res.body?.cancel();
        if (isStatus) return unavailable();
        if (res.status === 429) {
          const retry = Number(res.headers.get('Retry-After'));
          return json(429, { status: 'error', message: 'Live query rate limit reached. Try again later.' },
            { 'Retry-After': String(Number.isInteger(retry) && retry >= 1 && retry <= 60 ? retry : 1) });
        }
        if (res.status === 422) return fail(422, 'No observed histone or ATAC tracks for this condition.');
        if ([400, 401, 503, 504].includes(res.status)) return fail(res.status, 'Live BYOK could not complete this request.');
        return fail(502, 'Live BYOK origin unavailable.');
      }
      const result = JSON.parse(await read(res, isStatus ? 4096 : 3 * 1024 * 1024));
      const rendered = JSON.stringify(result);
      if ([secret, signing, networkSecret, signature, key, canary].filter(Boolean).some(value => rendered.includes(value))) throw Error();
      if (isStatus) {
        const profile = liveProfile(result);
        const correctProfile = result.live_scope === scope && profile !== null && result.live_manual_only === true;
        const armed = correctProfile && result.live_available === true && result.live_mode === 'byok';
        if (preflight) {
          if (!armed && !(correctProfile && result.live_available === false && result.live_mode === 'off')) return auditError(502, 'origin_unavailable');
          const info = { preflight_ok: true, live_available: enabled && armed, ...profile };
          if (scope === 'public') info.public_flag = enabled;
          return json(200, info);
        }
        if (!armed) return unavailable();
        return json(200, { live_available: true, live_mode: 'byok', live_manual_only: true, live_via_gateway: true, ...profile });
      }
      const tracks = result.ag2?.tracks_bundle?.tracks;
      // Older K562-only cache artifacts may omit the condition field.
      const actualCondition = result.variant?.condition ?? (result.cache?.cache_hit === true ? 'EFO:0002067' : null);
      if (result.status !== 'ok' || !Array.isArray(tracks) || !tracks.length || result.byok_mock ||
          actualCondition !== requestedCondition ||
          (result.cache?.cache_hit !== true && !(result.cache?.tier === 'byok_live' && result.cache.api_calls === 2 &&
            result.cache.rpc?.retries === 0 && result.ag1 === null && result.condition?.mlp_applicable === false &&
            result.condition?.curie === requestedCondition && result.ag2?.tracks_bundle?.provenance?.condition === requestedCondition))) throw Error();
      return new Response(rendered, { status: 200, headers: { 'Content-Type': 'application/json', ...headers } });
    } catch {
      if (preflight) return auditError(signal.aborted ? 504 : 502, signal.aborted ? 'deadline' : 'origin_unavailable');
      return isStatus ? unavailable() : fail(signal.aborted ? 504 : 502, 'Live BYOK could not complete this request.');
    }
  };
}
