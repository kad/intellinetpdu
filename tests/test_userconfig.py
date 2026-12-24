"""The per-user config file: where it is, what it may hold, and how it layers."""

import os
import secrets
import stat

import pytest

from intellinetpdu import userconfig
from intellinetpdu.export.config import (
    INLINE_TOKEN_KEY,
    ConfigError,
    mqtt_settings,
    otlp_settings,
)

SECRET = secrets.token_hex(8)

FULL = f"""
[[pdu]]
name = "rack1"
url = "http://pdu1.lan"
username = "admin"
password = "{SECRET}"

[[pdu]]
name = "rack2"
url = "http://pdu2.lan"
username = "monitor"
password_file = "rack2-password"
host_id = "asset-42"

[export]
interval = 30
listen = "127.0.0.1:16368"

[otlp]
endpoint = "https://collector:4318"
token = "{SECRET}"
timeout = 2.5
service_name = "lab"
headers = {{ "x-team" = "a,b=c" }}
resource_attributes = {{ "site" = "lab" }}

[mqtt]
url = "mqtts://broker.lan"
username = "homeassistant"
password_file = "mqtt-password"
discovery_prefix = "ha"
topic_prefix = "pdus"
"""


@pytest.fixture
def write(tmp_path):
    (tmp_path / "rack2-password").write_text("rack2-secret\n")
    (tmp_path / "mqtt-password").write_text("mqtt-secret\n")

    def write(text, mode=0o600, name="config.toml"):
        path = tmp_path / name
        path.write_text(text)
        path.chmod(mode)
        return str(path)

    return write


def test_full_file_maps_to_settings(write):
    config = userconfig.load(write(FULL), None)
    assert [t.name for t in config.targets] == ["rack1", "rack2"]
    assert config.targets[1].password == "rack2-secret"
    assert (config.interval, config.listen) == (30, "127.0.0.1:16368")
    assert config.warning is None

    settings = config.settings
    assert settings["OTEL_EXPORTER_OTLP_ENDPOINT"] == "https://collector:4318"
    assert settings["OTEL_SERVICE_NAME"] == "lab"
    assert settings["OTEL_RESOURCE_ATTRIBUTES"] == "site=lab"
    assert settings["INTELLINETPDU_MQTT_USERNAME"] == "homeassistant"
    assert settings["INTELLINETPDU_MQTT_PASSWORD_FILE"].endswith("mqtt-password")

    otlp = otlp_settings(settings)
    assert otlp.timeout == 2.5
    assert otlp.headers == {"x-team": "a,b=c", "Authorization": f"Bearer {SECRET}"}
    mqtt = mqtt_settings(settings)
    assert (mqtt.host, mqtt.tls, mqtt.password) == ("broker.lan", True, "mqtt-secret")
    assert (mqtt.discovery_prefix, mqtt.topic_prefix) == ("ha", "pdus")
    assert SECRET not in repr(config)


def test_pdu_only_file_still_loads(write):
    text = '[[pdu]]\nname = "a"\nurl = "http://a.example.com"\n'
    config = userconfig.load(write(text), None)
    assert [t.name for t in config.targets] == ["a"]
    assert config.settings == {}
    assert (config.interval, config.listen) == (None, None)


def test_settings_only_file_has_no_targets(write):
    config = userconfig.load(write('[export]\nlisten = "127.0.0.1:1"\n'), None)
    assert config.targets == []


@pytest.mark.parametrize(
    "text",
    [
        "[other]\na = 1\n",
        "[mqtt]\nurl = 'mqtt://b'\ncolor = 'red'\n",
        "[otlp]\ncolor = 1\n",
        "[export]\ncolor = 1\n",
        "[mqtt]\nurl = ''\n",
        "[mqtt]\nurl = 3\n",
        "[mqtt]\npassword = 'a'\npassword_file = 'mqtt-password'\n",
        "[otlp]\ntoken = 'a'\ntoken_file = 'mqtt-password'\n",
        "[export]\ninterval = 1\n",
        "[export]\ninterval = 'x'\n",
        "[export]\ninterval = true\n",
        "[otlp]\ntimeout = 0\n",
        "[otlp]\nheaders = { 'a,b' = 'c' }\n",
        "[otlp]\nheaders = { a = 1 }\n",
        "[otlp]\nheaders = 'a=b'\n",
        "pdu = 'x'\n",
        "not = [ toml",
    ],
)
def test_invalid_files_are_rejected(write, text):
    with pytest.raises(ConfigError):
        userconfig.load(write(text), None)


def test_relative_password_file_uses_credentials_directory(write, tmp_path):
    directory = tmp_path / "credentials"
    directory.mkdir()
    (directory / "rack2-password").write_text("from-credentials")
    config = userconfig.load(write(FULL), str(directory))
    assert config.targets[1].password == "from-credentials"


def test_default_path_prefers_absolute_xdg(tmp_path):
    xdg = tmp_path / "xdg"
    (xdg / "intellinetpdu").mkdir(parents=True)
    (xdg / "intellinetpdu" / "config.toml").write_text("")
    expected = str(xdg / "intellinetpdu" / "config.toml")
    assert userconfig.default_path({"XDG_CONFIG_HOME": str(xdg)}) == expected


@pytest.mark.parametrize("xdg", ["", "relative/dir"])
def test_default_path_ignores_empty_or_relative_xdg(tmp_path, xdg):
    home = tmp_path / "home"
    (home / ".config" / "intellinetpdu").mkdir(parents=True)
    (home / ".config" / "intellinetpdu" / "config.toml").write_text("")
    path = userconfig.default_path({"XDG_CONFIG_HOME": xdg, "HOME": str(home)})
    assert path == str(home / ".config" / "intellinetpdu" / "config.toml")


def test_missing_default_is_none_and_missing_explicit_is_an_error(tmp_path):
    environ = {"HOME": str(tmp_path / "nobody")}
    assert userconfig.find(None, environ) is None
    with pytest.raises(ConfigError):
        userconfig.find(str(tmp_path / "absent.toml"), environ)


def test_invalid_default_is_an_error_not_skipped(tmp_path):
    directory = tmp_path / ".config" / "intellinetpdu"
    directory.mkdir(parents=True)
    (directory / "config.toml").write_text("not = [ toml")
    with pytest.raises(ConfigError):
        userconfig.find(None, {"HOME": str(tmp_path)})


def test_find_uses_credentials_directory(write, tmp_path):
    directory = tmp_path / "credentials"
    directory.mkdir()
    (directory / "rack2-password").write_text("from-credentials")
    config = userconfig.find(write(FULL), {"CREDENTIALS_DIRECTORY": str(directory)})
    assert config.targets[1].password == "from-credentials"


def test_loose_mode_with_inline_secret_warns(write):
    path = write(FULL, mode=0o644)
    warning = userconfig.load(path, None).warning
    assert path in warning
    assert "0644" in warning
    assert f"chmod 600 {path}" in warning
    assert SECRET not in warning


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_private_mode_does_not_warn(write, mode):
    assert userconfig.load(write(FULL, mode=mode), None).warning is None


def test_loose_mode_with_only_file_references_does_not_warn(write):
    text = (
        '[[pdu]]\nname = "a"\nurl = "http://a"\nusername = "u"\npassword_file = "rack2-password"\n'
    )
    assert userconfig.load(write(text, mode=0o644), None).warning is None


def test_loose_mode_without_any_secret_does_not_warn(write):
    assert userconfig.load(write("[export]\ninterval = 30\n", mode=0o644), None).warning is None


def test_symlinked_config_mode_is_the_targets(write, tmp_path):
    real = write(FULL, mode=0o644, name="real.toml")
    link = tmp_path / "link.toml"
    link.symlink_to(real)
    assert "0644" in userconfig.load(str(link), None).warning
    os.chmod(real, 0o600)
    assert userconfig.load(str(link), None).warning is None
    assert stat.S_IMODE(os.stat(real).st_mode) == 0o600


def test_env_group_drops_the_files_group(write):
    config = userconfig.load(write(FULL), None)
    env = {"OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": "https://other/v1/metrics"}
    merged = userconfig.merge_settings(config, env)
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in merged
    assert merged["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"] == "https://other/v1/metrics"
    assert merged["OTEL_SERVICE_NAME"] == "lab"  # a different group is kept


def test_env_mqtt_password_file_drops_inline_mqtt_password(write):
    text = '[mqtt]\nurl = "mqtt://b"\nusername = "u"\npassword = "inline"\n'
    config = userconfig.load(write(text), None)
    env = {
        "INTELLINETPDU_MQTT_USERNAME": "env-user",
        "INTELLINETPDU_MQTT_PASSWORD_FILE": "/run/secret",
    }
    merged = userconfig.merge_settings(config, env)
    assert "INTELLINETPDU_MQTT_PASSWORD" not in merged
    assert merged["INTELLINETPDU_MQTT_URL"] == "mqtt://b"  # env credentials keep the file's broker


def test_an_environment_broker_drops_the_files_broker_credentials(write):
    text = '[mqtt]\nurl = "mqtt://file"\nusername = "u"\npassword = "inline"\ntopic_prefix = "t"\n'
    config = userconfig.load(write(text), None)
    merged = userconfig.merge_settings(config, {"INTELLINETPDU_MQTT_URL": "mqtt://other"})
    assert merged["INTELLINETPDU_MQTT_URL"] == "mqtt://other"
    assert not {"INTELLINETPDU_MQTT_USERNAME", "INTELLINETPDU_MQTT_PASSWORD"} & merged.keys()
    assert merged["INTELLINETPDU_MQTT_TOPIC_PREFIX"] == "t"


@pytest.mark.parametrize(
    "variable",
    ["OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"],
)
def test_an_environment_collector_drops_the_files_token_and_headers(write, variable):
    config = userconfig.load(write(FULL), None)
    merged = userconfig.merge_settings(config, {variable: "http://other.example:4318"})
    assert INLINE_TOKEN_KEY not in merged
    assert "OTEL_EXPORTER_OTLP_HEADERS" not in merged
    assert merged["OTEL_SERVICE_NAME"] == "lab"


def test_an_environment_token_does_not_drop_the_files_endpoint(write):
    config = userconfig.load(write(FULL), None)
    merged = userconfig.merge_settings(config, {"INTELLINETPDU_OTLP_TOKEN_FILE": "/t"})
    assert merged["OTEL_EXPORTER_OTLP_ENDPOINT"] == "https://collector:4318"


def test_env_token_file_drops_inline_token(write):
    config = userconfig.load(write(FULL), None)
    merged = userconfig.merge_settings(config, {"INTELLINETPDU_OTLP_TOKEN_FILE": "/t"})
    assert INLINE_TOKEN_KEY not in merged


def test_environment_beats_file_and_none_is_a_copy(write):
    config = userconfig.load(write(FULL), None)
    merged = userconfig.merge_settings(config, {"OTEL_SERVICE_NAME": "env"})
    assert merged["OTEL_SERVICE_NAME"] == "env"
    env = {"A": "1"}
    assert userconfig.merge_settings(None, env) == env
    assert userconfig.merge_settings(None, env) is not env


def test_example_config_loads(tmp_path):
    from pathlib import Path

    example = Path(__file__).parent.parent / "config.example.toml"
    (tmp_path / "rack2-password").write_text("x")
    copy = tmp_path / "config.toml"
    copy.write_text(example.read_text())
    copy.chmod(0o600)
    config = userconfig.load(str(copy), None)
    assert [t.name for t in config.targets] == ["rack1", "rack2"]
    assert config.warning is None


def test_an_explicitly_empty_config_path_is_an_error_not_the_default(tmp_path):
    directory = tmp_path / ".config" / "intellinetpdu"
    directory.mkdir(parents=True)
    (directory / "config.toml").write_text("")
    with pytest.raises(ConfigError):
        userconfig.find("", {"HOME": str(tmp_path)})


@pytest.mark.parametrize(
    "variable", ["OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_METRICS_HEADERS"]
)
def test_an_environment_authorization_header_beats_the_files_token(write, variable):
    config = userconfig.load(write(FULL), None)
    merged = userconfig.merge_settings(config, {variable: "x-a=1, Authorization=Bearer env"})
    assert INLINE_TOKEN_KEY not in merged
    assert "INTELLINETPDU_OTLP_TOKEN_FILE" not in merged
    assert merged["OTEL_EXPORTER_OTLP_ENDPOINT"] == "https://collector:4318"
    result = otlp_settings(merged)
    assert result.headers["Authorization"] == "Bearer env"


def test_unrelated_environment_headers_keep_the_files_token(write):
    config = userconfig.load(write(FULL), None)
    merged = userconfig.merge_settings(config, {"OTEL_EXPORTER_OTLP_HEADERS": "x-a=1"})
    assert merged[INLINE_TOKEN_KEY] == SECRET


@pytest.mark.parametrize("section", ["[export]\ninterval", "[otlp]\ntimeout"])
def test_a_number_too_large_for_a_float_is_a_config_error(write, section):
    with pytest.raises(ConfigError):
        userconfig.load(write(f"{section} = {'9' * 400}\n"), None)


@pytest.mark.parametrize("key", ["endpoint", "metrics_endpoint"])
@pytest.mark.parametrize("userinfo", ["user:hunter2secret", "hunter2secret"])
def test_credentials_in_an_otlp_url_are_rejected_without_quoting_them(write, key, userinfo):
    text = f'[otlp]\n{key} = "https://{userinfo}@collector.example.com"\n'
    with pytest.raises(ConfigError, match="token or headers") as error:
        userconfig.load(write(text), None)
    assert "hunter2secret" not in str(error.value)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs permission checks")
def test_an_inaccessible_default_config_is_an_error_not_ignored(tmp_path):
    directory = tmp_path / ".config" / "intellinetpdu"
    directory.mkdir(parents=True)
    (directory / "config.toml").write_text("")
    directory.chmod(0)
    try:
        with pytest.raises(ConfigError):
            userconfig.find(None, {"HOME": str(tmp_path)})
    finally:
        directory.chmod(0o700)


def test_only_the_headers_otlp_settings_would_use_count_for_authorization(write):
    config = userconfig.load(write(FULL), None)
    env = {
        "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=Bearer generic",
        "OTEL_EXPORTER_OTLP_METRICS_HEADERS": "x-a=1",
    }
    assert userconfig.merge_settings(config, env)[INLINE_TOKEN_KEY] == SECRET


@pytest.mark.parametrize("userinfo", ["user:hunter2secret", "hunter2secret", ":hunter2secret"])
def test_credentials_in_a_pdu_url_are_rejected_without_quoting_them(write, userinfo):
    text = f'[[pdu]]\nname = "a"\nurl = "http://{userinfo}@pdu.example.com"\n'
    with pytest.raises(ConfigError, match="username and password") as error:
        userconfig.load(write(text), None)
    assert "hunter2secret" not in str(error.value)


def test_a_file_where_the_config_directory_should_be_is_an_error(tmp_path):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "intellinetpdu").write_text("")
    with pytest.raises(ConfigError):
        userconfig.find(None, {"HOME": str(tmp_path)})


def test_a_dangling_config_symlink_is_an_error(tmp_path):
    directory = tmp_path / ".config" / "intellinetpdu"
    directory.mkdir(parents=True)
    (directory / "config.toml").symlink_to(tmp_path / "gone.toml")
    with pytest.raises(ConfigError):
        userconfig.find(None, {"HOME": str(tmp_path)})


def test_a_home_that_is_not_a_directory_has_no_config():
    # Service accounts often have HOME=/dev/null; they must still work from the environment.
    assert userconfig.find(None, {"HOME": os.devnull}) is None


def test_a_file_where_the_config_home_should_be_is_an_error(tmp_path):
    (tmp_path / ".config").write_text("")
    with pytest.raises(ConfigError):
        userconfig.find(None, {"HOME": str(tmp_path)})


@pytest.mark.parametrize(
    "text",
    [
        '[otlp]\nendpoint = "collector.example.com"\n',
        '[otlp]\nmetrics_endpoint = "ftp://user:hunter2secret@collector"\n',
        '[otlp]\nendpoint = "https://user:hunter2secret@collector:port"\n',
        '[mqtt]\nurl = "http://user:hunter2secret@broker"\n',
        '[mqtt]\nurl = "mqtt://broker:port"\n',
        '[mqtt]\nurl = "mqtt://user:hunter2secret@broker"\n',
    ],
)
def test_bad_urls_are_rejected_on_load_without_quoting_them(write, text):
    with pytest.raises(ConfigError) as error:
        userconfig.load(write(text), None)
    assert "hunter2secret" not in str(error.value)


@pytest.mark.parametrize("headers", ["{}", '{ "x-team" = "" }'])
def test_headers_without_values_are_not_a_secret(write, headers):
    text = f"[otlp]\nheaders = {headers}\n"
    assert userconfig.load(write(text, mode=0o644), None).warning is None


def test_a_header_value_is_a_secret(write):
    text = '[otlp]\nheaders = { "x-empty" = "", "x-key" = "v" }\n'
    assert userconfig.load(write(text, mode=0o644), None).warning
