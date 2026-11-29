"""Opt-in, read-only checks for an existing Docker/nginx/Cloudflare/Vercel route."""

import os
import unittest
from urllib.parse import urlencode

from api_http import assert_json, assert_status, post_json, request

BASE = os.environ.get("LENS_TEST_URL")
ORIGIN = os.environ.get("LENS_TEST_ORIGIN")
AG2_RSID = os.environ.get("LENS_TEST_AG2_RSID")
AG1_RSID = os.environ.get("LENS_TEST_AG1_RSID")
PROXIED = os.environ.get("LENS_TEST_PROXY") == "1"
WEB = os.environ.get("LENS_TEST_WEB") == "1"


@unittest.skipUnless(BASE, "set LENS_TEST_URL to check a running deployment")
class DeployedApiTest(unittest.TestCase):
    def test_cache_only_status(self):
        status = assert_json(self, request(BASE, "GET", "/api/status"))
        self.assertIs(status["live_available"], False)
        self.assertIsInstance(status["fasta_available"], bool)
        self.assertIs(type(status["cohort_variants"]), int)
        self.assertGreaterEqual(status["cohort_variants"], 1 if AG2_RSID or AG1_RSID else 0)

    def test_suggestions(self):
        rsid = AG2_RSID or AG1_RSID
        path = "/api/suggest" + ("?" + urlencode({"q": rsid}) if rsid else "")
        result = assert_json(self, request(BASE, "GET", path))
        self.assertIsInstance(result["genes"], list)
        self.assertIsInstance(result["variants"], list)
        if rsid:
            self.assertTrue(any(item.get("rsid") == rsid for item in result["variants"]), f"no suggestion for {rsid}")

    def check_graph(self, rsid, *, discordant):
        result = assert_json(self, post_json(BASE, "/api/query", {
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
