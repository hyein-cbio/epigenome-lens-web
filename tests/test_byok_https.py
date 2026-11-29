"""Opt-in local nginx TLS and disconnect checks. Never contacts a provider."""

import base64
from contextlib import redirect_stderr
import hashlib
import http.client
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

from api_http import assert_json
from test_query_server import create_fixtures


def unused_loopback_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class PollExpired(Exception):
    pass


@unittest.skipUnless(os.environ.get("LENS_TEST_LOCAL_HTTPS") == "1", "set LENS_TEST_LOCAL_HTTPS=1 for isolated nginx TLS tests")
class LocalByokHttpsTest(unittest.TestCase):
    def setUp(self):
        if (not shutil.which("nginx") or not shutil.which("openssl")
                or not importlib.util.find_spec("epigenome_lens") or not importlib.util.find_spec("numpy")):
            self.skipTest("requires nginx, OpenSSL, backend source and NumPy")
        import numpy as np
        from epigenome_lens.live_byok import _wait_for_rpc
        from epigenome_lens.query_server import QueryEngine, make_handler, make_http_server

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="lens-https-")))
        data_root = self.root / "fixtures"
        data_root.mkdir()
        self.engine = QueryEngine(**create_fixtures(np, data_root))
        self.key = "local-https-byok-" + secrets.token_hex(16)
        self.failure_key = "local-https-error-" + secrets.token_hex(16)
        self.deadline_key = "local-https-timeout-" + secrets.token_hex(16)
        self.abort_key = "local-https-abort-" + secrets.token_hex(16)
        self.started = threading.Event()
        self.cancelled = threading.Event()
        self.completed = threading.Event()
        self.sent = 0
        self.log = self.enterContext(redirect_stderr(StringIO()))
        testcase = self

        class PendingRpc:
            def __init__(self):
                self.deadline = time.monotonic() + 4

            def result(self, *, timeout):
                time.sleep(timeout)
                if time.monotonic() >= self.deadline:
                    raise TimeoutError()
                raise PollExpired()

            def done(self):
                return False

            def cancel(self):
                testcase.cancelled.set()

        def fake_provider(preflight, key, *, disconnected):
            self.sent += 1
            if key == self.abort_key:
                self.started.set()
                try:
                    return _wait_for_rpc(PendingRpc(), disconnected, PollExpired)
                finally:
                    self.completed.set()
            if key == self.failure_key:
                raise RuntimeError(key)
            if key == self.deadline_key:
                raise TimeoutError(key)
            if key != self.key:
                raise AssertionError("unexpected test credential")
            return {"status": "ok", "variant": preflight["variant"], "cache": {"tier": "byok_live"}}

        server = self.enterContext(make_http_server("127.0.0.1", 0, make_handler(self.engine, live_provider=fake_provider)))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.port = unused_loopback_port()
        self.origin = f"https://127.0.0.1:{self.port}"
        self.start_nginx(server.server_port)

    def start_nginx(self, backend_port):
        cert, key = self.root / "tls.crt", self.root / "tls.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key),
                        "-out", str(cert)], capture_output=True, check=True, timeout=10)
        password = secrets.token_hex(24)
        self.authorization = "Basic " + base64.b64encode(f"fixture:{password}".encode()).decode()
        digest = base64.b64encode(hashlib.sha1(password.encode()).digest()).decode()
        auth_file = self.root / "htpasswd"
        auth_file.write_text(f"fixture:{{SHA}}{digest}\n", encoding="utf-8")
        auth_file.chmod(0o600)
        config = self.root / "nginx.conf"
        self.access_log = self.root / "access.log"
        self.error_log = self.root / "error.log"
        config.write_text(f"""
daemon off;
master_process off;
pid {self.root}/nginx.pid;
error_log {self.error_log} warn;
events {{ worker_connections 64; }}
http {{
    client_body_temp_path {self.root}/client_body;
    proxy_temp_path {self.root}/proxy;
    fastcgi_temp_path {self.root}/fastcgi;
    uwsgi_temp_path {self.root}/uwsgi;
    scgi_temp_path {self.root}/scgi;
    log_format test_format '$status $upstream_status';
    access_log {self.access_log} test_format;
    map $http_origin $reject_origin {{ default 1; "" 0; "{self.origin}" 0; }}
    map $uri $byok_header {{ default ""; /api/query $http_x_alphagenome_key; }}
    server {{
        listen 127.0.0.1:{self.port} ssl;
        ssl_certificate {cert};
        ssl_certificate_key {key};
        auth_basic "Local BYOK fixture";
        auth_basic_user_file {auth_file};
        location ~ ^/api/(status|suggest|query)$ {{
            if ($reject_origin) {{ return 403; }}
            proxy_cache off;
            proxy_ignore_client_abort off;
            proxy_next_upstream off;
            proxy_read_timeout 6s;
            proxy_set_header Host 127.0.0.1:{backend_port};
            proxy_set_header Origin "";
            proxy_set_header Authorization "";
            proxy_set_header X-AlphaGenome-Key $byok_header;
            proxy_pass http://127.0.0.1:{backend_port};
        }}
        location / {{ return 404; }}
    }}
}}
""", encoding="utf-8")
        process = subprocess.Popen(["nginx", "-p", f"{self.root}/", "-c", str(config)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)

        self.addCleanup(stop)
        self.context = ssl.create_default_context(cafile=str(cert))
        for _ in range(30):
            if process.poll() is not None:
                self.fail("isolated nginx could not start")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=.2):
                    return
            except OSError:
                time.sleep(.02)
        self.fail("isolated nginx never listened")

    def connect(self):
        return http.client.HTTPSConnection("127.0.0.1", self.port, context=self.context, timeout=5)

    def send(self, conn, *, key=None, authorized=True, path="/api/query", origin=None, lookup=False, rsid=None):
        headers = {"Content-Type": "application/json", "Origin": origin or self.origin}
        if authorized:
            headers["Authorization"] = self.authorization
        if key is not None:
            headers["X-AlphaGenome-Key"] = key
        if path == "/api/status":
            conn.request("GET", path, headers=headers)
            return
        query = {"query": rsid or "chr1:9201 A>C", "async_mode": False, "allow_live": not lookup}
        conn.request("POST", path, body=json.dumps(query).encode(), headers=headers)

    def request(self, **kwargs):
        conn = self.connect()
        try:
            self.send(conn, **kwargs)
            with conn.getresponse() as res:
                return res.status, {k.lower(): v for k, v in res.getheaders()}, res.read()
        finally:
            conn.close()

    def assert_no_persistence(self):
        self.assertFalse(self.engine.variants_cache_dir.exists())
        logs = self.log.getvalue()
        for path in (self.access_log, self.error_log):
            if path.exists():
                logs += path.read_text(encoding="utf-8")
        for key in (self.key, self.failure_key, self.deadline_key, self.abort_key, self.authorization):
            self.assertNotIn(key, logs)

    def test_https_access_and_key_forwarding_only_for_confirmed_miss(self):
        self.assertEqual(self.request(key=self.key, authorized=False)[0], 401)
        self.assertEqual(self.request(key=self.key, origin="https://untrusted.invalid")[0], 403)
        self.assertIs(assert_json(self, self.request(path="/api/status"))["live_manual_only"], True)
        self.assertEqual(assert_json(self, self.request(rsid="rs990000001"))["cache"]["tier"], "cohort_cache")
        self.assertEqual(assert_json(self, self.request(lookup=True))["status"], "cache_miss")
        self.assertEqual(self.request()[0], 401)
        self.assertEqual(self.sent, 0)
        response = self.request(key=self.key)
        self.assertEqual(assert_json(self, response)["cache"]["tier"], "byok_live")
        self.assertNotIn(self.key.encode(), response[2])
        self.assertNotIn("location", response[1])
        self.assertEqual(self.sent, 1)
        self.assert_no_persistence()

    def test_failure_and_timeout_do_not_echo_credentials(self):
        for key, status in ((self.failure_key, 502), (self.deadline_key, 504)):
            with self.subTest(status=status):
                response = self.request(key=key)
                self.assertEqual(assert_json(self, response, status)["status"], "error")
                self.assertNotIn(key.encode(), response[2])
        self.assert_no_persistence()

    def test_client_disconnect_cancels_pending_rpc_through_nginx(self):
        conn = self.connect()
        try:
            self.send(conn, key=self.abort_key)
            self.assertTrue(self.started.wait(2), "provider did not start")
            conn.sock.shutdown(socket.SHUT_RDWR)
        finally:
            conn.close()
        self.assertTrue(self.cancelled.wait(2), "upstream cancellation did not propagate")
        self.assertTrue(self.completed.wait(2), "request did not release the pending RPC")
        self.assert_no_persistence()
