"""OTLP/HTTP JSON, sent to a fake collector."""

import logging
import secrets
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import serving

from intellinetpdu.export.config import OtlpSettings
from intellinetpdu.export.metrics import Point
from intellinetpdu.export.otlp import PushError, _media_type, _secrets, encode, send

TOKEN = secrets.token_hex(16)
BODY = {"resourceMetrics": []}


def settings(url, timeout=5.0, headers=None):
    headers = {"Authorization": f"Bearer {TOKEN}"} if headers is None else headers
    return OtlpSettings(f"{url}/v1/metrics", headers, timeout, "intellinetpdu", {})


def test_encoding():
    attributes = (("hw.id", "a"),)
    points = [
        Point("count", "{state}", 1, attributes),
        Point("reading", "A", 0.5, attributes),
        Point("hw.status", "1", 1, (("hw.state", "ok"),), is_sum=True),
        Point("hw.status", "1", 0, (("hw.state", "failed"),), is_sum=True),
    ]
    resource = {"s": "x", "i": 80, "l": ["m"]}
    (resource_metrics,) = encode(resource, points, 20, 10)["resourceMetrics"]
    assert resource_metrics["resource"]["attributes"] == [
        {"key": "s", "value": {"stringValue": "x"}},
        {"key": "i", "value": {"intValue": "80"}},
        {"key": "l", "value": {"arrayValue": {"values": [{"stringValue": "m"}]}}},
    ]
    (scope,) = resource_metrics["scopeMetrics"]
    assert scope["scope"]["name"] == "intellinetpdu"
    count, reading, health = scope["metrics"]
    hw_id = [{"key": "hw.id", "value": {"stringValue": "a"}}]
    assert count == {
        "name": "count",
        "unit": "{state}",
        "gauge": {"dataPoints": [{"timeUnixNano": "20", "asInt": "1", "attributes": hw_id}]},
    }
    assert reading["gauge"]["dataPoints"][0]["asDouble"] == 0.5
    assert health["sum"]["aggregationTemporality"] == 2
    assert health["sum"]["isMonotonic"] is False
    assert [p["asInt"] for p in health["sum"]["dataPoints"]] == ["1", "0"]
    assert health["sum"]["dataPoints"][0]["startTimeUnixNano"] == "10"


def test_send_posts_json(fake_collector):
    send(settings(fake_collector.url), BODY)
    ((path, headers, body),) = fake_collector.requests
    assert (path, body) == ("/v1/metrics", BODY)
    assert headers["content-type"] == "application/json"
    assert headers["authorization"] == f"Bearer {TOKEN}"


def test_netrc_does_not_replace_the_token(fake_collector, netrc_for_localhost):
    send(settings(fake_collector.url), BODY)
    assert fake_collector.requests[0][1]["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("status_code", "response", "message"),
    [
        (401, {}, "HTTP 401"),
        (500, {}, "HTTP 500"),
        (302, {}, "HTTP 302"),
        (200, {"partialSuccess": {"rejectedDataPoints": "3"}}, "rejected 3 points"),
    ],
)
def test_refusals_raise(fake_collector, status_code, response, message):
    fake_collector.status_code, fake_collector.response = status_code, response
    with pytest.raises(PushError, match=message) as error:
        send(settings(fake_collector.url), BODY)
    assert TOKEN not in str(error.value)
    assert len(fake_collector.requests) == 1


@pytest.mark.parametrize("response", [{"partialSuccess": {}}, [1], {"partialSuccess": None}])
def test_other_replies_are_success(fake_collector, response):
    fake_collector.response = response
    send(settings(fake_collector.url), BODY)


@pytest.mark.parametrize(
    "broken",
    [
        lambda url: settings("http://127.0.0.1:1"),
        lambda url: settings(url, timeout=0.05),
        lambda url: settings(url, headers={"bad name\n": TOKEN}),
        lambda url: settings(url, headers={"Authorization": f"{TOKEN}\nx"}),
        lambda url: settings(url, headers={"x": f"{TOKEN}\u20ac"}),
    ],
)
def test_transport_failures_raise_without_secrets(fake_collector, broken):
    fake_collector.delay = 0.2
    with pytest.raises(PushError) as error:
        send(broken(fake_collector.url), BODY)
    assert TOKEN not in str(error.value)
    assert TOKEN not in error.value.detail
    assert error.value.__cause__ is None and error.value.__suppress_context__


def test_refused_connection_detail_names_the_cause():
    with pytest.raises(PushError) as error:
        send(settings("http://127.0.0.1:1"), BODY)
    assert str(error.value) == "ConnectionError"
    assert "ECONNREFUSED" in error.value.detail


def test_debug_log_shows_host_and_status_only(fake_collector, caplog):
    secret = f"{TOKEN}-in-a-path"
    with caplog.at_level(logging.DEBUG, logger="intellinetpdu"):
        send(settings(fake_collector.url), BODY)
        send(
            replace(settings(fake_collector.url), url=f"{fake_collector.url}/{secret}?k={secret}"),
            BODY,
        )
    assert "answered HTTP 200" in caplog.text
    assert "127.0.0.1" in caplog.text
    assert TOKEN not in caplog.text


def test_http_proxy_is_used(fake_collector, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", fake_collector.url)
    send(settings("http://collector.invalid:4318"), BODY)
    ((path, headers, _),) = fake_collector.requests
    assert path == "http://collector.invalid:4318/v1/metrics"
    assert headers["authorization"] == f"Bearer {TOKEN}"


def test_https_goes_through_a_connect_tunnel(monkeypatch):
    seen = []
    password = secrets.token_hex(8)

    class Proxy(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            seen.append((self.path, "Proxy-Authorization" in self.headers))
            self.send_error(502)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    monkeypatch.setenv("HTTPS_PROXY", f"http://user:{password}@127.0.0.1:{server.server_port}")
    with serving(server), pytest.raises(PushError) as error:
        send(settings("https://collector.invalid:4318"), BODY)
    assert seen == [("collector.invalid:4318", True)]
    assert password not in str(error.value)


def test_no_proxy_is_respected(fake_collector, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    send(settings(fake_collector.url), BODY)
    assert len(fake_collector.requests) == 1


def test_debug_log_describes_the_reply_without_repeating_it(fake_collector, caplog):
    fake_collector.response = {"partialSuccess": {"errorMessage": "echo"}, "note": "\x1b[31m"}
    with caplog.at_level(logging.DEBUG, logger="intellinetpdu"):
        send(settings(fake_collector.url), BODY)
    assert "push reply: none, " in caplog.text  # the fake sends no Content-Type
    assert "partialSuccess: rejected not given, message yes" in caplog.text
    assert "echo" not in caplog.text and "x1b" not in caplog.text


def test_warning_in_an_accepted_reply_is_logged(fake_collector, caplog):
    fake_collector.response = {
        "partialSuccess": {"rejectedDataPoints": 0, "errorMessage": "too old"}
    }
    with caplog.at_level(logging.WARNING, logger="intellinetpdu"):
        send(settings(fake_collector.url), BODY)
    assert "accepted the push with a warning: too old" in caplog.text


def warning_text(caplog):
    (message,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    return message.partition(": ")[2]


@pytest.mark.parametrize("secret", [TOKEN, "zq7", "Bearer", "a"])
@pytest.mark.parametrize("echoed", ["{s}", "echo: Bearer {s}", "x" * 295 + "{s}", "{s}" * 3])
def test_warning_never_repeats_a_header_secret(fake_collector, caplog, secret, echoed):
    headers = {"X": secret} if secret == "Bearer" else {"Authorization": f"Bearer {secret}"}
    fake_collector.response = {
        "partialSuccess": {"rejectedDataPoints": 0, "errorMessage": echoed.format(s=secret)}
    }
    with caplog.at_level(logging.DEBUG, logger="intellinetpdu"):
        send(settings(fake_collector.url, headers=headers), BODY)
    # Only the padding, the word "echo" and the mask may be left.
    assert warning_text(caplog).replace("x", "").replace("echo:", "").replace("*", "").strip() == ""


@pytest.mark.parametrize(
    ("suffix", "secrets"),
    [
        ("/tenant-s3cret/v1/metrics", ["tenant-s3cret"]),
        ("/v1/metrics?key=q%20p&other=z9", ["q p", "q%20p", "z9"]),
    ],
)
def test_warning_never_repeats_a_url_secret(fake_collector, caplog, suffix, secrets):
    url = fake_collector.url + suffix
    fake_collector.response = {
        "partialSuccess": {"rejectedDataPoints": 0, "errorMessage": " | ".join(secrets)}
    }
    with caplog.at_level(logging.WARNING, logger="intellinetpdu"):
        send(replace(settings(fake_collector.url), url=url), BODY)
    assert warning_text(caplog).replace("*", "").replace("|", "").strip() == ""


def test_userinfo_is_redacted_too():
    secrets = _secrets(
        replace(settings("http://u:p%40ss@host"), url="http://u:p%40ss@host/v1/metrics")
    )
    assert {"u", "p%40ss", "p@ss"} <= set(secrets)


@pytest.mark.parametrize(
    ("header", "shown"),
    [
        ("application/json; charset=utf-8", "application/json"),
        ("APPLICATION/JSON", "application/json"),
        (f"Bearer {TOKEN}", "other"),
        (f"text/{TOKEN}", "other"),
        ("", "none"),
    ],
)
def test_content_type_is_only_repeated_if_known(header, shown):
    assert _media_type(header) == shown
