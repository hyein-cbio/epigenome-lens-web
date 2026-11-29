"""Verify the production BYOK gate and cache fallback. Never send a provider key."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SITE = "epigenome-lens.cc"
ALIAS = "epigenome-lens-web.vercel.app"
CACHE = "cache.epigenome-lens.cc"
STATE = Path(os.environ.get("EPIGENOME_LENS_BYOK_STATE", Path.home() / ".local/state/epigenome-lens/byok"))


def addresses(host):
    query = urlencode({"name": host, "type": "A"})
    request = Request("https://dns.google/resolve?" + query, headers={"Accept": "application/dns-json"})
    with urlopen(request, timeout=6) as response:
        ips = [str(ipaddress.IPv4Address(row["data"])) for row in json.load(response).get("Answer", []) if row["type"] == 1]
    assert ips, "No IPv4 address from public DNS"
    return ips


def request(host, path, ip=None, *, code=None, data=None):
    with TemporaryDirectory() as root:
        head, body = Path(root) / "headers", Path(root) / "body"
        pinned = ["--resolve", f"{host}:443:{ip}"] if ip else []
        extra = ["-H", f"Origin: https://{host}", "-H", "Content-Type: application/json", "--data", json.dumps(data)] if data is not None else []
        # Supply the access code on stdin, not argv, and ignore user curl config to avoid tracing.
        config = f'header = "X-Lens-Canary-Access: {code}"\n' if code else ""
        status = int(subprocess.check_output([
            "curl", "--disable", "-sS", "--max-time", "7", *pinned, "-K", "-", *extra,
            "-D", str(head), "-o", str(body), "-w", "%{http_code}", f"https://{host}{path}",
        ], input=config, text=True))
        hdr, raw = head.read_text(), body.read_bytes()
        if code:
            assert code not in hdr and code.encode() not in raw, "Unexpected canary code echo"
        fields = {k.lower(): v.strip() for line in hdr.splitlines() if ":" in line for k, v in [line.split(":", 1)]}
        return status, fields, json.loads(raw)


def condition_profile(data, approved):
    if approved == {'EFO:0002067'}:
        return {'live_profile': 'ag2_k562'}
    actual = data.get('live_conditions')
    assert isinstance(actual, list) and len(actual) == len(approved) and set(actual) == approved, 'Worker condition list differs from the approved file'
    return {'live_profile': 'ag2_reference', 'live_conditions': actual}


def check(mode, flag, probe_post=False):
    config = STATE / 'control/LIVE_CONDITIONS'
    approved = set(config.read_text().splitlines()) if config.is_file() else {'EFO:0002067'}
    code = (STATE / "canary-code").read_text().strip()
    assert re.fullmatch(r"[a-f0-9]{64}", code)
    for i, ip in enumerate(addresses(SITE)):
        status, headers, data = request(SITE, "/api/byok/status?preflight=public", ip, code=code)
        assert status == 200 and type(data.get("public_flag")) is bool and "no-store" in headers.get("cache-control", ""), "Protected preflight failed"
        enabled = data["public_flag"]
        assert flag == "any" or enabled is (flag == "on"), "Unexpected public environment flag"
        profile = condition_profile(data, approved)
        assert data == {"preflight_ok": True, "live_available": mode == "ready", "public_flag": enabled, **profile}
        status, headers, public = request(SITE, "/api/byok/status", ip)
        assert status == 200 and "no-store" in headers.get("cache-control", "")
        expected = {"live_available": mode == "ready"}
        if mode == "ready":
            expected.update(live_mode="byok", live_manual_only=True, live_via_gateway=True, **profile)
        assert public == expected
        if probe_post and i == 0:
            status, _, _ = request(SITE, "/api/byok/live", ip, data={})
            assert status == (401 if enabled else 503), "Unexpected keyless live POST response"
        status, headers, cache_status = request(SITE, "/api/status", ip)
        assert status == 200 and headers.get("x-lens-cache-origin") == CACHE and cache_status["live_available"] is False
        print(f"{ip}: flag={'on' if enabled else 'off'}, public={mode}, cache separate")
    status, headers, graph = request(ALIAS, "/api/query", data={
        "query": "rs752281590", "allow_live": False, "async_mode": False,
    })
    assert status == 200 and headers.get("x-lens-cache-origin") == CACHE
    assert graph["cache"]["cache_hit"] and graph["cache"]["api_calls"] == 0
    assert graph["ag1"] and graph["ag2"]["tracks_bundle"]["tracks"]
    status, _, alias = request(ALIAS, "/api/byok/status")
    assert status == 200 and alias == {"live_available": False}
    print("Legacy alias remains cache-only; AG1/AG2 graph verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["closed", "ready"])
    parser.add_argument("--flag", choices=["on", "off", "any"], default="any")
    parser.add_argument("--probe-post", action="store_true")
    args = parser.parse_args()
    check(args.mode, args.flag, args.probe_post)
