"""The /metrics and /health endpoints. Requests only ever read the last snapshots."""

import json
import logging
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .metrics import prometheus_text
from .poller import Poller

log = logging.getLogger("intellinetpdu")

_PROMETHEUS_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def parse_listen(text: str) -> tuple[str, int]:
    """Split HOST:PORT or [IPv6]:PORT."""
    host, separator, port = text.rpartition(":")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    elif ":" in host:
        host = ""
    if not (separator and host and port.isdecimal() and int(port) <= 65535):
        raise ValueError(f"expected HOST:PORT or [IPv6]:PORT, not {text!r}")
    return host, int(port)


def _health(pollers: list[Poller]) -> tuple[int, dict]:
    now = time.monotonic()
    stalled = any(poller.stalled(now) for poller in pollers)
    pdus = {}
    for poller in pollers:
        snapshot = poller.snapshot
        pdus[poller.name] = {
            field: getattr(snapshot, field, None)
            for field in ("read_ok", "push_ok", "read_error", "push_error")
        }
    return (503 if stalled else 200), {"status": "stalled" if stalled else "ok", "pdus": pdus}


def _handler(pollers: list[Poller]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # an idle or slow client does not keep a thread forever

        def do_GET(self):
            path = self.path.partition("?")[0]
            if path == "/metrics":
                snapshots = [s for s in (poller.snapshot for poller in pollers) if s]
                if not snapshots:
                    return self._reply(503, "text/plain", "no reading yet\n")
                text = prometheus_text([(s.resource, s.points) for s in snapshots])
                return self._reply(200, _PROMETHEUS_TYPE, text)
            if path == "/health":
                status, body = _health(pollers)
                return self._reply(status, "application/json", json.dumps(body) + "\n")
            self._reply(404, "text/plain", "not found\n")

        do_HEAD = do_GET

        def _not_allowed(self):
            self._reply(405, "text/plain", "method not allowed\n", {"Allow": "GET, HEAD"})

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed

        def _reply(self, status, content_type, text, headers=None):
            body = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def version_string(self):
            return "intellinetpdu"  # do not advertise the Python version

        def log_message(self, format, *args):
            log.debug("http: " + format, *args)

    return Handler


class _Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        log.debug("http: a request from %s failed", client_address[0])


def make_server(host: str, port: int, pollers: list[Poller]) -> ThreadingHTTPServer:
    """Bind the server. Raises OSError if the address cannot be used."""
    family = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][0]
    server_class = type("Server", (_Server,), {"address_family": family})
    return server_class((host, port), _handler(pollers))
