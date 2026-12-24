"""The `export` command, run against the fake PDU and collector."""

import os
import secrets
import signal
import threading
from typing import ClassVar

import pytest
from conftest import PASSWORD, USERNAME

from intellinetpdu.cli import main


@pytest.fixture(autouse=True)
def environment(fake_pdu, fake_collector, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", fake_collector.url)


def usage_error(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    return capsys.readouterr().err


def write_config(tmp_path, *urls):
    path = tmp_path / "pdus.toml"
    path.write_text(
        "".join(f'[[pdu]]\nname = "rack{n}"\nurl = "{url}"\n' for n, url in enumerate(urls, 1))
    )
    return str(path)


def test_once_success(fake_collector):
    assert main(["export", "--once"]) == 0
    assert len(fake_collector.requests) == 1


def test_once_read_failure(fake_pdu, fake_collector, capsys):
    fake_pdu.status_code = 500
    assert main(["export", "--once"]) == 1
    assert len(fake_collector.requests) == 1
    assert "intellinetpdu: warning:" in capsys.readouterr().err


def test_once_push_failure(fake_collector, capsys):
    fake_collector.status_code = 500
    assert main(["export", "--once"]) == 1
    assert "pushing failed: HTTP 500" in capsys.readouterr().err


def test_device_credentials_add_identity(fake_collector, monkeypatch):
    monkeypatch.setenv("INTELLINETPDU_USERNAME", USERNAME)
    monkeypatch.setenv("INTELLINETPDU_PASSWORD", PASSWORD)
    assert main(["export", "--once"]) == 0
    attributes = fake_collector.requests[0][2]["resourceMetrics"][0]["resource"]["attributes"]
    assert "host.mac" in [a["key"] for a in attributes]


@pytest.mark.parametrize(
    "extra",
    [
        ["--once", "--listen", "127.0.0.1:0"],
        ["--once", "--interval", "30"],
        ["--interval", "4"],
        ["--interval", "nan"],
        ["--once", "--config", "absent.toml"],
    ],
)
def test_usage_errors(fake_pdu, fake_collector, capsys, extra):
    usage_error(["export", *extra], capsys)
    assert fake_pdu.requests == [] and fake_collector.requests == []


@pytest.mark.parametrize("argv", [["export"], ["export", "--once"]])
def test_nothing_to_do(fake_pdu, monkeypatch, capsys, argv):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in usage_error(argv, capsys)
    assert fake_pdu.requests == []


def test_missing_url(monkeypatch, capsys):
    monkeypatch.delenv("INTELLINETPDU_URL")
    assert "INTELLINETPDU_URL" in usage_error(["export", "--once"], capsys)


def test_config_with_url_option(fake_pdu, tmp_path, capsys):
    path = write_config(tmp_path, fake_pdu.url)
    usage_error(["--url", fake_pdu.url, "export", "--once", "--config", path], capsys)
    assert fake_pdu.requests == []


def test_bad_token_file(fake_pdu, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("INTELLINETPDU_OTLP_TOKEN_FILE", str(tmp_path / "absent"))
    assert "token file" in usage_error(["export", "--once"], capsys)
    assert fake_pdu.requests == []


def test_config_ignores_url_from_environment(fake_pdu, monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLINETPDU_URL", "http://127.0.0.1:1")
    path = write_config(tmp_path, fake_pdu.url)
    assert main(["export", "--once", "--config", path]) == 0


def test_once_with_two_pdus_one_down(fake_pdu, fake_collector, tmp_path):
    path = write_config(tmp_path, "http://127.0.0.1:1", fake_pdu.url)
    assert main(["export", "--once", "--config", path]) == 1
    assert len(fake_collector.requests) == 2


def test_settings_from_env_file(fake_pdu, fake_collector, monkeypatch, tmp_path):
    monkeypatch.delenv("INTELLINETPDU_URL")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    token = secrets.token_hex(8)
    (tmp_path / "token").write_text(token)
    (tmp_path / ".env").write_text(
        f"INTELLINETPDU_URL={fake_pdu.url}\n"
        f"OTEL_EXPORTER_OTLP_ENDPOINT={fake_collector.url}\n"
        "INTELLINETPDU_OTLP_TOKEN_FILE=token\n"
    )
    assert main(["export", "--once"]) == 0
    assert fake_collector.requests[0][1]["authorization"] == f"Bearer {token}"


def test_default_output_has_no_debug_lines(capsys):
    assert main(["export", "--once"]) == 0
    assert capsys.readouterr().err == ""


def test_verbose_logs_reads_and_pushes(capsys):
    assert main(["export", "--once", "-v"]) == 0
    err = capsys.readouterr().err
    assert "intellinetpdu: debug:" in err
    assert "read status in" in err
    assert "answered HTTP 200" in err


def test_verbose_failure_shows_the_cause(fake_collector, monkeypatch, capsys):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    assert main(["export", "--once", "--verbose"]) == 1
    err = capsys.readouterr().err
    assert "pushing failed: ConnectionError" in err
    assert "ECONNREFUSED" in err


def test_log_level_from_settings(monkeypatch, capsys):
    monkeypatch.setenv("INTELLINETPDU_LOG_LEVEL", "DEBUG")
    assert main(["export", "--once"]) == 0
    assert "intellinetpdu: debug:" in capsys.readouterr().err


def test_bad_log_level(monkeypatch, capsys):
    monkeypatch.setenv("INTELLINETPDU_LOG_LEVEL", "loud")
    assert "INTELLINETPDU_LOG_LEVEL must be one of" in usage_error(["export", "--once"], capsys)


def test_once_refuses_more_pdus_than_it_can_poll_in_time(fake_pdu, tmp_path, capsys):
    config = write_config(tmp_path, *[fake_pdu.url] * 33)
    assert "--once handles at most 32 PDUs" in usage_error(
        ["export", "--once", "--config", config], capsys
    )
    assert fake_pdu.requests == []


def test_once_accepts_the_limit(fake_pdu, fake_collector, tmp_path):
    config = write_config(tmp_path, *[fake_pdu.url] * 32)
    assert main(["export", "--once", "--config", config]) == 0


class FakePublisher:
    instances: ClassVar[list] = []

    def __init__(self, settings, error=None):
        self.settings = settings
        self.error = error
        self.started = self.closed = False
        self.refusal = None
        self.statuses = []
        FakePublisher.instances.append(self)

    def start(self, wait=3.0):
        self.started = True
        return True

    def publish_status(self, name, status, identity):
        self.statuses.append(name)
        return self.error

    def publish_unavailable(self, name):
        return self.error

    def close(self, timeout=3.0):
        self.closed = True


@pytest.fixture
def fake_mqtt(monkeypatch):
    FakePublisher.instances = []
    monkeypatch.setattr("intellinetpdu.export.command.MqttPublisher", FakePublisher)
    return FakePublisher


def test_mqtt_alone_is_enough(monkeypatch, fake_mqtt):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    assert main(["export", "--once", "--mqtt", "mqtt://broker.lan"]) == 0
    (publisher,) = fake_mqtt.instances
    assert publisher.settings.host == "broker.lan"
    assert (publisher.started, publisher.closed) == (True, True)
    assert len(publisher.statuses) == 1


def test_mqtt_from_environment(monkeypatch, fake_mqtt):
    monkeypatch.setenv("INTELLINETPDU_MQTT_URL", "mqtt://env.lan")
    assert main(["export", "--once"]) == 0
    assert fake_mqtt.instances[0].settings.host == "env.lan"


def test_nothing_to_do_mentions_mqtt(monkeypatch, capsys):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    assert "--mqtt" in usage_error(["export", "--once"], capsys)


def test_once_fails_when_mqtt_publish_fails_and_still_closes(monkeypatch, fake_mqtt):
    monkeypatch.setattr(
        "intellinetpdu.export.command.MqttPublisher",
        lambda settings: FakePublisher(settings, error="not connected"),
    )
    assert main(["export", "--once", "--mqtt", "mqtt://broker.lan"]) == 1
    assert FakePublisher.instances[-1].closed is True


def test_bad_mqtt_url_is_a_usage_error_without_the_secret(capsys):
    secret = secrets.token_hex(8)
    error = usage_error(["export", "--once", "--mqtt", f"http://u:{secret}@broker"], capsys)
    assert "MQTT URL" in error and secret not in error


def test_continuous_mode_publishes_and_closes_on_sigterm(monkeypatch, fake_mqtt):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    threading.Timer(0.6, os.kill, (os.getpid(), signal.SIGTERM)).start()
    assert main(["export", "--mqtt", "mqtt://broker.lan"]) == 0
    (publisher,) = fake_mqtt.instances
    assert publisher.statuses and publisher.closed is True


def test_colliding_home_assistant_ids_are_a_usage_error(fake_pdu, tmp_path, capsys):
    path = tmp_path / "pdus.toml"
    path.write_text(
        f'[[pdu]]\nname = "rack.1"\nurl = "{fake_pdu.url}"\n'
        f'[[pdu]]\nname = "rack_1"\nurl = "{fake_pdu.url}"\n'
    )
    error = usage_error(["export", "--once", "--config", str(path), "--mqtt", "mqtt://b"], capsys)
    assert "rack.1" in error and "rack_1" in error
    assert fake_pdu.requests == []


def test_startup_warning_names_a_refusal(monkeypatch, fake_mqtt, capsys):
    def refused(self, wait=3.0):
        self.refusal = "Not authorized"
        return False

    monkeypatch.setattr(fake_mqtt, "start", refused)
    main(["export", "--once", "--mqtt", "mqtt://broker.lan"])
    err = capsys.readouterr().err
    assert "Not authorized" in err and "not reachable" not in err


def test_startup_warning_when_broker_is_silent(monkeypatch, fake_mqtt, capsys):
    monkeypatch.setattr(fake_mqtt, "start", lambda self, wait=3.0: False)
    main(["export", "--once", "--mqtt", "mqtt://broker.lan"])
    assert "not reachable" in capsys.readouterr().err
