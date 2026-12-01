"""Serve the Epigenome Lens cache-only JSON API behind the loopback proxy."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import re
import select
import socket
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .artifacts import K562
from .live_byok import (ByokBusy, ByokClientDisconnected, ByokKeyRejected, ByokNoObservedTracks,
                        live_capabilities, make_live_provider, supports_variant)
from .query import DEFAULT_CACHE_DIR, QueryEngine, ReferenceUnavailable

QUERY_FIELDS = frozenset({"query", "chrom", "pos", "ref", "alt", "condition"})
MOCK_KEY = re.compile(r"synthetic-byok-[A-Za-z0-9_-]{8,80}")
LIVE_KEY = re.compile(r"[A-Za-z0-9_-]{16,512}")


class MockKeyRejected(Exception):
    """The injected mock refused the synthetic key."""


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _binds_ipv6(server) -> bool:
    """True when this process is listening on IPv6, so ``[::1]`` is a local Host."""
    family = getattr(server, "address_family", None)
    if family == socket.AF_INET6:
        return True
    host = server.server_address[0]
    return isinstance(host, str) and ":" in host


def _local_host_names(*, port: int, ipv6: bool) -> set[str]:
    names = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if port == 80:
        names.update({"127.0.0.1", "localhost"})
    if ipv6:
        names.add(f"[::1]:{port}")
        if port == 80:
            names.add("[::1]")
    return names


def _is_json_content_type(value: str | None) -> bool:
    if not value:
        return False
    return value.split(";", 1)[0].strip().lower() == "application/json"


def _peer_is_loopback(client_address) -> bool:
    """True only for a loopback TCP peer, including IPv4-mapped ``::ffff:127.0.0.0/8``.

    Host and Origin are chosen by the caller. On a non-loopback bind a remote
    client can send ``Host: 127.0.0.1:<port>`` and omit Origin. The peer address
    comes from ``accept`` and cannot be spoofed that way.
    """
    if not client_address:
        return False
    host = client_address[0]
    if not isinstance(host, str) or not host.strip():
        return False
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0].strip())
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped is not None and mapped.is_loopback


def _request_targets_this_server(host_header: str | None, origin_header: str | None, server) -> bool:
    """Accept only this process's loopback origin.

    Host must be ``127.0.0.1`` or ``localhost`` with the configured port
    (and ``[::1]`` when the server is bound to IPv6). A present Origin must be
    one of those same ``http://`` origins. A missing Origin is allowed:
    same-origin GET fetches and non-browser clients omit it. This blocks
    cross-site posts and DNS-rebinding reads, where Host/Origin are the
    attacker's name even though the TCP connection lands on loopback.
    """
    if not host_header or not str(host_header).strip():
        return False
    port = int(server.server_address[1])
    allowed_hosts = {name.lower() for name in _local_host_names(port=port, ipv6=_binds_ipv6(server))}
    if host_header.strip().lower() not in allowed_hosts:
        return False
    if origin_header is None:
        return True
    origin = origin_header.strip()
    if not origin:
        return False
    allowed_origins = {f"http://{name}".lower() for name in allowed_hosts}
    return origin.lower().rstrip("/") in allowed_origins


def make_handler(engine: QueryEngine, *, byok_mock: Callable[[dict, str], dict] | None = None,
                 live_provider: Callable[..., dict] | None = None, live_conditions=(K562,)):
    """Cache-only unless a synchronous provider is explicitly supplied."""
    if byok_mock is not None and live_provider is not None:
        raise ValueError("Choose either the mock or the live provider")
    byok_enabled = byok_mock is not None or live_provider is not None

    class Handler(BaseHTTPRequestHandler):
        def log_request(self, code="-", size="-") -> None:
            if byok_enabled:
                self.log_message("BYOK API: HTTP %s", code)
            else:
                super().log_request(code, size)

        def log_error(self, fmt, *args) -> None:
            if byok_enabled:
                self.log_message("BYOK API: request error")
            else:
                super().log_error(fmt, *args)

        def _enforce_local_client(self) -> bool:
            headers_ok = _request_targets_this_server(
                self.headers.get("Host"), self.headers.get("Origin"), self.server,
            )
            if _peer_is_loopback(self.client_address) and headers_ok:
                return True
            self._send_json(
                {
                    "status": "error",
                    "message": (
                        "Forbidden. The TCP peer must be loopback, and Host must be 127.0.0.1 or localhost"
                        " on this server's port ([::1] is also accepted when the server is bound to IPv6)."
                        " If an Origin header is sent, it must be that same local origin."
                    ),
                },
                HTTPStatus.FORBIDDEN,
            )
            return False

        def _enforce_json_content_type(self) -> bool:
            if _is_json_content_type(self.headers.get("Content-Type")):
                return True
            self._send_json(
                {"status": "error", "message": "Content-Type must be application/json."},
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            )
            return False

        def _send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
            self._write_json(_json_bytes(payload), status)

        def _write_json(self, body: bytes, status: int) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_internal_error(self, exc: Exception) -> None:
            # The BYOK log_error override drops exception text, which may contain a key.
            self.log_error("Unexpected %s failure (%s): %s", self.command, type(exc).__name__, exc)
            self._send_json(
                {"status": "error", "message": "Request failed."},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )

        def _send_reference_unavailable(self, exc: ReferenceUnavailable) -> None:
            self.log_error("%s", exc)
            self._send_json(
                {"status": "error", "message": "Reference data is unavailable."},
                HTTPStatus.SERVICE_UNAVAILABLE,
            )

        def _client_disconnected(self) -> bool:
            # Plain loopback HTTP behind the TLS proxy. The request body is fully read.
            try:
                if not select.select([self.connection], [], [], 0)[0]:
                    return False
                flags = socket.MSG_PEEK | getattr(socket, "MSG_DONTWAIT", 0)
                return not self.connection.recv(1, flags)
            except BlockingIOError:
                return False
            except OSError:
                return True

        def _send_query_result(self, result: dict, *, allow_live: bool = False) -> None:
            if result["status"] != "cache_miss":
                return self._send_json(result)
            supported = byok_mock is not None or (live_provider is not None and supports_variant(result["variant"], live_conditions))
            if not allow_live:
                if supported:
                    result = {**result, "live_available": True}
                    if live_provider is not None:
                        result["message"] = "No cached result. You can run a manual AG2 BYOK query."
                return self._send_json(result)
            if not byok_enabled:
                return self._send_json({"status": "error", "message": "This server is cache-only."},
                                       HTTPStatus.SERVICE_UNAVAILABLE)
            if not supported:
                return self._send_json({"status": "error", "message": "Live BYOK is unavailable for this query."},
                                       HTTPStatus.BAD_REQUEST)

            keys = self.headers.get_all("X-AlphaGenome-Key", [])
            key_format = MOCK_KEY if byok_mock is not None else LIVE_KEY
            if (len(keys) != 1 or not key_format.fullmatch(keys[0])
                    or (live_provider is not None and keys[0].startswith("synthetic-byok-"))):
                return self._send_json({"status": "error", "message": "A valid BYOK header is required."},
                                       HTTPStatus.UNAUTHORIZED)
            key = keys[0]
            try:
                if byok_mock is not None:
                    output = byok_mock(result["variant"], key)
                else:
                    output = live_provider(result, key, disconnected=self._client_disconnected)
                    if self._client_disconnected():
                        raise ByokClientDisconnected()
                if not isinstance(output, dict) or output.get("status") != "ok":
                    raise ValueError("Invalid provider response")
                encoded = _json_bytes({**output, "byok_mock": True} if byok_mock is not None else output)
                if key.encode("ascii") in encoded:
                    raise ValueError("Unsafe provider response")
            except ByokClientDisconnected:
                self.close_connection = True
                self.log_message("BYOK API: local client disconnected")
                return
            except (MockKeyRejected, ByokKeyRejected):
                return self._send_json({"status": "error", "message": "The BYOK key was rejected."},
                                       HTTPStatus.UNAUTHORIZED)
            except ByokNoObservedTracks:
                return self._send_json({"status": "error", "message": "No observed histone or ATAC tracks for this condition."},
                                       HTTPStatus.UNPROCESSABLE_ENTITY)
            except ByokBusy:
                return self._send_json({"status": "error", "message": "The BYOK service is busy or rate limited."},
                                       HTTPStatus.TOO_MANY_REQUESTS)
            except ReferenceUnavailable as exc:
                return self._send_reference_unavailable(exc)
            except TimeoutError:
                return self._send_json({"status": "error", "message": "The BYOK query timed out."},
                                       HTTPStatus.GATEWAY_TIMEOUT)
            except Exception:
                return self._send_json({"status": "error", "message": "The BYOK query failed."},
                                       HTTPStatus.BAD_GATEWAY)
            self._write_json(encoded, HTTPStatus.OK)

        def do_GET(self):
            if not self._enforce_local_client():
                return
            try:
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                if parsed.path == "/api/status":
                    status = engine.status_summary()
                    if byok_enabled:
                        status.update(live_available=True, live_mode="byok", live_manual_only=True)
                        if byok_mock is not None:
                            status["byok_mock"] = True
                        else:
                            status.update(live_capabilities(live_conditions))
                    return self._send_json(status)
                if parsed.path == "/api/suggest":
                    return self._send_json(engine.suggest(params.get("q", [""])[0]))
                if parsed.path == "/api/query":
                    fields = {k: params[k][0] for k in ("chrom", "pos", "ref", "alt", "condition") if k in params}
                    return self._send_query_result(engine.query_variant(query=params.get("q", [None])[0], **fields))
                self.send_error(HTTPStatus.NOT_FOUND)
            except ReferenceUnavailable as exc:
                self._send_reference_unavailable(exc)
            except ValueError as exc:
                self._send_json({"status": "error", "message": str(exc) if not byok_enabled else "Invalid request."},
                                HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_internal_error(exc)

        def do_POST(self):
            if not self._enforce_local_client() or not self._enforce_json_content_type():
                return
            try:
                parsed = urlparse(self.path)
                if parsed.path != "/api/query":
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) > 1:
                    raise ValueError("Duplicate Content-Length header")
                length = int(lengths[0]) if lengths else 0
                if length < 0:
                    raise ValueError("Invalid Content-Length")
                if length > 65_536:
                    return self._send_json({"status": "error", "message": "Request body too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object")
                allow_live = body.get("allow_live", False)
                if type(allow_live) is not bool:
                    raise ValueError("allow_live must be boolean")
                if byok_enabled and allow_live and (
                        body.get("async_mode") is not False or parsed.query
                        or body.keys() - (QUERY_FIELDS | {"allow_live", "async_mode"})):
                    raise ValueError("Expected a synchronous POST with the key only in the header")
                fields = {k: body[k] for k in QUERY_FIELDS if k in body}
                # Look up the cache on every request before using any key.
                self._send_query_result(engine.query_variant(**fields), allow_live=allow_live)
            except ReferenceUnavailable as exc:
                self._send_reference_unavailable(exc)
            except ValueError as exc:
                self._send_json({"status": "error", "message": str(exc) if not byok_enabled else "Invalid request."},
                                HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_internal_error(exc)

    return Handler


def make_http_server(host: str, port: int, handler) -> ThreadingHTTPServer:
    """Bind IPv6 literals using an IPv6 socket; other hosts use IPv4."""
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        parsed = None
    if parsed is not None and parsed.version == 6:
        class _IPv6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        return _IPv6Server((host, port), handler)
    return ThreadingHTTPServer((host, port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--enable-byok", action="store_true", help="Enable manual AG2 BYOK on isolated staging only.")
    parser.add_argument("--byok-read-memo", type=Path, help="Read an approved legacy AG2 RPC memo root; never write to it.")
    args = parser.parse_args()
    if args.byok_read_memo is not None and not args.enable_byok:
        parser.error("--byok-read-memo requires --enable-byok")
    engine = QueryEngine(cache_dir=args.cache_dir)
    provider = None
    if args.enable_byok:
        if args.host not in {"127.0.0.1", "::1"}:
            parser.error("BYOK must listen on a loopback address")
        if not engine.fasta_path.is_file() or not engine.fasta_path.with_suffix(engine.fasta_path.suffix + ".fai").is_file():
            parser.error("BYOK requires the GRCh38 FASTA and its index")
        if args.byok_read_memo is not None:
            memo_dir = args.byok_read_memo / "ag2"
            if not memo_dir.is_dir() or memo_dir.is_symlink():
                parser.error("BYOK requires an existing AG2 memo directory")
        try:
            provider = make_live_provider(engine.fasta_path, memo_root=args.byok_read_memo)
        except Exception:
            parser.error("Could not load the optional, pinned AlphaGenome BYOK SDK")
    with make_http_server(args.host, args.port, make_handler(engine, live_provider=provider)) as server:
        mode = "manual BYOK staging" if provider is not None else "cache-only"
        print(f"Serving {mode} API on {server.server_address} (cohort={len(engine.by_key):,})", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
