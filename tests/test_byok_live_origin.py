"""Signed release boundary; provider is a function stub, never Google's API."""
from contextlib import contextmanager
from http.client import HTTPConnection, RemoteDisconnected
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy'))
_HAS_DEPS = importlib.util.find_spec('epigenome_lens') is not None and importlib.util.find_spec('numpy') is not None
if _HAS_DEPS:
    from byok_live_origin import CanaryReceipt, Replay, lease_armed, make_release, public_gate_armed, read_live_conditions, sign
    from epigenome_lens.query_server import make_http_server

SECRET = b'de' * 32
KEY = 'placeholder-request-key-unit-test'
VARIANT = {'chrom': 'chr7', 'pos': 117587806, 'ref': 'G', 'alt': 'C', 'condition': 'EFO:0002067'}
BODY = json.dumps({**VARIANT, 'allow_live': True, 'async_mode': False}, separators=(',', ':')).encode()
TIME = '1700000000'


class Engine:
    result = {'status': 'cache_miss', 'variant': VARIANT}
    lookups = 0

    def query_variant(self, **fields):
        assert fields == VARIANT
        self.lookups += 1
        return self.result


def signed(method='GET', path='/api/status', *, stamp=TIME, nonce=None, body=b'', key='', scope='canary'):
    nonce = nonce or uuid4().hex
    bucket = 'f0' * 32 if key else '-'
    h = {'X-Lens-Live-Time': stamp, 'X-Lens-Live-Nonce': nonce, 'X-Lens-Live-Bucket': bucket,
         'X-Lens-Live-Signature': sign(SECRET, stamp, nonce, method, path, bucket, body, key, scope=scope)}
    if scope == 'public':
        h['X-Lens-Live-Scope'] = scope
    if key:
        h.update({'X-AlphaGenome-Key': key, 'Content-Type': 'application/json'})
    return h


@contextmanager
def worker(handler):
    with make_http_server('127.0.0.1', 0, handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        try:
            def req(method='GET', path='/api/status', headers=None, body=None):
                conn = HTTPConnection(*server.server_address, timeout=3)
                try:
                    conn.request(method, path, body=body, headers=headers or {})
                    with conn.getresponse() as res:
                        assert res.getheader('X-Lens-Byok-Origin') == 'signed-live-v1'
                        assert res.getheader('Cache-Control') == 'no-store'
                        return res.status, json.loads(res.read())
                finally:
                    conn.close()
            yield req
        finally:
            server.shutdown()
            thread.join(timeout=3)


@unittest.skipUnless(_HAS_DEPS, 'local backend and NumPy are required; see tests/README.md')
class OriginTest(unittest.TestCase):
    def test_lease_is_bounded_disarmed_by_default_and_reuses_global_stop(self):
        with TemporaryDirectory() as root:
            arm, stop = Path(root) / 'ARMED', Path(root) / 'alphagenome-v2.STOP'
            self.assertFalse(lease_armed(arm, stop=stop, clock=lambda: 1000))
            for value in ('invalid', '999', '2801'):
                arm.write_text(value)
                self.assertFalse(lease_armed(arm, stop=stop, clock=lambda: 1000))
            arm.write_text('2800')
            self.assertTrue(lease_armed(arm, stop=stop, clock=lambda: 1000))
            self.assertFalse(lease_armed(arm, stop=stop, clock=lambda: 2800))
            stop.touch()
            self.assertFalse(lease_armed(arm, stop=stop, clock=lambda: 1000))

    def test_default_is_k562_and_only_explicit_presets_are_admitted(self):
        with TemporaryDirectory() as root:
            path = Path(root) / 'LIVE_CONDITIONS'
            k562, hepg2 = 'EFO:0002067', 'EFO:0001187'
            self.assertEqual(read_live_conditions(path), (k562,))
            path.write_text(k562+'\n'+hepg2+'\n')
            self.assertEqual(read_live_conditions(path), (k562, hepg2))
            for entry in (hepg2, k562+'\nEFO:0000000', k562+'\n'+k562):
                path.write_text(entry+'\n')
                with self.assertRaises(ValueError):
                    read_live_conditions(path)
        engine = Engine()
        with worker(make_release(engine, lambda *a, **k: self.fail('no RPC'), SECRET, lambda: False,
                                 public_armed=lambda: True, live_conditions=(k562, hepg2), wall=lambda: int(TIME))) as req:
            st = req(headers=signed(scope='public'))[1]
            self.assertEqual((st['live_profile'], st['live_conditions']), ('ag2_reference', [k562,hepg2]))
            self.assertEqual(req(headers=signed())[1]['live_profile'],'ag2_k562')
            body = BODY.replace(k562.encode(), b'EFO:0000000')
            h=signed('POST','/api/query',body=body,key=KEY,scope='public')
            self.assertEqual(req('POST','/api/query',h,body)[0],400)
            self.assertEqual(engine.lookups,0)

    def test_standing_gate_is_opt_in_excludes_leases_and_honors_stop(self):
        with TemporaryDirectory() as root:
            state = Path(root)
            service, beta, canary, stop = (state / name for name in ('PUBLIC_ENABLED','PUBLIC_ARMED','ARMED','STOP'))
            active = lambda: public_gate_armed(state, stop=stop, clock=lambda: 1000)
            self.assertFalse(active())
            service.write_text('bad value\n')
            self.assertFalse(active())
            service.write_text('enabled-v1\n')
            self.assertTrue(active())
            for guard in (canary, stop, beta):
                guard.write_text('1600')
                self.assertFalse(active())
                guard.unlink()
                self.assertTrue(active())
            service.unlink()
            self.assertFalse(active())
            beta.write_text('1600')
            self.assertTrue(active())
            service.symlink_to(beta)
            self.assertFalse(active())

    def test_closed_gate_unsigned_expired_tampered_and_replayed(self):
        def no_provider(*args, **kwargs): self.fail('provider must not run')
        engine = Engine()
        with worker(make_release(engine, no_provider, SECRET, lambda: False, wall=lambda: int(TIME))) as req:
            self.assertEqual(req()[0], 403)
            self.assertEqual(req(headers=signed(stamp='1699999900'))[0], 403)
            creds = signed()
            status, data = req(headers=creds)
            self.assertEqual(status, 200)
            self.assertIs(data['live_available'], False)
            self.assertEqual(req(headers=creds)[0], 403)
            out = signed('POST','/api/query',body=BODY,key=KEY)
            self.assertEqual(req('POST','/api/query',out,BODY.replace(b'117587806',b'117587807'))[0], 403)
            self.assertEqual(req('POST','/api/query',{**out,'X-AlphaGenome-Key': KEY+'-different'},BODY)[0], 403)
            self.assertEqual(req('POST','/api/query',out,BODY)[0], 503)
        self.assertEqual(engine.lookups, 0)

    def test_cache_first_and_per_network_limit(self):
        fired = []
        def stub(result, key, *, disconnected):
            fired.append(result['variant'])
            self.assertFalse(disconnected())
            return {'status': 'ok', 'cache': {'tier': 'byok_live'}}
        engine = Engine()
        with worker(make_release(engine, stub, SECRET, lambda: True, wall=lambda: int(TIME))) as req:
            self.assertIs(req(headers=signed())[1]['live_available'], True)
            for i in range(4):
                out = signed('POST','/api/query',body=BODY,key=KEY)
                self.assertEqual(req('POST','/api/query',out,BODY)[0], 200 if i < 3 else 429)
            engine.result = {'status': 'ok', 'cache': {'cache_hit': True}}
            status, data = req('POST','/api/query',signed('POST','/api/query',body=BODY,key=KEY),BODY)
            self.assertEqual(status, 200)
            self.assertTrue(data['cache']['cache_hit'])
        self.assertEqual(fired, [VARIANT] * 3)

    def test_real_worker_mode_restricts_variant_and_persists_one_use_across_restarts(self):
        calls = []
        def stub(*args, **kwargs):
            calls.append('called')
            return {'status': 'ok'}
        with TemporaryDirectory() as root:
            marker = Path(root) / 'spent'
            for restart in (False, True):
                handler = make_release(Engine(), stub, SECRET, lambda: True, receipt=CanaryReceipt(marker), wall=lambda: int(TIME))
                with worker(handler) as req:
                    self.assertEqual(req(headers=signed())[1]['live_available'], not restart)
                    wrong = BODY.replace(b'"alt":"C"', b'"alt":"T"')
                    self.assertEqual(req('POST','/api/query',signed('POST','/api/query',body=wrong,key=KEY),wrong)[0], 400)
                    self.assertEqual(req('POST','/api/query',signed('POST','/api/query',body=BODY,key=KEY),BODY)[0], 429 if restart else 200)
                    self.assertFalse(req(headers=signed())[1]['live_available'])
                self.assertEqual(marker.read_bytes(), b'')
            self.assertEqual(calls, ['called'])

    def test_public_scope_is_separate_from_canary_and_can_be_closed_during_a_call(self):
        armed = [False]
        fired = []
        def stub(result, key, *, disconnected):
            fired.append(1)
            self.assertFalse(disconnected())
            armed[0] = False
            self.assertTrue(disconnected())
            return {'status': 'ok'}
        with TemporaryDirectory() as root:
            marker = Path(root) / 'spent'
            marker.touch()
            callback = make_release(Engine(), stub, SECRET, lambda: False, public_armed=lambda: armed[0],
                                    receipt=CanaryReceipt(marker), wall=lambda: int(TIME))
            with worker(callback) as req:
                self.assertFalse(req(headers=signed(scope='public'))[1]['live_available'])
                self.assertEqual(req(headers={**signed(), 'X-Lens-Live-Scope':'public'})[0],403)
                self.assertEqual(req(headers={k:v for k,v in signed(scope='public').items() if k!='X-Lens-Live-Scope'})[0],403)
                signed_post = lambda: signed('POST','/api/query',body=BODY,key=KEY,scope='public')
                self.assertEqual(req('POST','/api/query',signed_post(),BODY)[0],503)
                armed[0] = True
                self.assertFalse(req(headers=signed())[1]['live_available'])
                state = req(headers=signed(scope='public'))[1]
                self.assertEqual(state['live_scope'],'public')
                self.assertTrue(state['live_available'])
                with self.assertRaises(RemoteDisconnected):
                    req('POST','/api/query',signed_post(),BODY)
                self.assertFalse(req(headers=signed(scope='public'))[1]['live_available'])
            self.assertEqual(marker.read_bytes(),b'')
        self.assertEqual(fired,[1])

    def test_switch_off_is_seen_by_in_flight_provider(self):
        active = [True]
        def stub(result, key, *, disconnected):
            self.assertFalse(disconnected())
            active[0] = False
            self.assertTrue(disconnected())
            return {'status': 'ok'}
        with worker(make_release(Engine(), stub, SECRET, lambda: active[0], wall=lambda: int(TIME), replay=Replay())) as req:
            with self.assertRaises(RemoteDisconnected):
                req('POST','/api/query',signed('POST','/api/query',body=BODY,key=KEY),BODY)
            self.assertFalse(req(headers=signed())[1]['live_available'])

    def test_keep_alive_does_not_leak_retry_after_or_timeout_across_requests(self):
        engine = Engine()
        handler = make_release(engine, lambda *a, **k: {'status': 'ok'}, SECRET, lambda: True, wall=lambda: int(TIME))
        with make_http_server('127.0.0.1', 0, handler) as server:
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
            thread.start()
            try:
                conn = HTTPConnection(*server.server_address, timeout=3)
                try:
                    # Exhaust per-network limit (3 requests) then trigger 429 with Retry-After
                    for expected_status in (200, 200, 200, 429):
                        headers = {**signed('POST', '/api/query', body=BODY, key=KEY), 'Connection': 'keep-alive'}
                        conn.request('POST', '/api/query', body=BODY, headers=headers)
                        with conn.getresponse() as res:
                            res.read()
                            self.assertEqual(res.status, expected_status)
                            if expected_status == 429:
                                self.assertIsNotNone(res.getheader('Retry-After'))
                    # Subsequent GET /api/status on the SAME keep-alive connection must NOT carry Retry-After
                    headers = {**signed('GET', '/api/status'), 'Connection': 'keep-alive'}
                    conn.request('GET', '/api/status', headers=headers)
                    with conn.getresponse() as res:
                        res.read()
                        self.assertEqual(res.status, 200)
                        self.assertIsNone(res.getheader('Retry-After'))
                finally:
                    conn.close()
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def test_canary_scope_without_receipt_still_rejects_non_k562_condition(self):
        k562, hepg2 = 'EFO:0002067', 'EFO:0001187'
        engine = Engine()
        with worker(make_release(engine, lambda *a, **k: self.fail('no RPC'), SECRET, lambda: True,
                                 public_armed=lambda: True, live_conditions=(k562, hepg2), wall=lambda: int(TIME))) as req:
            body = BODY.replace(k562.encode(), hepg2.encode())
            h = signed('POST', '/api/query', body=body, key=KEY, scope='canary')
            self.assertEqual(req('POST', '/api/query', h, body)[0], 400)
            self.assertEqual(engine.lookups, 0)

    def test_replay_expiry_capacity_and_edge_rejections(self):
        now = [0.0]
        replay = Replay(clock=lambda: now[0], capacity=2)
        self.assertTrue(replay.accept('a' * 32))
        self.assertFalse(replay.accept('a' * 32))
        self.assertTrue(replay.accept('b' * 32))
        self.assertFalse(replay.accept('c' * 32))  # capacity reached
        now[0] = 62.0  # past 2 * SKEW + 1
        self.assertTrue(replay.accept('c' * 32))

        with TemporaryDirectory() as root:
            target = Path(root) / 'target'
            target.write_text('EFO:0002067\n')
            link = Path(root) / 'LIVE_CONDITIONS'
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                read_live_conditions(link)
            receipt_link = Path(root) / 'spent'
            receipt_link.symlink_to(target)
            receipt = CanaryReceipt(receipt_link)
            self.assertFalse(receipt.available())
            self.assertFalse(receipt.claim())

        engine = Engine()
        with worker(make_release(engine, lambda *a, **k: self.fail('no RPC'), SECRET, lambda: True, wall=lambda: int(TIME))) as req:
            # Unknown route -> 404
            self.assertEqual(req('GET', '/api/other', headers=signed())[0], 404)
            # Synthetic key in signed header -> 403
            synth_key = 'synthetic-byok-not-allowed-here'
            self.assertEqual(req('POST', '/api/query', signed('POST', '/api/query', body=BODY, key=synth_key), BODY)[0], 403)
            # Oversized body (> 1024 bytes) -> 400
            big = b' ' * 1025
            self.assertEqual(req('POST', '/api/query', signed('POST', '/api/query', body=big, key=KEY), big)[0], 400)
            # Invalid JSON with valid signature -> 400
            bad_json = b'{bad'
            self.assertEqual(req('POST', '/api/query', signed('POST', '/api/query', body=bad_json, key=KEY), bad_json)[0], 400)


if __name__ == '__main__':
    unittest.main()
