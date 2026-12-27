"""The `export` command, run against the fake PDU and collector."""

import os
import secrets
import signal
import threading
from pathlib import Path
from typing import ClassVar

import pytest
from conftest import PASSWORD, USERNAME

from intellinetpdu.cli import main
from intellinetpdu.export import command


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

    def __init__(self, settings, error=None, commands=False):
        self.settings = settings
        self.commands = commands
        self.error = error
        self.started = self.closed = False
        self.refusal = None
        self.statuses = []
        self.listening = []
        FakePublisher.instances.append(self)

    def start(self, wait=3.0):
        self.started = True
        return True

    def listen(self, name, handler):
        self.listening.append(name)

    def publish_status(self, name, status, identity, features=None):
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
        lambda settings, **kwargs: FakePublisher(settings, error="not connected"),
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


# --- config file -------------------------------------------------------------------------


@pytest.fixture
def user_config(fake_pdu, fake_collector, monkeypatch):
    """Write the default config file; the environment then names neither PDU nor collector."""
    monkeypatch.delenv("INTELLINETPDU_URL")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")

    def write(text, mode=0o600):
        directory = Path(os.environ["HOME"]) / ".config" / "intellinetpdu"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "config.toml"
        path.write_text(text)
        path.chmod(mode)
        return str(path)

    return write


def pdu_table(fake_pdu):
    return f'[[pdu]]\nname = "lab"\nurl = "{fake_pdu.url}"\n'


def otlp_table(fake_collector):
    return f'[otlp]\nendpoint = "{fake_collector.url}"\n'


def test_a_bare_export_runs_from_the_default_config(fake_pdu, fake_collector, user_config):
    user_config(pdu_table(fake_pdu) + otlp_table(fake_collector))
    assert main(["export", "--once"]) == 0
    assert len(fake_collector.requests) == 1


def test_config_option_after_the_command_name(fake_pdu, fake_collector, tmp_path, user_config):
    path = tmp_path / "other.toml"
    path.write_text(pdu_table(fake_pdu) + otlp_table(fake_collector))
    assert main(["export", "--once", "-c", str(path)]) == 0
    assert main(["-c", str(path), "export", "--once"]) == 0


def test_once_ignores_listen_and_interval_from_the_file(fake_pdu, fake_collector, user_config):
    user_config(
        pdu_table(fake_pdu)
        + otlp_table(fake_collector)
        + '[export]\nlisten = "127.0.0.1:0"\ninterval = 60\n'
    )
    assert main(["export", "--once"]) == 0


def run_until_sigterm(argv, monkeypatch):
    created = []
    real = command.Poller
    monkeypatch.setattr(command, "Poller", lambda *a, **k: created.append(a[2]) or real(*a, **k))
    threading.Timer(0.6, os.kill, (os.getpid(), signal.SIGTERM)).start()
    assert main(argv) == 0
    return created


def test_interval_and_listen_from_the_file_apply(
    fake_pdu, fake_collector, user_config, monkeypatch, capsys
):
    user_config(
        pdu_table(fake_pdu)
        + otlp_table(fake_collector)
        + '[export]\nlisten = "127.0.0.1:0"\ninterval = 60\n'
    )
    assert run_until_sigterm(["export"], monkeypatch) == [60.0]
    assert "listening on 127.0.0.1" in capsys.readouterr().err


def test_flags_beat_the_file(fake_pdu, fake_collector, user_config, monkeypatch):
    user_config(pdu_table(fake_pdu) + otlp_table(fake_collector) + "[export]\ninterval = 60\n")
    assert run_until_sigterm(["export", "-i", "7"], monkeypatch) == [7.0]


def test_mqtt_section_enables_publishing(fake_pdu, user_config, fake_mqtt):
    user_config(pdu_table(fake_pdu) + '[mqtt]\nurl = "mqtt://file.lan"\n')
    assert main(["export", "--once"]) == 0
    assert fake_mqtt.instances[0].settings.host == "file.lan"


def test_nothing_to_do_is_judged_after_merging(fake_pdu, user_config, capsys):
    user_config(pdu_table(fake_pdu))
    assert "nothing to do" in usage_error(["export", "--once"], capsys)


def test_no_pdu_anywhere(fake_collector, user_config, capsys):
    user_config(otlp_table(fake_collector))
    error = usage_error(["export", "--once"], capsys)
    assert "no PDU configured" in error and "INTELLINETPDU_URL" in error


def test_settings_only_config_with_an_environment_url(
    fake_pdu, fake_collector, user_config, monkeypatch
):
    monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
    user_config(otlp_table(fake_collector))
    assert main(["export", "--once"]) == 0
    assert len(fake_collector.requests) == 1


def test_explicit_settings_only_config_may_be_combined_with_url(
    fake_pdu, fake_collector, tmp_path, monkeypatch
):
    path = tmp_path / "settings.toml"
    path.write_text(otlp_table(fake_collector))
    assert main(["-u", fake_pdu.url, "-c", str(path), "export", "--once"]) == 0


def test_environment_url_beats_the_default_files_pdus(
    fake_pdu, fake_collector, user_config, monkeypatch
):
    monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
    user_config('[[pdu]]\nname = "down"\nurl = "http://127.0.0.1:1"\n' + otlp_table(fake_collector))
    assert main(["export", "--once"]) == 0


def test_loose_default_config_warns(fake_pdu, fake_collector, user_config, capsys):
    secret = secrets.token_hex(8)
    text = pdu_table(fake_pdu) + f'username = "u"\npassword = "{secret}"\n'
    user_config(text + otlp_table(fake_collector), mode=0o644)
    assert main(["export", "--once"]) == 0
    err = capsys.readouterr().err
    assert "chmod 600" in err and secret not in err


def test_mqtt_flag_drops_the_files_broker_credentials(fake_pdu, user_config, fake_mqtt):
    secret = secrets.token_hex(8)
    user_config(
        pdu_table(fake_pdu)
        + f'[mqtt]\nurl = "mqtt://file.lan"\nusername = "u"\npassword = "{secret}"\n',
    )
    assert main(["export", "--once", "--mqtt", "mqtt://flag.lan"]) == 0
    settings = fake_mqtt.instances[0].settings
    assert (settings.host, settings.username, settings.password) == ("flag.lan", None, None)


def control_table(fake_pdu, control="control = true\n"):
    credentials = 'username = "admin"\npassword = "secret"\n'
    return pdu_table(fake_pdu) + credentials + control + '[mqtt]\nurl = "mqtt://file.lan"\n'


def test_control_pdu_listens_for_commands(fake_pdu, user_config, fake_mqtt, monkeypatch):
    user_config(control_table(fake_pdu))
    run_until_sigterm(["export"], monkeypatch)
    assert fake_mqtt.instances[0].listening == ["lab"]
    assert fake_mqtt.instances[0].commands is True


@pytest.mark.parametrize(
    ("argv", "control"), [(["export", "--once"], "control = true\n"), (["export"], "")]
)
def test_once_and_uncontrolled_do_not_listen(
    fake_pdu, user_config, fake_mqtt, monkeypatch, argv, control
):
    user_config(control_table(fake_pdu, control))
    if "--once" in argv:
        main(argv)
    else:
        run_until_sigterm(argv, monkeypatch)
    assert fake_mqtt.instances[0].listening == []
    assert fake_mqtt.instances[0].commands is False
