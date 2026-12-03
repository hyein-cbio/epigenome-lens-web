#!/usr/bin/env python3
"""Check the public cache-only API without credentials or live requests."""

import argparse
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


opener = build_opener(NoRedirect())


def get_json(base, path, *, body=None, origin=None):
    headers = {"Accept": "application/json", "User-Agent": "Epigenome-Lens-Smoke/1.0"}
    if origin:
        headers["Origin"] = origin
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode("utf-8")
    request = Request(base.rstrip("/") + path, data=body, headers=headers)
    try:
        with opener.open(request, timeout=15) as response:
            if response.status != 200:
                raise ValueError(f"{path}: expected HTTP 200 without redirects")
            if response.headers.get_content_type() != "application/json":
                raise ValueError(f"{path}: expected JSON response")
            cache_control = response.headers.get("Cache-Control", "")
            if "no-store" not in {part.strip().lower() for part in cache_control.split(",")}:
                raise ValueError(f"{path}: expected Cache-Control: no-store")
            data = json.load(response)
            if not isinstance(data, dict):
                raise ValueError(f"{path}: expected a JSON object")
            return data
    except HTTPError as exc:
        with exc:
            ray = exc.headers.get("cf-ray")
            details = ", Cloudflare challenge" if exc.headers.get("cf-mitigated") == "challenge" else ""
            if ray:
                details += f" (cf-ray: {ray})"
            raise ValueError(f"{path}: HTTP {exc.code}{details}") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="+", help="API or Vercel frontend base URL(s)")
    parser.add_argument("--origin", help="Optional frontend Origin for the example POST")
    parser.add_argument("--example", help="Public rsID with precomputed AG2 tracks")
    args = parser.parse_args()

    failed = False
    for base in args.base:
        try:
            status = get_json(base, "/api/status")
            if status.get("live_available") is not False:
                raise ValueError("/api/status: expected live_available: false")
            cohort = status.get("cohort_variants")
            if type(cohort) is not int or cohort < 0:
                raise ValueError("/api/status: missing or invalid cohort_variants")
            print(f"{base}: status OK (cohort={cohort}, fasta={status.get('fasta_available')}, live=false)", flush=True)
            if args.example:
                result = get_json(
                    base, "/api/query", origin=args.origin,
                    body={"query": args.example, "allow_live": False, "async_mode": False},
                )
                ag2 = result.get("ag2")
                if result.get("status") != "ok" or not isinstance(ag2, dict) or not ag2.get("tracks_bundle"):
                    raise ValueError(f"/api/query: {args.example} has no AG2 tracks (status={result.get('status')})")
                print(f"{base}: cache-only POST OK ({args.example})", flush=True)
        except (ValueError, URLError, OSError) as exc:
            print(f"{base}: FAIL: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
