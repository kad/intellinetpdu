"""Command line interface, run against the fake PDU."""

import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import PASSWORD, USERNAME, WRONG_PASSWORD

from intellinetpdu.cli import main, read_env_file


@pytest.fixture(autouse=True)
def environment(fake_pdu, monkeypatch, tmp_path):
    # Away from the checkout, so a developer's own .env can never point tests at a real PDU.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
    monkeypatch.setenv("INTELLINETPDU_USERNAME", USERNAME)
    monkeypatch.setenv("INTELLINETPDU_PASSWORD", PASSWORD)


def test_sensors(capsys):
    assert main(["sensors"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Current:      0.9 A",
        "Temperature:  36 °C",
        "Humidity:     17 %",
        "Alarm:        normal",
    ]


def test_missing_sensor_value(fake_pdu, capsys):
    page = fake_pdu.pages["status.xml"]
    fake_pdu.pages["status.xml"] = page.replace(b"<humBan>17</humBan>", b"<humBan></humBan>")
    assert main(["sensors"]) == 0
    assert "Humidity:     n/a" in capsys.readouterr().out


def test_outlets_lists_all(capsys):
    assert main(["outlets"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 9
    assert lines[0].split() == ["#", "State", "Name"]
    assert lines[4].split() == ["4", "off", "Steckdose4"]


def test_outlets_shows_only_those_asked_for(capsys):
    assert main(["outlets", "8", "1"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines[1:]] == ["1", "8"]


@pytest.mark.parametrize(("command", "op"), [("on", "0"), ("off", "1"), ("cycle", "2")])
def test_switching(fake_pdu, capsys, command, op):
    assert main([command, "4", "8"]) == 0
    (request,) = fake_pdu.requests
    query = parse_qs(urlsplit(request).query)
    assert query == {"outlet3": ["1"], "outlet7": ["1"], "op": [op], "submit": ["Anwenden"]}
    assert capsys.readouterr().out == f"Sent '{command}' for outlet(s) 4, 8.\n"


@pytest.mark.parametrize(
    "argv",
    [["off"], ["off", "0"], ["off", "9"], ["off", "one"], ["off", "1", "9"], ["outlets", "9"], []],
)
def test_bad_arguments_send_nothing(fake_pdu, argv):
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    assert fake_pdu.requests == []


@pytest.mark.parametrize(
    "variable", ["INTELLINETPDU_URL", "INTELLINETPDU_USERNAME", "INTELLINETPDU_PASSWORD"]
)
def test_missing_environment_variable_is_named(fake_pdu, monkeypatch, capsys, variable):
    monkeypatch.delenv(variable)
    with pytest.raises(SystemExit) as exit_info:
        main(["outlets"])
    assert exit_info.value.code == 2
    assert variable in capsys.readouterr().err
    assert fake_pdu.requests == []


def test_url_option_overrides_environment(fake_pdu, monkeypatch):
    monkeypatch.setenv("INTELLINETPDU_URL", "http://127.0.0.1:1")
    assert main(["--url", fake_pdu.url, "sensors"]) == 0


def test_device_error_is_reported_without_traceback(monkeypatch, capsys):
    monkeypatch.setenv("INTELLINETPDU_PASSWORD", WRONG_PASSWORD)
    assert main(["outlets"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("intellinetpdu: error: ")
    assert WRONG_PASSWORD not in captured.err


def test_runs_as_a_module():
    result = subprocess.run(
        [sys.executable, "-m", "intellinetpdu", "sensors"], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "Temperature:  36 °C" in result.stdout


@pytest.fixture
def no_environment(monkeypatch):
    for variable in ("INTELLINETPDU_URL", "INTELLINETPDU_USERNAME", "INTELLINETPDU_PASSWORD"):
        monkeypatch.delenv(variable)


def write_env(tmp_path, text):
    path = tmp_path / "test.env"
    path.write_text(text)
    return str(path)


def test_env_file_supplies_settings(fake_pdu, no_environment, tmp_path, capsys):
    path = write_env(
        tmp_path,
        f"""# a testing setup

INTELLINETPDU_URL={fake_pdu.url}
export INTELLINETPDU_USERNAME="{USERNAME}"
INTELLINETPDU_PASSWORD = '{PASSWORD}'
""",
    )
    assert main(["--env-file", path, "outlets"]) == 0
    assert "Steckdose1" in capsys.readouterr().out


def test_env_file_overrides_environment(fake_pdu, monkeypatch, tmp_path):
    # Naming a test setup must never fall through to whatever device is exported in the shell.
    monkeypatch.setenv("INTELLINETPDU_URL", "http://127.0.0.1:1")
    path = write_env(tmp_path, f"INTELLINETPDU_URL={fake_pdu.url}\n")
    assert main(["--env-file", path, "off", "4"]) == 0
    assert len(fake_pdu.requests) == 1


def test_url_option_overrides_env_file(fake_pdu, tmp_path):
    path = write_env(tmp_path, "INTELLINETPDU_URL=http://127.0.0.1:1\n")
    assert main(["--env-file", path, "--url", fake_pdu.url, "sensors"]) == 0


def test_env_file_in_current_directory_is_read(fake_pdu, no_environment, tmp_path, capsys):
    (tmp_path / ".env").write_text(
        f"INTELLINETPDU_URL={fake_pdu.url}\n"
        f"INTELLINETPDU_USERNAME={USERNAME}\n"
        f"INTELLINETPDU_PASSWORD={PASSWORD}\n"
    )
    assert main(["outlets"]) == 0
    assert "Steckdose1" in capsys.readouterr().out


def test_default_env_file_overrides_environment(fake_pdu, monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLINETPDU_URL", "http://127.0.0.1:1")
    (tmp_path / ".env").write_text(f"INTELLINETPDU_URL={fake_pdu.url}\n")
    assert main(["off", "4"]) == 0
    assert len(fake_pdu.requests) == 1


def test_named_env_file_replaces_the_default(fake_pdu, tmp_path):
    (tmp_path / ".env").write_text("INTELLINETPDU_URL=http://127.0.0.1:1\n")
    path = write_env(tmp_path, f"INTELLINETPDU_URL={fake_pdu.url}\n")
    assert main(["--env-file", path, "sensors"]) == 0


def test_directory_named_env_is_ignored(tmp_path):
    (tmp_path / ".env").mkdir()  # some people keep a virtualenv there
    assert main(["sensors"]) == 0


def test_broken_default_env_file_sends_nothing(fake_pdu, tmp_path, capsys):
    (tmp_path / ".env").write_text("INTELLINETPDU_URL\n")
    with pytest.raises(SystemExit) as exit_info:
        main(["off", "4"])
    assert exit_info.value.code == 2
    assert "env file .env" in capsys.readouterr().err
    assert fake_pdu.requests == []


@pytest.mark.parametrize("content", [None, "INTELLINETPDU_URL\n"])
def test_unusable_env_file_sends_nothing(fake_pdu, tmp_path, capsys, content):
    path = str(tmp_path / "missing.env") if content is None else write_env(tmp_path, content)
    with pytest.raises(SystemExit) as exit_info:
        main(["--env-file", path, "off", "4"])
    assert exit_info.value.code == 2
    assert "env file" in capsys.readouterr().err
    assert fake_pdu.requests == []


def test_example_env_file_has_every_setting():
    example = Path(__file__).parent.parent / ".env.example"
    assert set(read_env_file(str(example))) == {
        "INTELLINETPDU_URL",
        "INTELLINETPDU_USERNAME",
        "INTELLINETPDU_PASSWORD",
    }


def test_status_shows_readings_and_outlet_states(capsys):
    assert main(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Current:      0.9 A",
        "Temperature:  36 °C",
        "Humidity:     17 %",
        "Alarm:        normal",
        "",
        "#  State",
        "1  on",
        "2  on",
        "3  on",
        "4  off",
        "5  on",
        "6  on",
        "7  on",
        "8  off",
    ]


@pytest.mark.parametrize("command", ["status", "sensors"])
def test_reading_status_needs_only_the_url(fake_pdu, monkeypatch, command):
    monkeypatch.delenv("INTELLINETPDU_USERNAME")
    monkeypatch.delenv("INTELLINETPDU_PASSWORD")
    assert main([command]) == 0
    assert fake_pdu.requests == ["/status.xml"]
