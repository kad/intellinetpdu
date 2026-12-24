"""Command line interface, run against the fake PDU."""

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import PASSWORD, USERNAME, WRONG_PASSWORD

from intellinetpdu.cli import main, read_env_file

pytestmark = pytest.mark.usefixtures("cli_environment")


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


# --- config file -------------------------------------------------------------------------


@pytest.fixture
def config_file(fake_pdu, tmp_path):
    """Two configured PDUs: `down` cannot be reached, `lab` is the fake PDU."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[[pdu]]\nname = "down"\nurl = "http://127.0.0.1:1"\n\n'
        f'[[pdu]]\nname = "lab"\nurl = "{fake_pdu.url}"\n'
        f'username = "{USERNAME}"\npassword = "{PASSWORD}"\n'
    )
    path.chmod(0o600)
    return str(path)


def usage_error(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    return capsys.readouterr().err


@pytest.fixture
def no_environment_pdu(cli_environment, monkeypatch):
    for name in ("URL", "USERNAME", "PASSWORD"):
        monkeypatch.delenv(f"INTELLINETPDU_{name}")


@pytest.mark.usefixtures("no_environment_pdu")
def test_pdu_flag_selects_a_configured_pdu(fake_pdu, config_file, capsys):
    assert main(["-c", config_file, "-p", "lab", "on", "4"]) == 0
    assert len(fake_pdu.requests) == 1
    assert capsys.readouterr().out == "Sent 'on' for outlet(s) 4.\n"


@pytest.mark.usefixtures("no_environment_pdu")
def test_long_flags_and_default_file_location(fake_pdu, config_file, capsys):
    home = Path(os.environ["HOME"]) / ".config" / "intellinetpdu"
    home.mkdir(parents=True)
    (home / "config.toml").write_text(Path(config_file).read_text())
    (home / "config.toml").chmod(0o600)
    assert main(["--pdu", "lab", "sensors"]) == 0
    assert "Alarm:        normal" in capsys.readouterr().out


@pytest.mark.usefixtures("no_environment_pdu")
def test_the_only_configured_pdu_is_the_default(fake_pdu, tmp_path, capsys):
    path = tmp_path / "one.toml"
    path.write_text(f'[[pdu]]\nname = "lab"\nurl = "{fake_pdu.url}"\n')
    assert main(["-c", str(path), "sensors"]) == 0
    assert "Alarm:        normal" in capsys.readouterr().out


@pytest.mark.usefixtures("no_environment_pdu")
def test_several_pdus_need_a_choice(fake_pdu, config_file, capsys):
    error = usage_error(["-c", config_file, "outlets"], capsys)
    assert "down" in error and "lab" in error and "--pdu" in error
    assert fake_pdu.requests == []


@pytest.mark.usefixtures("no_environment_pdu")
def test_unknown_pdu_lists_the_names(config_file, capsys):
    error = usage_error(["-c", config_file, "-p", "nope", "outlets"], capsys)
    assert "nope" in error and "down" in error and "lab" in error


def test_pdu_and_url_conflict(fake_pdu, config_file, capsys):
    usage_error(["-c", config_file, "-p", "lab", "-u", fake_pdu.url, "outlets"], capsys)
    assert fake_pdu.requests == []


def test_pdu_needs_a_config_file(capsys):
    assert "--pdu" in usage_error(["-p", "lab", "outlets"], capsys)


@pytest.mark.usefixtures("no_environment_pdu")
def test_a_pdu_without_credentials_cannot_be_switched(fake_pdu, config_file, capsys):
    error = usage_error(["-c", config_file, "-p", "down", "on", "4"], capsys)
    assert "down" in error and "username" in error


def test_stray_environment_credentials_do_not_override_a_configured_pdu(
    fake_pdu, config_file, monkeypatch
):
    monkeypatch.setenv("INTELLINETPDU_PASSWORD", WRONG_PASSWORD)
    assert main(["-c", config_file, "-p", "lab", "on", "4"]) == 0


def test_url_flag_takes_credentials_from_the_environment_only(
    fake_pdu, config_file, monkeypatch, capsys
):
    assert main(["-c", config_file, "-u", fake_pdu.url, "on", "4"]) == 0
    monkeypatch.delenv("INTELLINETPDU_USERNAME")
    error = usage_error(["-c", config_file, "-u", fake_pdu.url, "on", "4"], capsys)
    assert "INTELLINETPDU_USERNAME" in error


def test_environment_url_beats_the_default_files_pdu(fake_pdu, capsys):
    directory = Path(os.environ["HOME"]) / ".config" / "intellinetpdu"
    directory.mkdir(parents=True)
    (directory / "config.toml").write_text('[[pdu]]\nname = "down"\nurl = "http://127.0.0.1:1"\n')
    assert main(["sensors"]) == 0
    assert "Alarm:        normal" in capsys.readouterr().out


@pytest.mark.usefixtures("no_environment_pdu")
def test_loose_config_warns_without_the_password(config_file, capsys):
    os.chmod(config_file, 0o644)
    assert main(["-c", config_file, "-p", "lab", "sensors"]) == 0
    err = capsys.readouterr().err
    assert f"chmod 600 {config_file}" in err
    assert PASSWORD not in err


@pytest.mark.usefixtures("no_environment_pdu")
def test_private_config_does_not_warn(config_file, capsys):
    assert main(["-c", config_file, "-p", "lab", "sensors"]) == 0
    assert capsys.readouterr().err == ""


def test_bad_config_is_a_usage_error(tmp_path, capsys):
    path = tmp_path / "bad.toml"
    path.write_text("not = [ toml")
    assert "bad.toml" in usage_error(["-c", str(path), "sensors"], capsys)


def test_short_flags_for_url_and_env_file(fake_pdu, monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("INTELLINETPDU_URL")
    assert main(["-u", fake_pdu.url, "sensors"]) == 0
    (tmp_path / "e.env").write_text(f"INTELLINETPDU_URL={fake_pdu.url}\n")
    assert main(["-e", str(tmp_path / "e.env"), "sensors"]) == 0


# --- review fixes ---------------------------------------------------------------------------


def test_explicit_config_beats_the_environment_url(fake_pdu, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("INTELLINETPDU_URL", "http://127.0.0.1:1")
    path = tmp_path / "lab.toml"
    path.write_text(f'[[pdu]]\nname = "lab"\nurl = "{fake_pdu.url}"\n')
    assert main(["-c", str(path), "sensors"]) == 0
    assert "Alarm:        normal" in capsys.readouterr().out


def test_explicit_config_with_several_pdus_still_needs_a_choice(config_file, capsys):
    assert "--pdu" in usage_error(["-c", config_file, "outlets"], capsys)


@pytest.mark.usefixtures("no_environment_pdu")
def test_selectors_may_follow_the_command(fake_pdu, config_file, capsys):
    assert main(["on", "4", "--pdu", "lab", "--config", config_file]) == 0
    assert main(["sensors", "-u", fake_pdu.url]) == 0


def test_pdu_does_not_apply_to_export(fake_pdu, config_file, capsys):
    error = usage_error(["-p", "lab", "-c", config_file, "export", "--once"], capsys)
    assert "--pdu" in error and "export" in error
    assert fake_pdu.requests == []


def test_an_empty_pdu_name_is_rejected(config_file, capsys):
    error = usage_error(["-c", config_file, "-p", "", "outlets"], capsys)
    assert "''" in error and "lab" in error


def test_an_empty_pdu_name_is_rejected_by_export_too(config_file, capsys):
    assert "--pdu" in usage_error(["-c", config_file, "-p", "", "export", "--once"], capsys)


def test_an_empty_config_path_is_an_error(capsys):
    usage_error(["-c", "", "sensors"], capsys)


@pytest.mark.parametrize(
    "argv",
    [
        ["--url", "", "on", "4"],
        ["on", "4", "-u", ""],
        ["--url", "", "-p", "lab", "on", "4"],
        ["--url", "", "export", "--once"],
        ["export", "--once", "--mqtt", ""],
        ["export", "--listen", ""],
    ],
)
def test_empty_flag_values_are_rejected(fake_pdu, config_file, capsys, argv):
    error = usage_error(["-c", config_file, *argv], capsys)
    assert "must not be empty" in error
    assert fake_pdu.requests == []


@pytest.mark.parametrize("flags", [[], ["-e", "my.env"]])
def test_an_env_file_url_does_not_override_an_explicit_config(fake_pdu, tmp_path, flags, capsys):
    (tmp_path / (flags[1] if flags else ".env")).write_text(
        "INTELLINETPDU_URL=http://127.0.0.1:1\n"
    )
    path = tmp_path / "lab.toml"
    path.write_text(f'[[pdu]]\nname = "lab"\nurl = "{fake_pdu.url}"\n')
    assert main([*flags, "-c", str(path), "sensors"]) == 0
