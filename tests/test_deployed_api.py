"""Opt-in, read-only checks for an existing Docker/nginx/Cloudflare/Vercel route."""

import os
import unittest
from urllib.parse import urlencode, urlsplit

from api_http import assert_json, assert_status, post_json, request

BASE = os.environ.get("LENS_TEST_URL")
ORIGIN = os.environ.get("LENS_TEST_ORIGIN")
AG2_RSID = os.environ.get("LENS_TEST_AG2_RSID")
AG1_RSID = os.environ.get("LENS_TEST_AG1_RSID")
PROXIED = os.environ.get("LENS_TEST_PROXY") == "1"
WEB = os.environ.get("LENS_TEST_WEB") == "1"
WWW_URL = os.environ.get("LENS_TEST_WWW_URL")
CACHE_ORIGIN = os.environ.get("LENS_TEST_CACHE_ORIGIN")
MISS_QUERY = os.environ.get("LENS_TEST_MISS_QUERY")
BYOK = os.environ.get("LENS_TEST_BYOK")
BYOK_FLAG = os.environ.get("LENS_TEST_BYOK_FLAG")
LIVE_CONDITIONS = os.environ.get("LENS_TEST_LIVE_CONDITIONS", "").split()
ALIAS = os.environ.get("LENS_TEST_BYOK_ALIAS")
PRIVATE_ORIGIN = os.environ.get("LENS_TEST_BYOK_ORIGIN")
RATE_LIMIT = os.environ.get("LENS_TEST_EDGE_RATE_LIMIT") == "1"
CACHE_HIT_STATUSES = {"HIT", "STALE", "UPDATING", "REVALIDATED"}


def expected_live_post_status(flag_on_status):
    # A closed worker can sit behind an enabled Vercel gateway.
    flag = BYOK_FLAG if BYOK_FLAG is not None else ("on" if BYOK == "ready" else "off")
    if flag not in {"on", "off"} or (BYOK == "ready" and flag == "off"):
        raise ValueError("Use LENS_TEST_BYOK_FLAG=on or off; ready requires on")
    return flag_on_status if flag == "on" else 503


def assert_uncached_json(test, response, expected=200):
    data = assert_json(test, response, expected)
    _, headers, _ = response
    test.assertNotIn(headers.get("cf-cache-status", "").upper(), CACHE_HIT_STATUSES)
    return data


@unittest.skipUnless(BASE, "set LENS_TEST_URL to check a running deployment")
class DeployedApiTest(unittest.TestCase):
    def cache_result(self, response):
        data = assert_uncached_json(self, response)
        if CACHE_ORIGIN:
            self.assertEqual(response[1].get("x-lens-cache-origin"), CACHE_ORIGIN)
        return data

    def test_cache_only_status(self):
        status = self.cache_result(request(BASE, "GET", "/api/status"))
        self.assertIs(status["live_available"], False)
        self.assertIsInstance(status["fasta_available"], bool)
        self.assertIs(type(status["cohort_variants"]), int)
        self.assertGreaterEqual(status["cohort_variants"], 1 if AG2_RSID or AG1_RSID else 0)

    def test_suggestions(self):
        rsid = AG2_RSID or AG1_RSID
        path = "/api/suggest" + ("?" + urlencode({"q": rsid}) if rsid else "")
        result = self.cache_result(request(BASE, "GET", path))
        self.assertIsInstance(result["genes"], list)
        self.assertIsInstance(result["variants"], list)
        if rsid:
            self.assertTrue(any(item.get("rsid") == rsid for item in result["variants"]), f"no suggestion for {rsid}")

    @unittest.skipUnless(MISS_QUERY, "set LENS_TEST_MISS_QUERY to check a public, REF-valid uncached example")
    def test_cache_miss_requires_no_key_and_never_dispatches(self):
        result = self.cache_result(post_json(BASE, "/api/query", {
            "query": MISS_QUERY, "allow_live": False, "async_mode": False,
        }, origin=ORIGIN))
        self.assertEqual(result["status"], "cache_miss")
        self.assertEqual(result["api_calls"], 0)
        self.assertIs(result["live_available"], False)
        self.assertNotIn("ag2", result)

    def check_graph(self, rsid, *, discordant):
        result = self.cache_result(post_json(BASE, "/api/query", {
            "query": rsid, "allow_live": False, "async_mode": False,
        }, origin=ORIGIN))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["variant"]["rsid"], rsid)
        self.assertIs(result["cache"]["cache_hit"], True)
        self.assertEqual(result["cache"]["api_calls"], 0)
        tracks = result["ag2"]["tracks_bundle"]["tracks"]
        self.assertTrue(tracks, "AG2 graph has no tracks")
        self.assertTrue(all(track["ref"] and len(track["ref"]) == len(track["alt"]) for track in tracks),
                        "AG2 graph has empty or misaligned REF/ALT arrays")
        self.assertIs(result["cross_check"]["has_discrepancy"], discordant)
        if discordant:
            self.assertTrue(result["ag1"]["comparison_tracks"], "AG1 comparison graph has no tracks")
        else:
            self.assertIsNone(result["ag1"])

    @unittest.skipUnless(AG2_RSID, "set LENS_TEST_AG2_RSID to check a public concordant example")
    def test_concordant_graph_shows_ag2_only(self):
        self.check_graph(AG2_RSID, discordant=False)

    @unittest.skipUnless(AG1_RSID, "set LENS_TEST_AG1_RSID to check a public discordant example")
    def test_discordant_graph_includes_ag1(self):
        self.check_graph(AG1_RSID, discordant=True)

    @unittest.skipUnless(PROXIED, "set LENS_TEST_PROXY=1 to check the public route allowlist")
    def test_private_routes_are_not_exposed(self):
        for path in ("/api/queue", "/api/cache"):
            with self.subTest(path=path):
                assert_status(self, request(BASE, "GET", path), 404)

    @unittest.skipUnless(PROXIED, "set LENS_TEST_PROXY=1 to check the public Origin policy")
    def test_unapproved_origin_is_rejected(self):
        response = request(BASE, "GET", "/api/status", headers={"Origin": "https://untrusted.invalid"})
        assert_status(self, response, 403)

    @unittest.skipUnless(WEB, "set LENS_TEST_WEB=1 to check a static frontend deployment")
    def test_frontend_serves_html_script_and_stylesheet(self):
        assets = {
            "/": {"text/html"},
            "/app.js": {"application/javascript", "text/javascript"},
            "/styles.css": {"text/css"},
        }
        for path, content_types in assets.items():
            with self.subTest(path=path):
                response = request(BASE, "GET", path, headers={"Accept": "*/*"})
                assert_status(self, response, 200)
                _, headers, body = response
                self.assertIn(headers.get("content-type", "").split(";", 1)[0], content_types)
                self.assertTrue(body.strip(), "empty frontend response")

    @unittest.skipUnless(WEB, "set LENS_TEST_WEB=1 to check a static frontend deployment")
    def test_frontend_html_cannot_be_framed(self):
        for path in ("/", "/index.html", "/index.html/", "/byok-canary.html", "/byok-canary.html/"):
            with self.subTest(path=path):
                response = request(BASE, "GET", path)
                assert_status(self, response, 200)
                _, headers, _ = response
                self.assertEqual(headers.get("x-frame-options", "").upper(), "DENY")
                csp = {directive.strip() for directive in headers.get("content-security-policy", "").split(";")}
                self.assertIn("frame-ancestors 'none'", csp)
                if path.rstrip("/") == "/byok-canary.html":
                    cache_control = {item.strip() for item in headers.get("cache-control", "").split(",")}
                    self.assertTrue({"private", "no-store"} <= cache_control)
                    self.assertEqual(headers.get("referrer-policy"), "no-referrer")

    @unittest.skipUnless(WWW_URL, "set LENS_TEST_WWW_URL to check the canonical redirect")
    def test_www_redirect_preserves_path_and_query(self):
        for path in ("/", "/api/suggest?q=review-check"):
            with self.subTest(path=path):
                response = request(WWW_URL, "GET", path)
                assert_status(self, response, 308)
                self.assertEqual(response[1].get("location"), BASE.rstrip("/") + path)


@unittest.skipUnless(BASE and BYOK, "set LENS_TEST_URL and LENS_TEST_BYOK=ready or closed")
class DeployedByokTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if BYOK not in {"ready", "closed"} or urlsplit(BASE).scheme != "https":
            raise ValueError("Use LENS_TEST_BYOK=ready or closed with an HTTPS frontend")

    def test_public_readiness_is_independent_of_cache(self):
        ready = assert_uncached_json(self, request(BASE, "GET", "/api/byok/status"))
        expected = {"live_available": BYOK == "ready"}
        if BYOK == "ready":
            expected.update(live_mode="byok", live_manual_only=True, live_via_gateway=True)
            if LIVE_CONDITIONS:
                self.assertCountEqual(ready.get("live_conditions", []), LIVE_CONDITIONS)
                expected.update(live_profile="ag2_reference", live_conditions=ready["live_conditions"])
            else:
                expected["live_profile"] = "ag2_k562"
        self.assertEqual(ready, expected)
        cache = assert_uncached_json(self, request(BASE, "GET", "/api/status"))
        self.assertIs(cache["live_available"], False)

    def test_signed_preflight_is_not_public(self):
        self.assert_public_error(request(BASE, "GET", "/api/byok/status?preflight=public"), 403)

    def assert_public_error(self, response, expected):
        data = assert_uncached_json(self, response, expected)
        self.assertEqual(data["status"], "error")
        self.assertNotIn("variant", data)
        self.assertNotIn("ag2", data)
        self.assertNotIn("set-cookie", response[1])
        self.assertNotIn("x-lens-byok-origin", response[1])

    def test_live_route_rejects_get(self):
        self.assert_public_error(request(BASE, "GET", "/api/byok/live"), 405)

    def test_live_post_without_key_is_refused(self):
        status = expected_live_post_status(401)
        self.assert_public_error(post_json(BASE, "/api/byok/live", {}, origin=BASE.rstrip("/")), status)

    def test_cross_origin_post_is_refused_before_querying(self):
        status = expected_live_post_status(400)
        self.assert_public_error(post_json(BASE, "/api/byok/live", {}, origin="https://untrusted.invalid"), status)

    @unittest.skipUnless(ALIAS, "set LENS_TEST_BYOK_ALIAS for the cache-only frontend alias")
    def test_legacy_alias_never_advertises_live(self):
        self.assertEqual(assert_uncached_json(self, request(ALIAS, "GET", "/api/byok/status")), {"live_available": False})
        cache_response = request(ALIAS, "GET", "/api/status")
        self.assertIs(assert_uncached_json(self, cache_response)["live_available"], False)
        if CACHE_ORIGIN:
            self.assertEqual(cache_response[1].get("x-lens-cache-origin"), CACHE_ORIGIN)

    @unittest.skipUnless(PRIVATE_ORIGIN, "set LENS_TEST_BYOK_ORIGIN for the Access-protected API origin")
    def test_private_origin_denies_anonymous_requests(self):
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                response = (request(PRIVATE_ORIGIN, "GET", "/api/byok/status") if method == "GET"
                            else post_json(PRIVATE_ORIGIN, "/api/byok/query", {}))
                status, headers, _ = response
                self.assertIn(status, (302, 401, 403))
                assert_status(self, response, status)  # Do not mistake a bot challenge for Access.
                if status == 302:
                    self.assertTrue((urlsplit(headers.get("location", "")).hostname or "").endswith(".cloudflareaccess.com"))
                self.assertNotIn("x-lens-byok-origin", headers)
                self.assertNotIn("x-lens-rollout-mode", headers)


@unittest.skipUnless(RATE_LIMIT and BASE == "https://epigenome-lens.cc" and BYOK in {"ready", "closed"},
                     "explicitly opt in to the short keyless production edge-limit probe")
class DeployedEdgeLimitTest(unittest.TestCase):
    def test_live_rate_limit_does_not_block_cache(self):
        unthrottled = expected_live_post_status(401)
        for _ in range(8):
            response = post_json(BASE, "/api/byok/live", {}, origin=BASE)
            if response[0] == 429:
                assert_status(self, response, 429)
                break
            assert_status(self, response, unthrottled)
        else:
            self.fail("Expected HTTP 429 within eight keyless requests; check the Vercel live-path rule")
        cache = assert_uncached_json(self, request(BASE, "GET", "/api/status"))
        self.assertIs(cache["live_available"], False)
        seen = assert_uncached_json(self, request(BASE, "GET", "/api/byok/status"))
        self.assertIs(seen["live_available"], BYOK == "ready")
