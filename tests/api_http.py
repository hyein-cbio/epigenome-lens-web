"""Small HTTP client for tests; never follows redirects or sends credentials."""

import http.client
import json
from urllib.parse import urlsplit


def request(base, method, path, *, body=None, headers=None):
    origin = urlsplit(base)
    if (origin.scheme not in ("http", "https") or not origin.hostname
            or origin.username is not None or origin.password is not None
            or origin.path not in ("", "/") or origin.query or origin.fragment):
        raise ValueError("Use an HTTP(S) origin without credentials or a path")
    cls = http.client.HTTPSConnection if origin.scheme == "https" else http.client.HTTPConnection
    conn = cls(origin.hostname, origin.port, timeout=12)
    try:
        conn.request(method, path, body, {
            "Accept": "application/json",
            "User-Agent": "Epigenome-Lens-Smoke/1.0",
            **(headers or {}),
        })
        with conn.getresponse() as response:
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            return response.status, response_headers, response.read()
    finally:
        conn.close()


def post_json(base, path, body, *, origin=None):
    headers = {"Content-Type": "application/json"}
    if origin is not None:
        headers["Origin"] = origin
    return request(base, "POST", path, body=json.dumps(body).encode("utf-8"), headers=headers)


def assert_status(test, response, expected):
    status, headers, _ = response
    if headers.get("cf-mitigated") == "challenge":
        test.fail(f"Cloudflare challenge (HTTP {status}, cf-ray: {headers.get('cf-ray', 'unknown')})")
    test.assertEqual(status, expected, f"unexpected HTTP status; cf-ray: {headers.get('cf-ray', 'none')}")


def assert_json(test, response, expected=200):
    assert_status(test, response, expected)
    _, headers, body = response
    test.assertEqual(headers.get("content-type", "").split(";", 1)[0], "application/json")
    test.assertIn("no-store", {item.strip().lower() for item in headers.get("cache-control", "").split(",")})
    data = json.loads(body)
    test.assertIsInstance(data, dict)
    return data
