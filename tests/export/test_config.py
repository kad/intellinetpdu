"""Which PDUs to watch and where to send their readings."""

import logging
import secrets

import pytest

from intellinetpdu import userconfig
from intellinetpdu.export.config import (
    ConfigError,
    mqtt_settings,
    otlp_settings,
    parse_pdus,
    single_target,
)

SECRET = secrets.token_hex(8)


def load_targets(path, credentials_dir):
    return userconfig.load(path, credentials_dir).targets


TWO_PDUS = """
[[pdu]]
name = "rack1"
url = "http://pdu1.example.com"

[[pdu]]
name = "rack2"
url = "http://pdu2.example.com"
username = "monitor"
password_file = "rack2-password"
host_id = "asset-42"
"""

ONE = '[[pdu]]\nname = "a"\nurl = "http://a.example.com"\n'


@pytest.fixture
def config(tmp_path):
    def write(text):
        (tmp_path / "rack2-password").write_text(SECRET + "\n")
        (tmp_path / "empty").write_text("\n")
        path = tmp_path / "pdus.toml"
        path.write_text(text)
        return str(path)

    return write


def test_loads_two_targets(config):
    first, second = load_targets(config(TWO_PDUS), None)
    assert (first.name, first.url, first.username, first.password) == (
        "rack1",
        "http://pdu1.example.com",
        None,
        None,
    )
    assert (second.username, second.password, second.host_id) == ("monitor", SECRET, "asset-42")


def test_credentials_directory_wins(config, tmp_path):
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    (credentials / "rack2-password").write_text("from-credentials")
    assert load_targets(config(TWO_PDUS), str(credentials))[1].password == "from-credentials"


@pytest.mark.parametrize(
    "text",
    [
        "not = [ toml",
        "pdu = 3",
        '[[pdu]]\nurl = "http://a.example.com"\n',
        '[[pdu]]\nname = "a"\n',
        ONE + ONE,
        ONE.replace('"a"', '"a/b"'),
        ONE + 'color = "red"\n',
        ONE + 'password = "x"\n',
        ONE + 'username = "u"\n',
        ONE + 'username = ""\npassword_file = "rack2-password"\n',
        ONE + 'password_file = "rack2-password"\n',
        ONE + 'username = "u"\npassword_file = "absent"\n',
        ONE + 'username = "u"\npassword_file = "empty"\n',
        ONE.replace("http://a.example.com", "a.example.com"),
        ONE.replace('"http://a.example.com"', "5"),
        "other = 1\n" + ONE,
    ],
)
def test_invalid_config(config, text):
    with pytest.raises(ConfigError):
        load_targets(config(text), None)


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError):
        load_targets(str(tmp_path / "absent.toml"), None)


def test_password_not_in_repr(config):
    assert SECRET not in repr(load_targets(config(TWO_PDUS), None))


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("http://u:p@pdu1.example.com:8100/", "pdu1.example.com:8100"),
        ("http://pdu1.example.com", "pdu1.example.com"),
        ("http://[::1]:8100", "[::1]:8100"),
    ],
)
def test_single_target_name(url, name):
    assert single_target(url, None, None).name == name


@pytest.mark.parametrize("url", ["pdu1.example.com", "ftp://a.example.com", "http://a:b:c"])
def test_single_target_bad_url(url):
    with pytest.raises(ConfigError):
        single_target(url, None, None)


BASE = {"OTEL_EXPORTER_OTLP_ENDPOINT": "https://c.example.com:4318/"}


def test_no_endpoint_is_none():
    assert otlp_settings({}) is None


def test_base_endpoint():
    assert otlp_settings(BASE).url == "https://c.example.com:4318/v1/metrics"


def test_metrics_endpoint_wins_and_is_used_as_is():
    settings = BASE | {"OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": "https://m.example.com/custom"}
    assert otlp_settings(settings).url == "https://m.example.com/custom"


def test_headers():
    assert otlp_settings(BASE | {"OTEL_EXPORTER_OTLP_HEADERS": "a=1,b=x%20y"}).headers == {
        "a": "1",
        "b": "x y",
    }
    both = BASE | {
        "OTEL_EXPORTER_OTLP_HEADERS": "a=1",
        "OTEL_EXPORTER_OTLP_METRICS_HEADERS": "c=3",
    }
    assert otlp_settings(both).headers == {"c": "3"}
    with pytest.raises(ConfigError):
        otlp_settings(BASE | {"OTEL_EXPORTER_OTLP_HEADERS": "nonsense"})


def test_timeout():
    assert otlp_settings(BASE).timeout == 10.0
    assert otlp_settings(BASE | {"OTEL_EXPORTER_OTLP_TIMEOUT": "2500"}).timeout == 2.5
    for bad in ("abc", "0", "-1", "nan", "inf"):
        with pytest.raises(ConfigError):
            otlp_settings(BASE | {"OTEL_EXPORTER_OTLP_TIMEOUT": bad})


def token_settings(tmp_path, content):
    path = tmp_path / "token"
    path.write_text(content)
    return BASE | {"INTELLINETPDU_OTLP_TOKEN_FILE": str(path)}


def test_token_file(tmp_path):
    settings = token_settings(tmp_path, f"  {SECRET}\n")
    settings["OTEL_EXPORTER_OTLP_HEADERS"] = "authorization=other,a=1"
    result = otlp_settings(settings)
    assert result.headers == {"a": "1", "Authorization": f"Bearer {SECRET}"}
    assert SECRET not in repr(result)


@pytest.mark.parametrize("content", ["", " \n", f"{SECRET} two", f"{SECRET}\nmore"])
def test_bad_token_file(tmp_path, content):
    with pytest.raises(ConfigError) as error:
        otlp_settings(token_settings(tmp_path, content))
    assert SECRET not in str(error.value)


def test_missing_token_file(tmp_path):
    with pytest.raises(ConfigError):
        otlp_settings(BASE | {"INTELLINETPDU_OTLP_TOKEN_FILE": str(tmp_path / "absent")})


@pytest.mark.parametrize(
    ("endpoint", "warns"),
    [
        ("http://c.example.com", True),
        ("http://127.0.0.1:4318", False),
        ("http://localhost:4318", False),
        ("https://c.example.com", False),
    ],
)
def test_token_over_plain_http_warns(tmp_path, caplog, endpoint, warns):
    settings = token_settings(tmp_path, SECRET) | {"OTEL_EXPORTER_OTLP_ENDPOINT": endpoint}
    with caplog.at_level(logging.WARNING):
        otlp_settings(settings)
    assert bool(caplog.records) is warns
    assert SECRET not in caplog.text


def test_resource_variables():
    attributes = {"OTEL_RESOURCE_ATTRIBUTES": "a=b,service.name=z"}
    both = otlp_settings(BASE | attributes | {"OTEL_SERVICE_NAME": "x"})
    assert (both.service_name, both.resource_attributes) == ("x", {"a": "b"})
    assert otlp_settings(BASE | attributes).service_name == "z"
    assert otlp_settings(BASE).service_name == "intellinetpdu"


# --- MQTT settings ---


def test_mqtt_unset_is_none():
    assert mqtt_settings({}) is None


def test_mqtt_url_defaults():
    plain = mqtt_settings({"INTELLINETPDU_MQTT_URL": "mqtt://broker.lan"})
    assert (plain.host, plain.port, plain.tls) == ("broker.lan", 1883, False)
    assert (plain.discovery_prefix, plain.topic_prefix) == ("homeassistant", "intellinetpdu")
    assert (plain.username, plain.password) == (None, None)
    secure = mqtt_settings({"INTELLINETPDU_MQTT_URL": "mqtts://broker.lan"})
    assert (secure.port, secure.tls) == (8883, True)
    assert mqtt_settings({"INTELLINETPDU_MQTT_URL": "mqtt://broker.lan:1884"}).port == 1884


def test_mqtt_flag_beats_environment():
    settings = {"INTELLINETPDU_MQTT_URL": "mqtt://env.lan"}
    assert mqtt_settings(settings, "mqtt://flag.lan").host == "flag.lan"


def test_mqtt_credentials_from_environment_and_file(tmp_path):
    base = {"INTELLINETPDU_MQTT_URL": "mqtt://b", "INTELLINETPDU_MQTT_USERNAME": "ha"}
    direct = mqtt_settings(base | {"INTELLINETPDU_MQTT_PASSWORD": SECRET})
    assert (direct.username, direct.password) == ("ha", SECRET)
    assert SECRET not in repr(direct)
    path = tmp_path / "pw"
    path.write_text(f"{SECRET}\n")
    from_file = mqtt_settings(base | {"INTELLINETPDU_MQTT_PASSWORD_FILE": str(path)})
    assert from_file.password == SECRET


@pytest.mark.parametrize(
    "extra",
    [
        {"INTELLINETPDU_MQTT_URL": "http://b"},
        {"INTELLINETPDU_MQTT_URL": "mqtt://"},
        {"INTELLINETPDU_MQTT_URL": "mqtt://b:notaport"},
        {"INTELLINETPDU_MQTT_URL": "mqtt://[bad"},
        {"INTELLINETPDU_MQTT_URL": f"mqtt://user:{SECRET}@b"},
        {"INTELLINETPDU_MQTT_PASSWORD": SECRET},
        {"INTELLINETPDU_MQTT_USERNAME": "ha"},
        {
            "INTELLINETPDU_MQTT_USERNAME": "ha",
            "INTELLINETPDU_MQTT_PASSWORD": SECRET,
            "INTELLINETPDU_MQTT_PASSWORD_FILE": "/nonexistent",
        },
        {"INTELLINETPDU_MQTT_USERNAME": "ha", "INTELLINETPDU_MQTT_PASSWORD_FILE": "/nonexistent"},
        {"INTELLINETPDU_MQTT_TOPIC_PREFIX": "a/+"},
        {"INTELLINETPDU_MQTT_TOPIC_PREFIX": "a#"},
        {"INTELLINETPDU_MQTT_TOPIC_PREFIX": "/a"},
        {"INTELLINETPDU_MQTT_DISCOVERY_PREFIX": "a/"},
    ],
)
def test_mqtt_rejects(extra):
    settings = {"INTELLINETPDU_MQTT_URL": "mqtt://b"} | extra
    with pytest.raises(ConfigError) as error:
        mqtt_settings(settings)
    assert SECRET not in str(error.value)


def test_mqtt_empty_password_file_is_rejected(tmp_path):
    path = tmp_path / "pw"
    path.write_text("\n")
    settings = {
        "INTELLINETPDU_MQTT_URL": "mqtt://b",
        "INTELLINETPDU_MQTT_USERNAME": "ha",
        "INTELLINETPDU_MQTT_PASSWORD_FILE": str(path),
    }
    with pytest.raises(ConfigError):
        mqtt_settings(settings)


@pytest.mark.parametrize("variable", ["TOPIC_PREFIX", "DISCOVERY_PREFIX"])
def test_mqtt_empty_prefix_means_default(variable):
    settings = {"INTELLINETPDU_MQTT_URL": "mqtt://b", f"INTELLINETPDU_MQTT_{variable}": ""}
    found = mqtt_settings(settings)
    assert (found.discovery_prefix, found.topic_prefix) == ("homeassistant", "intellinetpdu")


def test_inline_password(config):
    text = ONE + f'username = "u"\npassword = "{SECRET}"\n'
    (target,) = load_targets(config(text), None)
    assert (target.username, target.password) == ("u", SECRET)
    assert SECRET not in repr(target)


@pytest.mark.parametrize(
    "extra",
    [
        f'username = "u"\npassword = "{SECRET}"\npassword_file = "rack2-password"\n',
        'username = "u"\npassword = ""\n',
        f'password = "{SECRET}"\n',
    ],
)
def test_inline_password_rejects(config, extra):
    with pytest.raises(ConfigError) as error:
        load_targets(config(ONE + extra), None)
    assert SECRET not in str(error.value)


def test_inline_otlp_token():
    result = otlp_settings(
        {
            "OTEL_EXPORTER_OTLP_ENDPOINT": "https://c.example.com",
            "OTEL_EXPORTER_OTLP_HEADERS": "authorization=other",
            "_INTELLINETPDU_OTLP_TOKEN": SECRET,
        }
    )
    assert result.headers == {"Authorization": f"Bearer {SECRET}"}
    assert SECRET not in repr(result)


def test_inline_otlp_token_must_be_one_token():
    with pytest.raises(ConfigError) as error:
        otlp_settings(BASE | {"_INTELLINETPDU_OTLP_TOKEN": f"{SECRET} two"})
    assert SECRET not in str(error.value)


def test_token_file_beats_inline_token(tmp_path):
    settings = token_settings(tmp_path, "from-file") | {"_INTELLINETPDU_OTLP_TOKEN": "inline"}
    assert otlp_settings(settings).headers["Authorization"] == "Bearer from-file"


def test_url_passwords_stay_out_of_reprs():
    url = f"http://user:{SECRET}@host.example.com"
    assert SECRET not in repr(single_target(url, None, None))
    assert SECRET not in repr(otlp_settings({"OTEL_EXPORTER_OTLP_ENDPOINT": url}))


CONTROL_BASE = {"name": "r", "url": "http://pdu", "username": "u", "password": "p"}


def test_control_defaults_off_and_can_be_enabled():
    assert parse_pdus([CONTROL_BASE], "x", ".")[0].control is False
    assert parse_pdus([CONTROL_BASE | {"control": True}], "x", ".")[0].control is True


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (CONTROL_BASE | {"control": "true"}, "control must be true or false"),
        (
            {"name": "r", "url": "http://pdu", "control": True},
            "control needs username and a password",
        ),
        (CONTROL_BASE | {"host_id": True}, "every value must be a string"),
    ],
)
def test_control_rejected(table, message):
    with pytest.raises(ConfigError, match=message):
        parse_pdus([table], "x", ".")
