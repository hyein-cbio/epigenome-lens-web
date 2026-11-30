"""Signed BYOK worker. Start separately from the public cache; disarmed by default."""
from collections import deque
from contextvars import ContextVar
from hashlib import sha256
from hmac import compare_digest, digest
from io import BytesIO
import json
import os
from pathlib import Path
from re import fullmatch
from threading import Lock
from time import monotonic, time

from byok_admission import Admission
from epigenome_lens.artifacts import K562
from epigenome_lens.live_byok import (ByokClientDisconnected, ByokBusy, PRESET_CONDITIONS, STOP_FILE,
                                     live_capabilities, make_live_provider, supports_variant)
from epigenome_lens.query_server import LIVE_KEY, QueryEngine, make_handler, make_http_server

SKEW = 30
HEADER_NAMES = ('Time', 'Nonce', 'Bucket', 'Signature')
CANARY = {'chrom': 'chr7', 'pos': 117587806, 'ref': 'G', 'alt': 'C', 'condition': 'EFO:0002067'}


class CanaryReceipt:
    """Persist an empty spent marker, never a key, IP, query or prediction."""
    def __init__(self, path):
        self.path = Path(path)

    def available(self):
        return self.path.parent.is_dir() and not self.path.exists() and not self.path.is_symlink()

    def claim(self):
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            parent = os.open(self.path.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        except OSError:
            # If a receipt was created but could not be committed, do not dispatch.
            return False
        return True


def marker_present(path):
    return path.exists() or path.is_symlink()


def lease_armed(marker, *, stop=STOP_FILE, clock=time):
    if marker.is_symlink() or not marker.is_file():
        return False
    try:
        expires = int(marker.read_text().strip())
        return 0 < expires - clock() <= 1800 and not marker_present(stop)
    except (OSError, ValueError):
        return False


def public_gate_armed(state, *, stop=STOP_FILE, clock=time):
    lease, service = state / 'PUBLIC_ARMED', state / 'PUBLIC_ENABLED'
    if marker_present(state / 'ARMED') or marker_present(stop):
        return False
    if not marker_present(service):
        return lease_armed(lease, stop=stop, clock=clock)
    if marker_present(lease) or service.is_symlink() or not service.is_file():
        return False
    try:
        return service.read_text(encoding='ascii') == 'enabled-v1\n'
    except (OSError, UnicodeError):
        return False


def sign(secret, stamp, nonce, method, target, bucket, body, key, *, scope='canary'):
    protocol = 'lens/byok/public/v1' if scope == 'public' else 'lens/byok/live/v1'
    data = '\n'.join((protocol, stamp, nonce, method, target, bucket,
                      sha256(body).hexdigest(), sha256(key.encode('ascii')).hexdigest())).encode()
    return digest(secret, data, 'sha256').hex()


class Replay:
    def __init__(self, clock=monotonic, capacity=2048):
        self.clock, self.capacity = clock, capacity
        self.pending, self.seen = deque(), set()
        self.lock = Lock()

    def accept(self, nonce):
        with self.lock:
            now = self.clock()
            while self.pending and self.pending[0][0] <= now:
                _, previous = self.pending.popleft()
                self.seen.remove(previous)
            if nonce in self.seen or len(self.seen) >= self.capacity:
                return False
            self.pending.append((now + 2 * SKEW + 1, nonce))
            self.seen.add(nonce)
            return True


def read_live_conditions(path):
    if not marker_present(path):
        return (K562,)
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected a regular live conditions file')
    chosen = path.read_text(encoding='ascii').splitlines()
    if K562 not in chosen or len(set(chosen)) != len(chosen) or not set(chosen) <= set(PRESET_CONDITIONS):
        raise ValueError('Approve K562 and only named presets, once per line')
    return tuple(c for c in PRESET_CONDITIONS if c in chosen)


def make_release(engine, provider, secret, armed, *, public_armed=None, admission=None, replay=None, receipt=None,
                 live_conditions=(K562,), wall=time):
    admission = admission if admission is not None else Admission()
    replay = replay if replay is not None else Replay()
    release_context = ContextVar('release_scope', default='canary')

    def scope_armed(scope):
        return bool(public_armed and public_armed()) if scope == 'public' else armed()

    def guarded(preflight, key, *, disconnected):
        scope = release_context.get()
        if not scope_armed(scope):
            raise ByokBusy()
        result = provider(preflight, key, disconnected=lambda: not scope_armed(scope) or disconnected())
        if not scope_armed(scope):
            raise ByokClientDisconnected()
        return result

    class Handler(make_handler(engine, live_provider=guarded, live_conditions=live_conditions)):
        def log_request(self, code='-', size='-'):
            if getattr(self, 'release_scope', None) == 'public' and self.command == 'POST':
                self.log_message('BYOK public: HTTP %s', code)
                return
            super().log_request(code, size)

        def end_headers(self):
            self.send_header('X-Lens-Byok-Origin', 'signed-live-v1')
            if getattr(self, 'retry_after', None) is not None:
                self.send_header('Retry-After', str(self.retry_after))
            return super().end_headers()

        def do_GET(self):
            if not self._enforce_local_client():
                return
            scope = self.release_scope
            enabled = scope_armed(scope) and (scope != 'canary' or receipt is None or receipt.available())
            conditions = live_conditions if scope == 'public' else (K562,)
            self._send_json({'live_available': enabled, 'live_mode': 'byok' if enabled else 'off',
                             'live_manual_only': True, 'live_scope': scope, **live_capabilities(conditions)})

        def do_POST(self):
            original = self.rfile
            token = release_context.set('canary')
            try:
                super().do_POST()
            finally:
                release_context.reset(token)
                self.rfile = original

        def _enforce_local_client(self):
            self.retry_after = None
            self.release_scope = None
            self.network_bucket = None
            if not super()._enforce_local_client():
                return False
            is_query = self.command == 'POST' and self.path == '/api/query'
            is_status = self.command == 'GET' and self.path == '/api/status'
            if not (is_query or is_status):
                self._send_json({'status': 'error'}, 404)
                return False

            candidates = [self.headers.get_all('X-Lens-Live-' + n, []) for n in HEADER_NAMES]
            keys = self.headers.get_all('X-AlphaGenome-Key', [])
            scopes = self.headers.get_all('X-Lens-Live-Scope', [])
            if any(len(values) != 1 for values in candidates) or scopes not in ([], ['public']):
                self._send_json({'status': 'error'}, 403)
                return False
            scope = 'public' if scopes else 'canary'
            stamp, nonce, bucket, signature = (values[0] for values in candidates)
            if (not fullmatch(r'[0-9]{1,12}', stamp) or abs(int(stamp) - wall()) > SKEW
                    or not fullmatch(r'[0-9a-f]{32}', nonce) or not fullmatch(r'[0-9a-f]{64}', signature)
                    or (is_status and (bucket != '-' or keys))
                    or (is_query and (not fullmatch(r'[0-9a-f]{64}', bucket) or len(keys) != 1
                                      or not LIVE_KEY.fullmatch(keys[0]) or keys[0].startswith('synthetic-byok-')))):
                self._send_json({'status': 'error'}, 403)
                return False
            body = b''
            if is_query:
                prev_timeout = self.connection.gettimeout()
                try:
                    lengths = self.headers.get_all('Content-Length', [])
                    if len(lengths) != 1 or not fullmatch(r'[0-9]{1,4}', lengths[0]):
                        raise ValueError()
                    size = int(lengths[0])
                    if not 1 <= size <= 1024:
                        raise ValueError()
                    self.connection.settimeout(4)
                    body = self.rfile.read(size)
                    if len(body) != size:
                        raise ValueError()
                except (ValueError, OSError):
                    self._send_json({'status': 'error'}, 400)
                    return False
                finally:
                    try:
                        self.connection.settimeout(prev_timeout)
                    except OSError:
                        pass
            expected = sign(secret, stamp, nonce, self.command, self.path, bucket, body, keys[0] if keys else '', scope=scope)
            if not compare_digest(expected, signature) or not replay.accept(nonce):
                self._send_json({'status': 'error'}, 403)
                return False
            self.release_scope = scope
            if is_query:
                if not scope_armed(scope):
                    self._send_json({'status': 'error', 'message': 'Live BYOK is disabled.'}, 503)
                    return False
                allowed_conditions = live_conditions if scope == 'public' else (K562,)
                try:
                    variant = json.loads(body)
                    if (not isinstance(variant, dict) or set(variant) != {'chrom', 'pos', 'ref', 'alt', 'condition', 'allow_live', 'async_mode'}
                            or variant['allow_live'] is not True or variant['async_mode'] is not False
                            or type(variant['condition']) is not str or variant['condition'] not in allowed_conditions
                            or (scope == 'canary' and receipt is not None and any(variant[k] != v for k, v in CANARY.items()))):
                        raise ValueError()
                except (UnicodeError, ValueError):
                    self._send_json({'status': 'error'}, 400)
                    return False
                self.rfile = BytesIO(body)
                release_context.set(scope)
            self.network_bucket = bucket
            return True

        def _send_query_result(self, result, *, allow_live=False):
            if not allow_live or result['status'] != 'cache_miss' or not supports_variant(result['variant'], live_conditions):
                return super()._send_query_result(result, allow_live=allow_live)
            release, retry = admission.admit(self.network_bucket)
            if release is None:
                self.retry_after = retry
                return self._send_json({'status': 'error', 'message': 'Live query rate limit reached.'}, 429)
            try:
                if self.release_scope == 'canary' and receipt is not None and (not armed() or not receipt.claim()):
                    return self._send_json({'status': 'error', 'message': 'Canary already used or unavailable.'}, 429)
                return super()._send_query_result(result, allow_live=allow_live)
            finally:
                release()

    return Handler


if __name__ == '__main__':
    state = Path('/byok-state')
    secret = Path('/byok-signing-key').read_bytes().strip()
    if not fullmatch(rb'[a-f0-9]{64}', secret):
        raise RuntimeError('Origin signing key not configured')
    engine = QueryEngine(cache_dir=Path('/cache'))  # Same read-only mount as the public cache process.
    provider = make_live_provider(engine.fasta_path)

    def armed():
        # The lease expires without a redeploy; the existing global STOP still wins.
        return lease_armed(state / 'ARMED')

    def public_armed():
        return public_gate_armed(state)

    def canary_armed():
        return not any(marker_present(state / n) for n in ('PUBLIC_ARMED', 'PUBLIC_ENABLED')) and armed()

    receipt = CanaryReceipt('/byok-receipts/spent')
    with make_http_server('127.0.0.1', 18889, make_release(
            engine, provider, secret, canary_armed, public_armed=public_armed, receipt=receipt,
            live_conditions=read_live_conditions(state / 'LIVE_CONDITIONS'))) as server:
        server.serve_forever()
