"""A fake PDU: a local HTTP server that serves pages captured from the real device."""

import base64
import gzip
import html
import re
import secrets
import threading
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


class FakePDU:
    def __init__(self):
        self.requests: list[str] = []
        self.pages = {path.name: path.read_bytes() for path in FIXTURES.iterdir()}
        self.pages["control_outlet.htm"] = b"<html></html>"
        self.status_code = 200
        self.posts: list[tuple[str, dict[str, str]]] = []
        self.post_status_code = 200
        self.ignore_posts = False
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
            page = urlsplit(self.path).path.lstrip("/")
            # Like the real device, status.xml is readable without a password.
            if page != "status.xml" and self.headers.get("Authorization") != AUTH:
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
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"
    yield fake
    server.shutdown()
    server.server_close()
