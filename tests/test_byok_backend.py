"""Local HTTP contract for staging BYOK. No real key, SDK, or outbound traffic."""

from contextlib import redirect_stderr
from copy import deepcopy
import importlib.util
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from api_http import assert_json, request
from test_query_server import EXAMPLES, create_fixtures

KEY = "synthetic-byok-success-sentinel"
REJECTED_KEY = "synthetic-byok-rejected-sentinel"
ERROR_KEY = "synthetic-byok-error-sentinel"
TIMEOUT_KEY = "synthetic-byok-timeout-sentinel"
ECHO_KEY = "synthetic-byok-echo-sentinel"
KEY_HEADER = "X-AlphaGenome-Key"
MISS = {"chrom": "chr1", "pos": 9201, "ref": "A", "alt": "C", "async_mode": False}


class MockByokBackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if importlib.util.find_spec("epigenome_lens") is None or importlib.util.find_spec("numpy") is None:
            raise unittest.SkipTest("local backend and NumPy are required; see tests/README.md")

    def setUp(self):
        import numpy as np
        from epigenome_lens.query_server import MockKeyRejected, QueryEngine

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fixtures = create_fixtures(np, self.root)
        self.engine = QueryEngine(**self.fixtures)
        self.template = self.engine.query_variant(query=EXAMPLES[0][0])
        self.provider_positions = []
        self.completed = 0
        self.log = self.enterContext(redirect_stderr(StringIO()))

        def provider(variant, key):
            self.provider_positions.append(variant["pos"])
            try:
                if key == REJECTED_KEY:
                    raise MockKeyRejected(key)
                if key == ERROR_KEY:
                    raise RuntimeError(key)
                if key == TIMEOUT_KEY:
                    raise TimeoutError(key)
                if key == ECHO_KEY:
                    return {"status": "ok", "nested": [{key: "reflected"}]}
                if key != KEY:
                    raise AssertionError("unexpected fake key")
                result = deepcopy(self.template)
                result["variant"] = variant
                result["cache"].update(tier="mock", origin="synthetic_fixture", cache_hit=False)
                return result
            finally:
                self.completed += 1

        self.base = self.start_server(provider)

    def start_server(self, provider=None, *, live_provider=None):
        from epigenome_lens.query_server import make_handler, make_http_server

        handler = make_handler(self.engine, byok_mock=provider, live_provider=live_provider)
        server = self.enterContext(make_http_server("127.0.0.1", 0, handler))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def post(self, *, key=None, body=None, path="/api/query", base=None, extra_headers=None):
        headers = {"Content-Type": "application/json", **(extra_headers or {})}
        if key is not None:
            headers[KEY_HEADER] = key
        payload = {**MISS, "allow_live": True} if body is None else body
        return request(base or self.base, "POST", path, body=json.dumps(payload).encode("utf-8"), headers=headers)

    def assert_clean_response(self, response, key, *, expected):
        data = assert_json(self, response, expected=expected)
        _, headers, raw = response
        self.assertNotIn(key.encode("ascii"), raw)
        self.assertNotIn(key, str(headers))
        self.assertNotIn(key, self.log.getvalue())
        self.assertNotIn("location", headers)
        return data

    def test_default_handler_never_advertises_or_enables_byok(self):
        base = self.start_server()
        status = assert_json(self, request(base, "GET", "/api/status"))
        self.assertIs(status["live_available"], False)
        self.assertNotIn("byok_mock", status)
        response = self.post(base=base, key=KEY)
        self.assert_clean_response(response, KEY, expected=503)
        self.assertEqual(self.provider_positions, [])

    def test_mock_advertises_only_and_preview_does_not_run_provider(self):
        status = assert_json(self, request(self.base, "GET", "/api/status"))
        self.assertEqual((status["live_available"], status["live_mode"], status["byok_mock"]), (True, "byok", True))
        result = assert_json(self, self.post(body={**MISS, "allow_live": False}))
        self.assertEqual(result["status"], "cache_miss")
        self.assertIs(result["live_available"], True)
        self.assertEqual(self.provider_positions, [])

    def test_confirm_rechecks_cache_and_hit_does_not_need_key(self):
        self.assertEqual(assert_json(self, self.post(body={**MISS, "allow_live": False}))["status"], "cache_miss")
        cached = deepcopy(self.template)
        cached["variant"].update(key="chr1_9201_A_C", pos=9201)
        cache_file = self.fixtures["cache_dir"] / "variants/chr1_9201_A_C/result.v3.json"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_text(json.dumps(cached), encoding="utf-8")
        result = assert_json(self, self.post())
        self.assertEqual(result["cache"]["tier"], "server_cache")
        self.assertEqual(self.provider_positions, [])

    def test_missing_non_synthetic_and_duplicate_keys_are_refused(self):
        assert_json(self, self.post(), expected=401)
        non_staging = "placeholder-non-staging-credential"
        self.assert_clean_response(self.post(key=non_staging), non_staging, expected=401)
        self.assert_clean_response(self.post(key=KEY, extra_headers={KEY_HEADER.lower(): REJECTED_KEY}), KEY, expected=401)
        self.assertEqual(self.provider_positions, [])

    def test_live_only_accepts_synchronous_post_with_key_in_header(self):
        for body, path in (({**MISS, "allow_live": True, "async_mode": True}, "/api/query"),
                           ({**MISS, "allow_live": "true"}, "/api/query"),
                           ({**MISS, "allow_live": True, "key": KEY}, "/api/query"),
                           ({**MISS, "allow_live": True}, f"/api/query?key={KEY}")):
            with self.subTest(path=path):
                self.assert_clean_response(self.post(body=body, key=KEY, path=path), KEY, expected=400)
        result = assert_json(self, request(self.base, "GET", "/api/query?q=chr1%3A9201%20A%3EC", headers={KEY_HEADER: KEY}))
        self.assertEqual(result["status"], "cache_miss")
        self.assertNotIn(KEY, self.log.getvalue())
        self.assertEqual(self.provider_positions, [])

    def test_mock_success_does_not_write_files_or_echo_key(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.assert_clean_response(self.post(key=KEY), KEY, expected=200)
        self.assertIs(result["byok_mock"], True)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["ag2"]["tracks_bundle"]["tracks"])
        self.assertEqual(result["variant"]["pos"], 9201)
        self.assertEqual(self.provider_positions, [9201])
        self.assertEqual(self.completed, 1)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_live_handler_uses_verified_preflight_and_existing_cache(self):
        key = "local-fixture-not-a-provider-key"
        calls = []

        def fake_provider(preflight, supplied_key, *, disconnected):
            self.assertFalse(disconnected())
            self.assertEqual(supplied_key, key)
            self.assertEqual(preflight["locus"]["ref"], preflight["variant"]["ref"])
            calls.append(preflight["variant"]["pos"])
            return {"status": "ok", "variant": preflight["variant"], "cache": {"tier": "byok_live"}}

        base = self.start_server(live_provider=fake_provider)
        status = assert_json(self, request(base, "GET", "/api/status"))
        self.assertEqual(status["live_profile"], "ag2_k562")
        self.assertIs(status["live_manual_only"], True)
        self.assertNotIn("byok_mock", status)
        cache_hit = assert_json(self, self.post(base=base, body={**MISS, "pos": 8001, "allow_live": True}))
        self.assertEqual(cache_hit["cache"]["tier"], "cohort_cache")
        unsupported = {**MISS, "condition": "HepG2", "allow_live": True}
        self.assert_clean_response(self.post(base=base, body=unsupported, key=key), key, expected=400)
        self.assert_clean_response(self.post(base=base, key=KEY), KEY, expected=401)
        self.assertEqual(calls, [])
        result = self.assert_clean_response(self.post(base=base, key=key), key, expected=200)
        self.assertEqual(result["cache"]["tier"], "byok_live")
        self.assertEqual(calls, [9201])
        self.assertFalse(self.fixtures["cache_dir"].exists())

    def test_corrupt_reference_stops_byok_preflight_or_allele_construction(self):
        from epigenome_lens.live_byok import _alleles, _window

        fasta = self.engine.fasta_path
        original = fasta.read_bytes()
        key = "local-fixture-not-a-provider-key"
        validations = []
        predictions = []

        def fake_provider(preflight, supplied_key, *, disconnected):
            variant = preflight["variant"]
            validations.append(variant["pos"])
            sequences = _alleles(fasta, variant, _window(variant))
            predictions.append(sequences)
            return {"status": "ok"}

        base = self.start_server(live_provider=fake_provider)
        for base_index, expected_validations in ((MISS["pos"] - 2, []), (2000, [MISS["pos"]])):
            with self.subTest(base_index=base_index):
                # The reference fixture has a 6-byte header and 80-base LF-wrapped rows.
                offset = 6 + base_index + base_index // 80
                fasta.write_bytes(original[:offset] + b"?" + original[offset + 1:])
                data = self.assert_clean_response(self.post(base=base, key=key), key, expected=503)
                self.assertEqual(data, {"status": "error", "message": "Reference data is unavailable."})
                self.assertEqual(validations, expected_validations)
                self.assertEqual(predictions, [])

    def test_unexpected_handler_failure_stays_redacted_in_byok_mode(self):
        with patch.object(self.engine, "query_variant", side_effect=RuntimeError(KEY)):
            data = self.assert_clean_response(self.post(key=KEY), KEY, expected=500)
        self.assertEqual(data, {"status": "error", "message": "Request failed."})
        self.assertIn("BYOK API: request error", self.log.getvalue())
        self.assertEqual(self.provider_positions, [])

    def test_mock_failure_timeout_and_echo_are_sanitized(self):
        for index, (key, status) in enumerate(((REJECTED_KEY, 401), (ERROR_KEY, 502), (ECHO_KEY, 502), (TIMEOUT_KEY, 504)), 1):
            with self.subTest(status=status):
                result = self.assert_clean_response(self.post(key=key), key, expected=status)
                self.assertEqual(result["status"], "error")
                self.assertEqual(self.completed, index, "mock should have ended before the HTTP response")
        self.assertFalse(self.fixtures["cache_dir"].exists())
