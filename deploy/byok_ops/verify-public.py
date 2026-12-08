"""Verify the production BYOK gate and cache fallback. Never send a provider key."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SITE = "epigenome-lens.cc"
ALIAS = "epigenome-lens-web.vercel.app"
CACHE = "cache.epigenome-lens.cc"
STATE = Path(os.environ.get("EPIGENOME_LENS_BYOK_STATE", Path.home() / ".local/state/epigenome-lens/byok"))


PREFLIGHT_REASONS = frozenset({
    "cache_policy", "canary_access", "cloudflare_challenge", "configuration",
    "deadline", "origin_signature", "origin_unavailable", "service_auth",
})


class ProbeFailure(Exception):
    def __init__(self, step, reason, status=None):
        self.step, self.reason, self.status = step, reason, status


def require(condition, step, reason, status=None):
    if not condition:
        raise ProbeFailure(step, reason, status)


def addresses(host):
    query = urlencode({"name": host, "type": "A"})
    request = Request("https://dns.google/resolve?" + query, headers={"Accept": "application/dns-json"})
    try:
        with urlopen(request, timeout=6) as response:
            ips = [str(ipaddress.IPv4Address(row["data"])) for row in json.load(response).get("Answer", []) if row["type"] == 1]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ProbeFailure("dns", "dns_lookup") from exc
    require(ips, "dns", "no_address")
    return ips


def request(host, path, ip=None, *, step, code=None, data=None):
    with TemporaryDirectory() as root:
        head, body = Path(root) / "headers", Path(root) / "body"
        pinned = ["--resolve", f"{host}:443:{ip}"] if ip else []
        extra = ["-H", f"Origin: https://{host}", "-H", "Content-Type: application/json", "--data", json.dumps(data)] if data is not None else []
        # Supply the access code on stdin, not argv, and ignore user curl config to avoid tracing.
        config = f'header = "X-Lens-Canary-Access: {code}"\n' if code else ""
        try:
            status = int(subprocess.check_output([
                "curl", "--disable", "-sS", "--max-time", "7", *pinned, "-K", "-", *extra,
                "-D", str(head), "-o", str(body), "-w", "%{http_code}", f"https://{host}{path}",
            ], input=config, text=True, stderr=subprocess.DEVNULL))
        except subprocess.CalledProcessError as exc:
            raise ProbeFailure(step, "request_timeout" if exc.returncode == 28 else "request_transport") from exc
        hdr, raw = head.read_bytes(), body.read_bytes()
        if code:
            require(code.encode() not in hdr and code.encode() not in raw, step, "credential_echo", status)
        fields = {k.lower(): v.strip() for line in hdr.decode("latin-1").splitlines() if ":" in line for k, v in [line.split(":", 1)]}
        require(fields.get("cf-mitigated", "").lower() != "challenge", step, "cloudflare_challenge", status)
        try:
            result = json.loads(raw)
        except ValueError as exc:
            raise ProbeFailure(step, "response_format", status) from exc
        require(isinstance(result, dict), step, "response_format", status)
        return status, fields, result


def condition_profile(data, approved, status):
    if approved == {'EFO:0002067'}:
        return {'live_profile': 'ag2_k562'}
    actual = data.get('live_conditions')
    require(isinstance(actual, list) and len(actual) == len(approved) and
            all(isinstance(item, str) for item in actual) and set(actual) == approved,
            "preflight", "condition_profile", status)
    return {'live_profile': 'ag2_reference', 'live_conditions': actual}


def check(mode, flag, probe_post=False):
    config = STATE / 'control/LIVE_CONDITIONS'
    approved = set(config.read_text().splitlines()) if config.is_file() else {'EFO:0002067'}
    code = (STATE / "canary-code").read_text().strip()
    require(re.fullmatch(r"[a-f0-9]{64}", code), "preflight", "configuration")
    for i, ip in enumerate(addresses(SITE)):
        status, headers, data = request(SITE, "/api/byok/status?preflight=public", ip, step="preflight", code=code)
        reason = data.get("reason")
        if not isinstance(reason, str) or reason not in PREFLIGHT_REASONS:
            reason = "unexpected_http"
        require(status == 200, "preflight", reason, status)
        require("no-store" in headers.get("cache-control", ""), "preflight", "cache_policy", status)
        require(type(data.get("public_flag")) is bool, "preflight", "response_format", status)
        enabled = data["public_flag"]
        require(flag == "any" or enabled is (flag == "on"), "preflight", "public_flag", status)
        profile = condition_profile(data, approved, status)
        require(data == {"preflight_ok": True, "live_available": mode == "ready", "public_flag": enabled, **profile},
                "preflight", "readiness_mismatch", status)
        status, headers, public = request(SITE, "/api/byok/status", ip, step="public_status")
        require(status == 200, "public_status", "unexpected_http", status)
        require("no-store" in headers.get("cache-control", ""), "public_status", "cache_policy", status)
        expected = {"live_available": mode == "ready"}
        if mode == "ready":
            expected.update(live_mode="byok", live_manual_only=True, live_via_gateway=True, **profile)
        require(public == expected, "public_status", "readiness_mismatch", status)
        if probe_post and i == 0:
            status, _, _ = request(SITE, "/api/byok/live", ip, step="keyless_post", data={})
            require(status == (401 if enabled else 503), "keyless_post", "unexpected_http", status)
        status, headers, cache_status = request(SITE, "/api/status", ip, step="cache_status")
        require(status == 200 and headers.get("x-lens-cache-origin") == CACHE and cache_status.get("live_available") is False,
                "cache_status", "cache_status", status)
        print(f"{ip}: flag={'on' if enabled else 'off'}, public={mode}, cache separate")
    status, headers, graph = request(ALIAS, "/api/query", step="cache_graph", data={
        "query": "rs752281590", "allow_live": False, "async_mode": False,
    })
    require(status == 200 and headers.get("x-lens-cache-origin") == CACHE, "cache_graph", "unexpected_http", status)
    try:
        valid_graph = (graph["cache"]["cache_hit"] and graph["cache"]["api_calls"] == 0 and
                       graph["ag1"] and graph["ag2"]["tracks_bundle"]["tracks"])
    except (KeyError, TypeError):
        valid_graph = False
    require(valid_graph, "cache_graph", "cache_payload", status)
    status, _, alias = request(ALIAS, "/api/byok/status", step="alias_status")
    require(status == 200 and alias == {"live_available": False}, "alias_status", "readiness_mismatch", status)
    print("Legacy alias remains cache-only; AG1/AG2 graph verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["closed", "ready"])
    parser.add_argument("--flag", choices=["on", "off", "any"], default="any")
    parser.add_argument("--probe-post", action="store_true")
    args = parser.parse_args()
    try:
        check(args.mode, args.flag, args.probe_post)
    except ProbeFailure as exc:
        http = exc.status if isinstance(exc.status, int) and 100 <= exc.status <= 599 else "none"
        print(f"BYOK_PROBE_FAILED step={exc.step} http={http} reason={exc.reason}", file=sys.stderr)
        sys.exit(1)
    except Exception:
        # Never let raw response bodies, curl config, or exception args reach the journal.
        print("BYOK_PROBE_FAILED step=verifier http=none reason=internal_error", file=sys.stderr)
        sys.exit(1)
