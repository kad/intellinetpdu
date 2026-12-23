"""/metrics, /health and continuous mode."""

import contextlib
import signal
import socket
import subprocess
import sys
import time

import pytest
import requests
from conftest import PASSWORD, USERNAME, serving, wait_for

from intellinetpdu.cli import main
from intellinetpdu.export.config import Target
from intellinetpdu.export.poller import Poller
from intellinetpdu.export.server import make_server, parse_listen


@pytest.fixture
def serve():
    with contextlib.ExitStack() as servers:

        def start(*pollers):
            server = servers.enter_context(serving(make_server("127.0.0.1", 0, list(pollers))))
            return f"http://127.0.0.1:{server.server_port}"

        yield start


def poller(url, name="rack1", password=None, clock=time.monotonic):
    target = Target(name, url, USERNAME if password else None, password)
    return Poller(target, None, 30, clock=clock)


def test_metrics_503_before_first_poll(fake_pdu, serve):
    assert requests.get(serve(poller(fake_pdu.url)) + "/metrics").status_code == 503


def test_metrics_after_poll(fake_pdu, serve):
    one, two = poller(fake_pdu.url), poller(fake_pdu.url, "rack2")
    url = serve(one, two)
    one.poll_once()
    response = requests.get(url + "/metrics")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert 'intellinetpdu_up{hw_id="rack1"} 1' in response.text
    assert "rack2" not in response.text  # not polled yet


def test_scrape_does_not_touch_the_pdu(fake_pdu, serve):
    one = poller(fake_pdu.url)
    url = serve(one)
    one.poll_once()
    for _ in range(3):
        requests.get(url + "/metrics")
        requests.get(url + "/health")
    assert fake_pdu.requests == ["/status.xml"]


def test_health_ok_with_pdu_down(serve):
    one = poller("http://127.0.0.1:1", password=PASSWORD)
    url = serve(one)
    one.poll_once()
    response = requests.get(url + "/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "pdus": {
            "rack1": {
                "read_ok": False,
                "push_ok": None,
                "read_error": "PDUConnectionError",
                "push_error": None,
            }
        },
    }
    for secret in ("127.0.0.1", PASSWORD, USERNAME):
        assert secret not in response.text


def test_health_503_when_stalled(fake_pdu, serve):
    old = poller(fake_pdu.url, clock=lambda: time.monotonic() - 1000)
    response = requests.get(serve(poller(fake_pdu.url, "rack2"), old) + "/health")
    assert (response.status_code, response.json()["status"]) == (503, "stalled")


def test_404_405_head(fake_pdu, serve):
    url = serve(poller(fake_pdu.url))
    assert requests.get(url + "/").status_code == 404
    assert requests.get(url + "/metrics/x").status_code == 404
    for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
        response = requests.request(method, url + "/health")
        assert (response.status_code, response.headers["Allow"]) == (405, "GET, HEAD")
    head = requests.head(url + "/health")
    assert (head.status_code, head.content) == (200, b"")
    assert requests.get(url + "/health?verbose=1").status_code == 200


@pytest.mark.parametrize(
    ("text", "expected"),
    [("127.0.0.1:16368", ("127.0.0.1", 16368)), ("[::1]:0", ("::1", 0))],
)
def test_listen_parsing(text, expected):
    assert parse_listen(text) == expected


@pytest.mark.parametrize(
    "text", ["16368", ":16368", "host", "host:x", "host:70000", "::1:80", "[]:1"]
)
def test_bad_listen_values(text):
    with pytest.raises(ValueError):
        parse_listen(text)


def test_ipv6_listen(fake_pdu):
    server = make_server("::1", 0, [poller(fake_pdu.url)])
    assert server.server_address[0] == "::1"
    server.server_close()


def test_port_in_use_and_bad_value_exit_2(fake_pdu, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
    with socket.create_server(("127.0.0.1", 0)) as taken:
        for value in (f"127.0.0.1:{taken.getsockname()[1]}", "nonsense"):
            with pytest.raises(SystemExit) as exit_info:
                main(["export", "--listen", value])
            assert exit_info.value.code == 2
    assert "cannot listen" in capsys.readouterr().err
    assert fake_pdu.requests == []


@pytest.fixture
def exporter(fake_pdu, monkeypatch, tmp_path):
    processes = []

    def start():
        monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
        process = subprocess.Popen(
            [sys.executable, "-m", "intellinetpdu", "export", "--listen", "127.0.0.1:0"],
            stderr=subprocess.PIPE,
            text=True,
            cwd=tmp_path,
        )
        processes.append(process)
        line = process.stderr.readline()
        assert "listening on 127.0.0.1:" in line, line
        return process, "http://" + line.split("listening on ")[1].strip()

    yield start
    for process in processes:
        process.kill()
        process.wait()
        process.stderr.close()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_signals_exit_zero(exporter, signum):
    process, url = exporter()
    wait_for(lambda: requests.get(url + "/metrics").status_code == 200)
    process.send_signal(signum)
    assert process.wait(timeout=5) == 0


def test_sigterm_with_hanging_pdu(exporter, fake_pdu):
    fake_pdu.delay = 30
    process, _ = exporter()
    wait_for(lambda: fake_pdu.requests)
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=5) == 0
