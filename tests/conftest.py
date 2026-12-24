"""A fake PDU: a local HTTP server that serves pages captured from the real device."""

import base64
import contextlib
import gzip
import html
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
# Generated in memory for each test run; only the fake PDU accepts them.
USERNAME = f"user-{secrets.token_hex(4)}"
PASSWORD = secrets.token_hex(8)
WRONG_PASSWORD = f"wrong-{secrets.token_hex(8)}"
AUTH = "Basic " + base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path_factory):
    """A developer's proxy, OTLP or PDU settings, or own config file, must not leak in."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    for name in list(os.environ):
        if name.startswith(("OTEL_", "INTELLINETPDU_")):
            monkeypatch.delenv(name)


@contextlib.contextmanager
def serving(server):
    """Run an HTTP server on a background thread for the duration of the block."""
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.fixture
def netrc_for_localhost(tmp_path, monkeypatch):
    path = tmp_path / "netrc"
    login, password = secrets.token_hex(4), secrets.token_hex(8)
    path.write_text(f"machine 127.0.0.1 login {login} password {password}\n")
    path.chmod(0o600)
    monkeypatch.setenv("NETRC", str(path))


@pytest.fixture
def cli_environment(fake_pdu, monkeypatch, tmp_path):
    """Point the CLI at the fake PDU, away from any developer's own .env."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
    monkeypatch.setenv("INTELLINETPDU_USERNAME", USERNAME)
    monkeypatch.setenv("INTELLINETPDU_PASSWORD", PASSWORD)


class FakePDU:
    def __init__(self):
        self.requests: list[str] = []
        self.auth_headers: list[str | None] = []
        self.pages = {path.name: path.read_bytes() for path in FIXTURES.iterdir()}
        self.pages["control_outlet.htm"] = b"<html></html>"
        self.status_code = 200
        self.posts: list[tuple[str, dict[str, str]]] = []
        self.post_status_code = 200
        self.ignore_posts = False
        self.delay: float = 0
        self.protect_status = False  # firmware that wants a password for status.xml
        self.url = ""

    def apply(self, page, fields):
        """Store submitted form values in the page, as the device does."""
        text = self.pages[page].decode("gbk")
        for name, value in fields.items():
            pattern = rf'(name="{name}"[^>]*?value=")[^"]*'
            # A backslash in a replacement string would be an escape, so double it.
            replacement = r"\g<1>" + html.escape(value).replace("\\", r"\\")
            text = re.sub(pattern, replacement, text)
        self.pages[page] = text.encode("gbk")


@pytest.fixture
def fake_pdu():
    fake = FakePDU()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            fake.requests.append(self.path)
            fake.auth_headers.append(self.headers.get("Authorization"))
            time.sleep(fake.delay)
            page = urlsplit(self.path).path.lstrip("/")
            # Like the real device, status.xml is readable without a password.
            # A wrong password is rejected everywhere, as strict HTTP stacks do.
            given = self.headers.get("Authorization")
            is_open = page == "status.xml" and not fake.protect_status
            if given != AUTH and (given is not None or not is_open):
                return self._reply(401, b"401 Unauthorized: Password required")
            body = fake.pages.get(page)
            if body is None:
                return self._reply(404, b"not found")
            self._reply(fake.status_code, body)

        def do_POST(self):
            page = urlsplit(self.path).path.lstrip("/")
            body = self.rfile.read(int(self.headers["Content-Length"])).decode("ascii")
            if self.headers.get("Authorization") != AUTH:
                return self._reply(401, b"401 Unauthorized: Password required")
            pairs = parse_qs(body, keep_blank_values=True, encoding="gbk")
            fields = {name: values[0] for name, values in pairs.items()}
            fake.posts.append((page, fields))
            if not fake.ignore_posts:
                fake.apply(page, fields)
            self._reply(fake.post_status_code, b"<html></html>")

        def _reply(self, code, body):
            body = gzip.compress(body)
            self.send_response(code)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handle_error = lambda *args: None  # a client that gave up is not a test failure
    fake.url = f"http://127.0.0.1:{server.server_port}"
    with serving(server):
        yield fake


class FakeCollector:
    """Records what an OTLP/HTTP receiver would be sent."""

    def __init__(self):
        self.requests: list[tuple[str, dict[str, str], dict]] = []
        self.status_code = 200
        self.response: dict = {}
        self.delay: float = 0
        self.url = ""


@pytest.fixture
def fake_collector():
    fake = FakeCollector()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            headers = {key.lower(): value for key, value in self.headers.items()}
            fake.requests.append((self.path, headers, json.loads(body)))
            time.sleep(fake.delay)
            reply = json.dumps(fake.response).encode()
            self.send_response(fake.status_code)
            if 300 <= fake.status_code < 400:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handle_error = lambda *args: None  # a client that timed out has gone away
    fake.url = f"http://127.0.0.1:{server.server_port}"
    with serving(server):
        yield fake
