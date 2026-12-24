"""The per-user config file: defaults for PDUs, credentials, MQTT, OTLP and export options.

Its values are translated into the environment variable names the rest of the program
already reads, and sit underneath the real environment.
"""

import math
import os
import shlex
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

from .export.config import INLINE_TOKEN_KEY, ConfigError, Target, check_url, parse_pdus

DEFAULT_PATH_HINT = (
    "$XDG_CONFIG_HOME/intellinetpdu/config.toml or ~/.config/intellinetpdu/config.toml"
)
MIN_INTERVAL = 5.0
MAX_INTERVAL = 86400.0

_SECTIONS = {"pdu", "export", "otlp", "mqtt"}

# [otlp] and [mqtt] string keys -> the variable that carries them.
_OTLP_STRINGS = {
    "endpoint": "OTEL_EXPORTER_OTLP_ENDPOINT",
    "metrics_endpoint": "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
    "service_name": "OTEL_SERVICE_NAME",
}
_OTLP_TABLES = {
    "headers": "OTEL_EXPORTER_OTLP_HEADERS",
    "resource_attributes": "OTEL_RESOURCE_ATTRIBUTES",
}
_OTLP_TOKEN_FILE = "INTELLINETPDU_OTLP_TOKEN_FILE"
_MQTT_STRINGS = {
    "url": "INTELLINETPDU_MQTT_URL",
    "username": "INTELLINETPDU_MQTT_USERNAME",
    "password": "INTELLINETPDU_MQTT_PASSWORD",
    "discovery_prefix": "INTELLINETPDU_MQTT_DISCOVERY_PREFIX",
    "topic_prefix": "INTELLINETPDU_MQTT_TOPIC_PREFIX",
}
_MQTT_PASSWORD_FILE = "INTELLINETPDU_MQTT_PASSWORD_FILE"

# Variables that override together: if the environment sets any of them, the file's
# members of the group are dropped too, so e.g. a file password never meets an env password file.
GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"}),
    frozenset({"OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_METRICS_HEADERS"}),
    frozenset({_OTLP_TOKEN_FILE, INLINE_TOKEN_KEY}),
    frozenset({"INTELLINETPDU_MQTT_USERNAME", "INTELLINETPDU_MQTT_PASSWORD", _MQTT_PASSWORD_FILE}),
)

# Credentials also belong to the server they were written for: a different collector or
# broker from the environment or a flag drops the file's credentials, never sends them there.
_ENDPOINTS = frozenset({"OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"})
_GUARDS: dict[str, frozenset[str]] = {
    **dict.fromkeys(GROUPS[1] | GROUPS[2], _ENDPOINTS),
    **dict.fromkeys(GROUPS[3], frozenset({"INTELLINETPDU_MQTT_URL"})),
}


@dataclass(frozen=True)
class UserConfig:
    path: str
    targets: list[Target]
    settings: dict[str, str] = field(repr=False)  # variable name -> value; may hold secrets
    interval: float | None = None  # [export] interval, seconds
    listen: str | None = None  # [export] listen
    warning: str | None = None  # a secret sits in a file other users can access


def default_path(environ: Mapping[str, str]) -> str | None:
    """The user's config file if it exists. A relative XDG_CONFIG_HOME is ignored.

    Only a path that does not exist is "no file"; any other failure to look at it is an error.
    """
    xdg = environ.get("XDG_CONFIG_HOME") or ""
    if os.path.isabs(xdg):
        base = xdg
    else:
        base = os.path.join(environ.get("HOME") or os.path.expanduser("~"), ".config")
    path = os.path.join(base, "intellinetpdu", "config.toml")
    try:
        os.stat(path)
    except OSError as error:
        # Missing means nothing is there: not a dangling link, and not something else in
        # place of a config directory. A HOME like /dev/null holds no config.
        blocked = any(
            os.path.lexists(directory) and not os.path.isdir(directory)
            for directory in (base, os.path.dirname(path))
        )
        absent = isinstance(error, FileNotFoundError | NotADirectoryError)
        if absent and not blocked and not os.path.islink(path):
            return None
        raise ConfigError(f"cannot read config {path}: {error}") from None
    return path


def find(explicit: str | None, environ: Mapping[str, str]) -> UserConfig | None:
    """--config wins and must exist; the default file is optional but must be valid."""
    path = default_path(environ) if explicit is None else explicit
    if path is None:
        return None
    return load(path, environ.get("CREDENTIALS_DIRECTORY"))


def _has_authorization(settings: Mapping[str, str]) -> bool:
    """Whether the OTLP headers `otlp_settings` would use already set an Authorization header."""
    # The same choice as otlp_settings: the metrics variable if it is set, else the generic one.
    variable = "OTEL_EXPORTER_OTLP_METRICS_HEADERS"
    if not settings.get(variable):
        variable = "OTEL_EXPORTER_OTLP_HEADERS"
    for entry in (settings.get(variable) or "").split(","):
        if entry.partition("=")[0].strip().lower() == "authorization":
            return True
    return False


def merge_settings(config: UserConfig | None, settings: Mapping[str, str]) -> dict[str, str]:
    """`settings` (environment, .env) over the file's values, group by group."""
    merged = dict(settings)
    if config is None:
        return merged
    own_authorization = _has_authorization(settings)
    for key, value in config.settings.items():
        if own_authorization and key in GROUPS[2]:
            continue  # the Authorization header already supplied wins over a file token
        group = next((g for g in GROUPS if key in g), {key}) | _GUARDS.get(key, frozenset())
        if not any(settings.get(member) for member in group):
            merged[key] = value
    return merged


def load(path: str, credentials_dir: str | None) -> UserConfig:
    try:
        with open(path, "rb") as file:
            mode = stat.S_IMODE(os.fstat(file.fileno()).st_mode)
            document = tomllib.load(file)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"cannot read config {path}: {error}") from None

    if unknown := set(document) - _SECTIONS:
        raise ConfigError(f"{path}: unknown tables {', '.join(sorted(unknown))}")
    base = credentials_dir or os.path.dirname(os.path.abspath(path))
    targets = parse_pdus(document["pdu"], path, base) if "pdu" in document else []
    inline_secret = any(t.get("password") for t in document.get("pdu", []) if isinstance(t, dict))

    settings: dict[str, str] = {}
    interval = listen = None
    if "export" in document:
        interval, listen = _export(_table(document, "export", path), path)
    if "otlp" in document:
        secret = _otlp(_table(document, "otlp", path), path, base, settings)
        inline_secret = inline_secret or secret
    if "mqtt" in document:
        secret = _mqtt(_table(document, "mqtt", path), path, base, settings)
        inline_secret = inline_secret or secret

    warning = None
    if inline_secret and os.name == "posix" and mode & 0o077:
        warning = (
            f"{path} holds passwords but other users can access it (mode {mode:04o}); "
            f"run: chmod 600 {shlex.quote(path)}"
        )
    return UserConfig(path, targets, settings, interval, listen, warning)


def _table(document: dict, name: str, path: str) -> dict:
    table = document[name]
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: [{name}] must be a table")
    return table


def _check_keys(table: dict, allowed: set[str], where: str) -> None:
    if unknown := set(table) - allowed:
        raise ConfigError(f"{where}: unknown keys {', '.join(sorted(unknown))}")


def _string(table: dict, key: str, where: str) -> str | None:
    if key not in table:
        return None
    value = table[key]
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}: {key} must be a non-empty string")
    return value


def _number(table: dict, key: str, where: str) -> float | None:
    if key not in table:
        return None
    value = table[key]
    try:
        number = (
            float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None
        )
    except OverflowError:  # an integer too large for a float
        number = None
    if number is None or not math.isfinite(number):
        raise ConfigError(f"{where}: {key} must be a number")
    return number


def _export(table: dict, path: str) -> tuple[float | None, str | None]:
    where = f"{path}, [export]"
    _check_keys(table, {"interval", "listen"}, where)
    interval = _number(table, "interval", where)
    if interval is not None and not MIN_INTERVAL <= interval <= MAX_INTERVAL:
        raise ConfigError(f"{where}: interval must be {MIN_INTERVAL:g}-{MAX_INTERVAL:g} seconds")
    return interval, _string(table, "listen", where)


def _pairs(table: object, key: str, where: str) -> str:
    if not isinstance(table, dict) or not all(isinstance(v, str) for v in table.values()):
        raise ConfigError(f"{where}: {key} must be a table of strings")
    if any(not name or "," in name or "=" in name for name in table):
        raise ConfigError(f"{where}: {key} names must not be empty or contain ',' or '='")
    return ",".join(f"{name}={quote(value, safe='')}" for name, value in table.items())


def _secret_source(
    table: dict, inline: str, file_key: str, where: str, base: str
) -> tuple[str | None, str | None]:
    """(inline value, resolved file path); at most one is set."""
    value, file = _string(table, inline, where), _string(table, file_key, where)
    if value and file:
        raise ConfigError(f"{where}: set only one of {inline} and {file_key}")
    return value, os.path.join(base, file) if file else None


def _otlp(table: dict, path: str, base: str, settings: dict[str, str]) -> bool:
    where = f"{path}, [otlp]"
    _check_keys(
        table,
        {*_OTLP_STRINGS, *_OTLP_TABLES, "token", "token_file", "timeout"},
        where,
    )
    for key, variable in _OTLP_STRINGS.items():
        if (value := _string(table, key, where)) is not None:
            if key != "service_name":
                check_url(value, f"{where}: {key}")
                if "@" in urlsplit(value).netloc:
                    # The sender never uses them: it must not pick up credentials by itself.
                    raise ConfigError(
                        f"{where}: {key} must not contain credentials; use token or headers"
                    )
            settings[variable] = value
    for key, variable in _OTLP_TABLES.items():
        if key in table:
            settings[variable] = _pairs(table[key], key, where)
    timeout = _number(table, "timeout", where)
    if timeout is not None:
        if timeout <= 0:
            raise ConfigError(f"{where}: timeout must be a positive number of seconds")
        settings["OTEL_EXPORTER_OTLP_TIMEOUT"] = repr(timeout * 1000)
    token, token_file = _secret_source(table, "token", "token_file", where, base)
    if token:
        settings[INLINE_TOKEN_KEY] = token
    if token_file:
        settings[_OTLP_TOKEN_FILE] = token_file
    return bool(token or any(table.get("headers", {}).values()))


def _mqtt(table: dict, path: str, base: str, settings: dict[str, str]) -> bool:
    where = f"{path}, [mqtt]"
    _check_keys(table, {*_MQTT_STRINGS, "password_file"}, where)
    for key, variable in _MQTT_STRINGS.items():
        if (value := _string(table, key, where)) is not None:
            settings[variable] = value
    if url := settings.get(_MQTT_STRINGS["url"]):
        check_url(url, f"{where}: url", ("mqtt", "mqtts"))
        if "@" in urlsplit(url).netloc:
            raise ConfigError(
                f"{where}: url must not contain credentials; use username and password"
            )
    _, password_file = _secret_source(table, "password", "password_file", where, base)
    if password_file:
        settings[_MQTT_PASSWORD_FILE] = password_file
    return "password" in table
