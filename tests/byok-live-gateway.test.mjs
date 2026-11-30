import assert from 'node:assert/strict';
import { createHash, createHmac } from 'node:crypto';
import test from 'node:test';
import { makeHandler, networkGroup } from '../lib/byok-live.mjs';

const PUBLIC = 'https://epigenome-lens.cc';
const KEY = 'placeholder-request-key-for-unit-test';
const CANARY_CODE = 'd0'.repeat(32);
const DATA = { chrom: 'chr7', pos: 117587806, ref: 'G', alt: 'C', condition: 'EFO:0002067', allow_live: true, async_mode: false };
const ENV = { VERCEL_ENV: 'production', VERCEL_GIT_COMMIT_REF: 'main', BYOK_LIVE_ENABLED: '1', BYOK_LIVE_CF_CLIENT_ID: 'test-id',
  BYOK_LIVE_CF_CLIENT_SECRET: 'test-only-access-token', BYOK_LIVE_SIGNING_KEY: 'a1'.repeat(32), BYOK_LIVE_NETWORK_KEY: 'b1'.repeat(32),
  BYOK_CANARY_CODE_SHA256: createHash('sha256').update(CANARY_CODE).digest('hex') };
const READY = { live_available: true, live_mode: 'byok', live_manual_only: true, live_profile: 'ag2_k562', live_scope: 'canary' };
const RESULT = { status: 'ok', variant: { condition: DATA.condition },
  ag2: { tracks_bundle: { tracks: [{}], provenance: { condition: DATA.condition } } }, ag1: null,
  condition: { curie: DATA.condition, mlp_applicable: false },
  cache: { tier: 'byok_live', cache_hit: false, api_calls: 2, rpc: { retries: 0 } } };
function outgoing({ key = KEY, origin = PUBLIC, url = PUBLIC + '/api/byok/live', body = DATA, extra } = {}) {
  return new Request(url, { method: 'POST', body: JSON.stringify(body), headers: { Origin: origin,
    'Content-Type': 'application/json', 'x-vercel-forwarded-for': '2001:db8::5', 'X-AlphaGenome-Key': key,
    'X-Lens-Canary-Access': CANARY_CODE, ...extra } });
}
const reply = (value, status = 200, extra = {}) => Response.json(value, { status, headers: { 'Cache-Control': 'private, no-store',
  'X-Lens-Byok-Origin': 'signed-live-v1', ...extra } });

test('fail closed unless active production and canonical host; wrong payload/keys never leave Vercel', async () => {
  const noFetch = () => assert.fail('must not forward');
  const disabled = makeHandler('status', {...ENV, BYOK_LIVE_ENABLED: ''}, noFetch);
  assert.deepEqual(await (await disabled(new Request(PUBLIC+'/api/byok/status'))).json(), { live_available: false });
  for (const env of [{...ENV, VERCEL_ENV: 'preview'}, {...ENV, BYOK_LIVE_ENABLED: ''}, {...ENV, BYOK_LIVE_NETWORK_KEY: ENV.BYOK_LIVE_SIGNING_KEY}]) {
    assert.equal((await makeHandler('live', env, noFetch)(outgoing())).status, 503);
  }
  const handler = makeHandler('live', ENV, noFetch);
  assert.equal((await handler(outgoing({extra: {'X-Lens-Canary-Access': '0'.repeat(64)}}))).status, 403);
  const hidden = makeHandler('status', ENV, noFetch);
  assert.deepEqual(await (await hidden(new Request(PUBLIC+'/api/byok/status'))).json(), { live_available: false });
  for (const [opts, status] of [[{url: 'https://epigenome-lens-web.vercel.app/api/byok/live'}, 503], [{origin: 'https://other.invalid'}, 400],
    [{key: 'synthetic-byok-preview-fixture'}, 401], [{body: {...DATA, api_key: KEY}}, 400], [{body: {...DATA, allow_live: false}}, 400],
    [{body: {...DATA, alt: 'T'}}, 400],
    [{extra: {'x-vercel-forwarded-for':'invalid', 'X-Forwarded-For':'192.0.2.1'}}, 503]]) {
    assert.equal((await handler(outgoing(opts))).status, status);
  }
});

test('status is keyless and cannot be enabled by the Mock or cached origin', async () => {
  for (const [extra, enabled] of [[{}, true], [{'CF-Cache-Status': 'HIT'}, false], [{'X-Lens-Byok-Origin': 'synthetic-v1'}, false]]) {
    const r = await makeHandler('status', ENV, async (url, o) => {
      assert.equal(url, 'https://api.epigenome-lens.cc/api/byok/status');
      assert.equal(o.method, 'GET');
      assert.equal(o.headers['X-AlphaGenome-Key'], undefined);
      assert.equal(o.headers['X-Lens-Live-Bucket'], '-');
      return reply(READY, 200, extra);
    })(new Request(PUBLIC+'/api/byok/status',{headers:{'X-Lens-Canary-Access':CANARY_CODE}}));
    assert.equal((await r.json()).live_available, enabled);
  }
});

test('authorized preflight is keyless and can confirm the disarmed origin without enabling live', async () => {
  const env = {...ENV, BYOK_LIVE_ENABLED: ''};
  let calls = 0;
  const handler = makeHandler('status', env, async (url, options) => {
    calls++;
    assert.equal(url, 'https://api.epigenome-lens.cc/api/byok/status');
    assert.equal(options.method, 'GET');
    assert.equal(options.body, undefined);
    assert.equal(options.headers['X-AlphaGenome-Key'], undefined);
    assert.equal(options.headers['X-Lens-Canary-Access'], undefined);
    return reply({...READY, live_available: false, live_mode: 'off'});
  });
  const url = PUBLIC+'/api/byok/status?preflight=1';
  assert.equal((await handler(new Request(url))).status, 403);
  assert.equal((await handler(new Request(url,{headers:{'X-Lens-Canary-Access':CANARY_CODE, 'X-AlphaGenome-Key':KEY}}))).status, 400);
  assert.equal(calls, 0);
  const r = await handler(new Request(url,{headers:{'X-Lens-Canary-Access':CANARY_CODE}}));
  assert.deepEqual(await r.json(), {preflight_ok:true, live_available:false, live_profile:'ag2_k562'});
  assert.equal(calls, 1);
  const hidden = await handler(new Request(PUBLIC+'/api/byok/status'));
  assert.deepEqual(await hidden.json(),{live_available:false});
  assert.equal(calls, 1);
});

test('public flag is independent; public scope is signed and permits a different validated SNV', async () => {
  const noFetch = () => assert.fail('must not forward');
  const statusRequest = new Request(PUBLIC+'/api/byok/status');
  assert.deepEqual(await (await makeHandler('status',ENV,noFetch)(statusRequest)).json(),{live_available:false});
  const env = {...ENV,BYOK_LIVE_ENABLED:'',BYOK_PUBLIC_ENABLED:'1'};
  const wrong = await makeHandler('status',env,async () => reply(READY))(statusRequest);
  assert.equal((await wrong.json()).live_available,false);
  const right = await makeHandler('status',env,async (_url,opts) => {
    assert.equal(opts.headers['X-Lens-Live-Scope'],'public');
    return reply({...READY,live_scope:'public'});
  })(statusRequest);
  assert.equal((await right.json()).live_available,true);
  const req = new Request(PUBLIC+'/api/byok/live',{method:'POST',body:JSON.stringify({...DATA,alt:'T'}),headers:{
    Origin:PUBLIC,'Content-Type':'application/json','X-AlphaGenome-Key':KEY,'x-vercel-forwarded-for':'192.0.2.1'}});
  const sha = v => createHash('sha256').update(v).digest('hex');
  const result = await makeHandler('live',env,async (_url,opts) => {
    const h=opts.headers;
    const expected=createHmac('sha256',env.BYOK_LIVE_SIGNING_KEY).update(['lens/byok/public/v1',h['X-Lens-Live-Time'],
      h['X-Lens-Live-Nonce'],'POST','/api/query',h['X-Lens-Live-Bucket'],sha(opts.body),sha(KEY)].join('\n')).digest('hex');
    assert.equal(h['X-Lens-Live-Signature'],expected);
    assert.equal(h['X-Lens-Live-Scope'],'public');
    assert.equal(JSON.parse(opts.body).alt,'T');
    return reply(RESULT);
  })(req);
  assert.equal(result.status,200);
});

test('an expanded worker advertises its presets and mismatched track provenance is refused', async () => {
  const selected = 'EFO:0001187';
  const env = {...ENV, BYOK_PUBLIC_ENABLED: '1'};
  const fields = {live_profile: 'ag2_reference', live_conditions: [DATA.condition, selected]};
  const readiness = await makeHandler('status', env, async () => reply({...READY, ...fields, live_scope: 'public'}))(
    new Request(PUBLIC+'/api/byok/status'));
  assert.deepEqual((await readiness.json()).live_conditions, fields.live_conditions);
  const request = () => new Request(PUBLIC+'/api/byok/live', {method: 'POST',
    headers: {Origin: PUBLIC, 'Content-Type': 'application/json', 'X-AlphaGenome-Key': KEY, 'x-vercel-forwarded-for': '192.0.2.1'},
    body: JSON.stringify({...DATA, condition: selected})});
  const correct = {...RESULT, variant: {condition: selected}, condition: {curie: selected, mlp_applicable: false},
    ag2: {tracks_bundle: {tracks: [{}], provenance: {condition: selected}}}};
  const pass = await makeHandler('live', env, async (_url, opts) => {
    assert.equal(JSON.parse(opts.body).condition, selected);
    return reply(correct);
  })(request());
  assert.equal(pass.status, 200);
  const wrong = await makeHandler('live', env, async () => reply({...correct, ag2: RESULT.ag2}))(request());
  assert.equal(wrong.status, 502);
  const unobserved = await makeHandler('live', env, async () => reply({detail: KEY}, 422))(request());
  assert.equal(unobserved.status, 422);
  assert.equal((await unobserved.text()).includes(KEY), false);
});

test('keyless public preflight needs the access code and does not enable the release', async () => {
  let reached = 0;
  const req = () => new Request(PUBLIC+'/api/byok/status?preflight=public', {headers:{'X-Lens-Canary-Access':CANARY_CODE}});
  const handler = makeHandler('status',ENV,async (_url,o) => {
    reached++; assert.equal(o.headers['X-Lens-Live-Scope'],'public');
    assert.equal(o.headers['X-AlphaGenome-Key'],undefined);
    return reply({...READY,live_scope:'public',live_available:false,live_mode:'off'});
  });
  assert.equal((await handler(new Request(req().url))).status,403);
  assert.equal(reached,0);
  assert.deepEqual(await (await handler(req())).json(),{preflight_ok:true,live_available:false,live_profile:'ag2_k562',public_flag:false});
});

test('live request signs a nonce, body, network group and key; no user headers or retries', async () => {
  const sha = value => createHash('sha256').update(value).digest('hex');
  let requests = 0;
  const handler = makeHandler('live', ENV, async (url, o) => {
    requests++;
    assert.equal(url, 'https://api.epigenome-lens.cc/api/byok/query');
    const h = new Headers(o.headers);
    const nonce = h.get('X-Lens-Live-Nonce');
    assert.match(nonce, /^[a-f0-9]{32}$/);
    assert.equal(networkGroup('::ffff:192.0.2.1'), '192.0.2.1');
    const bucket = createHmac('sha256', ENV.BYOK_LIVE_NETWORK_KEY).update('lens/byok/network/v1\n2001:db8:0:0::/64').digest('hex');
    assert.equal(h.get('X-Lens-Live-Bucket'), bucket);
    const expected = createHmac('sha256', ENV.BYOK_LIVE_SIGNING_KEY)
      .update(['lens/byok/live/v1','1700000000',nonce,'POST','/api/query',bucket,sha(o.body),sha(KEY)].join('\n')).digest('hex');
    assert.equal(h.get('X-Lens-Live-Signature'), expected);
    assert.equal(h.get('X-AlphaGenome-Key'), KEY);
    for (const name of ['Cookie','Authorization','X-Client-Session','X-Vercel-Forwarded-For','X-Lens-Canary-Access']) assert.equal(h.has(name), false);
    assert.equal(o.redirect, 'manual'); assert.equal(o.cache, 'no-store');
    return reply(RESULT, 200, {'Set-Cookie':'do-not-forward=x'});
  }, () => 1700000000000);
  const result = await handler(outgoing({extra:{ Cookie:'do-not-send', Authorization:'do-not-send', 'X-Client-Session':'do-not-send'}}));
  assert.equal(requests, 1);
  assert.equal(result.status, 200);
  assert.equal(result.headers.has('Set-Cookie'), false);
  assert.deepEqual(await result.json(), RESULT);
});

test('key echo, redirects and unexpected results fail closed; rate-limit does not relay raw bodies', async () => {
  for (const response of [reply({...RESULT, accidental: KEY}), reply({...RESULT, byok_mock:true}), new Response(null, { status:302, headers:{Location:'https://other.invalid'} })]) {
    const r = await makeHandler('live', ENV, async () => response)(outgoing());
    assert.equal(r.status, 502);
    assert.equal((await r.text()).includes(KEY), false);
  }
  const r = await makeHandler('live', ENV, async () => reply({ accidental: KEY },429,{'Retry-After':'44'}))(outgoing());
  assert.equal(r.status, 429); assert.equal(r.headers.get('Retry-After'), '44');
  assert.equal((await r.text()).includes(KEY), false);
});

test('canary scope refuses non-K562 condition at Vercel without forwarding', async () => {
  const noFetch = () => assert.fail('must not forward');
  const handler = makeHandler('live', ENV, noFetch);
  const res = await handler(outgoing({ body: { ...DATA, condition: 'EFO:0001187' } }));
  assert.equal(res.status, 400);
});

test('networkGroup normalizes IPv4, compressed/full/uppercase IPv6, IPv4-mapped IPv6, and rejects invalid inputs', () => {
  assert.equal(networkGroup('192.0.2.42'), '192.0.2.42');
  assert.equal(networkGroup('::1'), '0:0:0:0::/64');
  assert.equal(networkGroup('::'), '0:0:0:0::/64');
  assert.equal(networkGroup('2001:DB8::5'), '2001:db8:0:0::/64');
  assert.equal(networkGroup('2001:db8:0:1:2:3:4:5'), '2001:db8:0:1::/64');
  assert.equal(networkGroup('::FFFF:192.0.2.1'), '192.0.2.1');
  assert.equal(networkGroup('fe80::1%eth0'), '');
  assert.equal(networkGroup('not-an-ip'), '');
  assert.equal(networkGroup(''), '');
  assert.equal(networkGroup(null), '');
  assert.equal(networkGroup(undefined), '');
});

test('method, query string, oversized body, and unknown handler validation fail closed before forwarding', async () => {
  assert.throws(() => makeHandler('unknown', ENV), /Unknown BYOK handler/);
  const noFetch = () => assert.fail('must not forward');
  const statusHandler = makeHandler('status', ENV, noFetch);
  const liveHandler = makeHandler('live', ENV, noFetch);

  assert.equal((await statusHandler(new Request(PUBLIC + '/api/byok/status', { method: 'POST' }))).status, 405);
  assert.equal((await liveHandler(new Request(PUBLIC + '/api/byok/live', { method: 'GET' }))).status, 405);
  assert.equal((await statusHandler(new Request(PUBLIC + '/api/byok/status?foo=1'))).status, 400);
  assert.equal((await liveHandler(outgoing({ url: PUBLIC + '/api/byok/live?foo=1' }))).status, 400);
  assert.equal((await statusHandler(new Request(PUBLIC + '/api/byok/status', { headers: { 'X-AlphaGenome-Key': KEY } }))).status, 400);

  // Oversized POST body (> 1024 bytes) rejected before reaching origin
  const hugeBody = JSON.stringify({ ...DATA, chrom: 'chr7' }) + ' '.repeat(1100);
  const hugeReq = new Request(PUBLIC + '/api/byok/live', {
    method: 'POST',
    body: hugeBody,
    headers: {
      Origin: PUBLIC, 'Content-Type': 'application/json',
      'x-vercel-forwarded-for': '192.0.2.1', 'X-AlphaGenome-Key': KEY, 'X-Lens-Canary-Access': CANARY_CODE,
    },
  });
  assert.equal((await liveHandler(hugeReq)).status, 400);

  // Invalid content-type and invalid variant coordinates
  const badCt = new Request(PUBLIC + '/api/byok/live', {
    method: 'POST',
    body: JSON.stringify(DATA),
    headers: {
      Origin: PUBLIC, 'Content-Type': 'text/plain',
      'x-vercel-forwarded-for': '192.0.2.1', 'X-AlphaGenome-Key': KEY, 'X-Lens-Canary-Access': CANARY_CODE,
    },
  });
  assert.equal((await liveHandler(badCt)).status, 400);
  for (const badVariant of [
    { ...DATA, chrom: 'chrM' },
    { ...DATA, pos: 0 },
    { ...DATA, pos: 250000001 },
    { ...DATA, ref: 'G', alt: 'G' },
    { ...DATA, condition: 'UBERON:0002107' },
  ]) {
    const pubEnv = { ...ENV, BYOK_PUBLIC_ENABLED: '1' };
    const pubHandler = makeHandler('live', pubEnv, noFetch);
    const req = new Request(PUBLIC + '/api/byok/live', {
      method: 'POST',
      body: JSON.stringify(badVariant),
      headers: { Origin: PUBLIC, 'Content-Type': 'application/json', 'x-vercel-forwarded-for': '192.0.2.1', 'X-AlphaGenome-Key': KEY },
    });
    assert.equal((await pubHandler(req)).status, 400);
  }
});

test('preflight reports specific diagnostic reasons for challenge, signature, auth, cache policy, config, and deadline', async () => {
  const preflightReq = () => new Request(PUBLIC + '/api/byok/status?preflight=1', {
    headers: { 'X-Lens-Canary-Access': CANARY_CODE },
  });

  const badCfg = await makeHandler('status', { ...ENV, BYOK_CANARY_CODE_SHA256: 'short' }, () => assert.fail())(preflightReq());
  assert.equal(badCfg.status, 503);
  assert.equal((await badCfg.json()).reason, 'configuration');

  const cases = [
    [new Response('', { status: 403, headers: { 'cf-mitigated': 'challenge' } }), 502, 'cloudflare_challenge'],
    [reply({}, 403), 502, 'origin_signature'],
    [new Response('', { status: 302, headers: { Location: 'https://login.cloudflareaccess.com' } }), 502, 'service_auth'],
    [new Response('', { status: 401 }), 502, 'service_auth'],
    [Response.json(READY, { status: 200, headers: { 'X-Lens-Byok-Origin': 'signed-live-v1' } }), 502, 'cache_policy'],
    [reply(READY, 200, { 'CF-Cache-Status': 'HIT' }), 502, 'cache_policy'],
    [reply({ ...READY, live_mode: 'invalid' }, 200), 502, 'origin_unavailable'],
  ];
  for (const [response, expectedStatus, expectedReason] of cases) {
    const res = await makeHandler('status', ENV, async () => response)(preflightReq());
    assert.equal(res.status, expectedStatus, expectedReason);
    assert.equal((await res.json()).reason, expectedReason);
  }

  // Abort/timeout yields 504 deadline
  const abortController = new AbortController();
  abortController.abort();
  const abortedReq = new Request(PUBLIC + '/api/byok/status?preflight=1', {
    headers: { 'X-Lens-Canary-Access': CANARY_CODE },
    signal: abortController.signal,
  });
  const timedOut = await makeHandler('status', ENV, async (_u, opts) => {
    assert.equal(opts.signal.aborted, true);
    throw new DOMException('aborted', 'AbortError');
  })(abortedReq);
  assert.equal(timedOut.status, 504);
  assert.equal((await timedOut.json()).reason, 'deadline');
});

test('live upstream status codes, Retry-After clamping, legacy cache hits, and secret echo protection', async () => {
  // Passthrough error statuses sanitize body
  for (const code of [400, 401, 503, 504]) {
    const res = await makeHandler('live', ENV, async () => reply({ leak: KEY }, code))(outgoing());
    assert.equal(res.status, code);
    assert.equal((await res.text()).includes(KEY), false);
  }
  // Unknown 5xx maps to 502
  const res500 = await makeHandler('live', ENV, async () => reply({ leak: KEY }, 500))(outgoing());
  assert.equal(res500.status, 502);

  // Out-of-range or non-integer Retry-After clamped to 1
  for (const rawRetry of ['0', '61', '999', 'abc', '-5']) {
    const res = await makeHandler('live', ENV, async () => reply({}, 429, { 'Retry-After': rawRetry }))(outgoing());
    assert.equal(res.status, 429);
    assert.equal(res.headers.get('Retry-After'), '1');
  }

  // Legacy K562 cache hit omitting variant.condition is accepted
  const legacyHit = {
    status: 'ok',
    variant: { chrom: 'chr7', pos: 117587806, ref: 'G', alt: 'C' },
    ag2: { tracks_bundle: { tracks: [{ id: 't1' }] } },
    cache: { cache_hit: true, tier: 'server_cache', api_calls: 0 },
  };
  const okHit = await makeHandler('live', ENV, async () => reply(legacyHit))(outgoing());
  assert.equal(okHit.status, 200);
  assert.deepEqual(await okHit.json(), legacyHit);

  // Echoing internal gateway secrets (signing key, CF client secret, network key) fails closed
  for (const leaked of [ENV.BYOK_LIVE_CF_CLIENT_SECRET, ENV.BYOK_LIVE_SIGNING_KEY, ENV.BYOK_LIVE_NETWORK_KEY, CANARY_CODE]) {
    const res = await makeHandler('live', ENV, async () => reply({ ...RESULT, leaked }))(outgoing());
    assert.equal(res.status, 502);
    assert.equal((await res.text()).includes(leaked), false);
  }
});