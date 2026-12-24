"""Which PDUs to watch, and where to send their readings."""

import functools
import ipaddress
import logging
import math
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.metadata import version
from urllib.parse import unquote, urlsplit

log = logging.getLogger("intellinetpdu")

SERVICE_NAME = "intellinetpdu"
_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_TOKEN = re.compile(r"[\x21-\x7e]+")
_PDU_KEYS = {"name", "url", "username", "password_file", "host_id"}


class ConfigError(Exception):
    """The exporter is configured wrongly. The message never contains a secret."""


@functools.cache
def package_version() -> str:
    return version("intellinetpdu")


@dataclass(frozen=True)
class Target:
    name: str
    url: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    host_id: str | None = None

    @property
    def has_credentials(self) -> bool:
        return bool(self.username and self.password)


@dataclass(frozen=True)
class OtlpSettings:
    url: str  # full metrics URL
    headers: dict[str, str] = field(repr=False)
    timeout: float  # seconds
    service_name: str
    resource_attributes: dict[str, str]


@dataclass(frozen=True)
class MqttSettings:
    host: str
    port: int
    tls: bool
    username: str | None
    password: str | None = field(repr=False)
    discovery_prefix: str
    topic_prefix: str


def _check_url(url: str, what: str, schemes: tuple[str, ...] = ("http", "https")) -> None:
    try:
        parts = urlsplit(url)
        valid = parts.scheme in schemes and bool(parts.hostname)
        _ = parts.port  # raises if the port is not a number
    except ValueError:
        valid = False
    if not valid:
        # The URL itself is not quoted: it may contain a password.
        raise ConfigError(f"{what} must be an {' or '.join(f'{s}://' for s in schemes)} URL")


def _read_secret(path: str, what: str) -> str:
    try:
        with open(path, encoding="utf-8") as file:
            secret = file.read().strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {what} {path}: {type(error).__name__}") from None
    if not secret:
        raise ConfigError(f"{what} {path} is empty")
    return secret


def single_target(url: str, username: str | None, password: str | None) -> Target:
    """The PDU given by URL alone, named after its host and port."""
    _check_url(url, "the PDU URL")
    name = urlsplit(url).netloc.rpartition("@")[2]
    return Target(name, url, username or None, password or None)


def load_targets(path: str, credentials_dir: str | None) -> list[Target]:
    """Read a TOML file of [[pdu]] tables."""
    try:
        with open(path, "rb") as file:
            document = tomllib.load(file)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"cannot read config {path}: {error}") from None

    tables = document.get("pdu")
    if set(document) != {"pdu"} or not isinstance(tables, list) or not tables:
        raise ConfigError(f"{path} must contain [[pdu]] tables and nothing else")

    base = credentials_dir or os.path.dirname(os.path.abspath(path))
    targets: list[Target] = []
    for number, table in enumerate(tables, start=1):
        where = f"{path}, pdu {number}"
        if not isinstance(table, dict) or not all(isinstance(v, str) for v in table.values()):
            raise ConfigError(f"{where}: every value must be a string")
        if unknown := set(table) - _PDU_KEYS:
            raise ConfigError(f"{where}: unknown keys {', '.join(sorted(unknown))}")
        if missing := {"name", "url"} - set(table):
            raise ConfigError(f"{where}: missing {', '.join(sorted(missing))}")
        name = table["name"]
        if not _NAME.fullmatch(name):
            raise ConfigError(f"{where}: name may only contain letters, digits, '_', '.', '-'")
        if any(target.name == name for target in targets):
            raise ConfigError(f"{where}: name {name!r} is used twice")
        _check_url(table["url"], f"{where}: url")
        if ("username" in table) != ("password_file" in table):
            raise ConfigError(f"{where}: username and password_file go together")

        if table.get("username") == "":
            raise ConfigError(f"{where}: username is empty")

        password = None
        if "password_file" in table:
            password = _read_secret(os.path.join(base, table["password_file"]), "password file")
        targets.append(
            Target(name, table["url"], table.get("username"), password, table.get("host_id"))
        )
    return targets


def _pairs(text: str, variable: str) -> dict[str, str]:
    pairs = {}
    for entry in filter(None, (part.strip() for part in text.split(","))):
        key, separator, value = entry.partition("=")
        if not separator or not key.strip():
            raise ConfigError(f"{variable} must be key=value,...")
        pairs[key.strip()] = unquote(value.strip())
    return pairs


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def otlp_settings(settings: Mapping[str, str]) -> OtlpSettings | None:
    """Read the OTEL_EXPORTER_OTLP_* variables. None means no endpoint is set."""
    url = settings.get("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT")
    if not url:
        base = settings.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        if not base:
            return None
        url = base.rstrip("/") + "/v1/metrics"
    _check_url(url, "the OTLP endpoint")

    variable = "OTEL_EXPORTER_OTLP_METRICS_HEADERS"
    if not settings.get(variable):
        variable = "OTEL_EXPORTER_OTLP_HEADERS"
    headers = _pairs(settings.get(variable, ""), variable)

    if token_file := settings.get("INTELLINETPDU_OTLP_TOKEN_FILE"):
        token = _read_secret(token_file, "token file")
        if not _TOKEN.fullmatch(token):
            raise ConfigError(f"token file {token_file} must hold one token without spaces")
        headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
        headers["Authorization"] = f"Bearer {token}"
        parts = urlsplit(url)
        if parts.scheme == "http" and not _is_loopback(parts.hostname):
            log.warning("the OTLP token is sent unencrypted to %s", parts.hostname)

    try:
        timeout = float(settings.get("OTEL_EXPORTER_OTLP_TIMEOUT") or 10000) / 1000
    except ValueError:
        timeout = 0
    if not (math.isfinite(timeout) and timeout > 0):
        raise ConfigError("OTEL_EXPORTER_OTLP_TIMEOUT must be a positive number of milliseconds")

    attributes = _pairs(settings.get("OTEL_RESOURCE_ATTRIBUTES", ""), "OTEL_RESOURCE_ATTRIBUTES")
    service_name = attributes.pop("service.name", SERVICE_NAME)
    service_name = settings.get("OTEL_SERVICE_NAME") or service_name
    return OtlpSettings(url, headers, timeout, service_name, attributes)


def _topic_prefix(settings: Mapping[str, str], variable: str, default: str) -> str:
    prefix = settings.get(variable) or default
    if not prefix or prefix.startswith("/") or prefix.endswith("/") or re.search(r"[+#]", prefix):
        raise ConfigError(f"{variable} must be a topic without '+', '#' or a leading/trailing '/'")
    return prefix


def mqtt_settings(settings: Mapping[str, str], url: str | None = None) -> MqttSettings | None:
    """Read the INTELLINETPDU_MQTT_* variables. `url` (from --mqtt) wins. None: MQTT is off."""
    url = url or settings.get("INTELLINETPDU_MQTT_URL")
    if not url:
        return None
    _check_url(url, "the MQTT URL", ("mqtt", "mqtts"))
    parts = urlsplit(url)
    if parts.username or parts.password:
        raise ConfigError("the MQTT URL must not contain credentials; use the USERNAME variable")
    tls = parts.scheme == "mqtts"

    username = settings.get("INTELLINETPDU_MQTT_USERNAME") or None
    password = settings.get("INTELLINETPDU_MQTT_PASSWORD") or None
    password_file = settings.get("INTELLINETPDU_MQTT_PASSWORD_FILE")
    if password and password_file:
        raise ConfigError("set only one of INTELLINETPDU_MQTT_PASSWORD and ..._PASSWORD_FILE")
    if password_file:
        password = _read_secret(password_file, "MQTT password file")
    if bool(username) != bool(password):
        raise ConfigError("INTELLINETPDU_MQTT_USERNAME and the MQTT password go together")
    return MqttSettings(
        parts.hostname,
        parts.port or (8883 if tls else 1883),
        tls,
        username,
        password,
        _topic_prefix(settings, "INTELLINETPDU_MQTT_DISCOVERY_PREFIX", "homeassistant"),
        _topic_prefix(settings, "INTELLINETPDU_MQTT_TOPIC_PREFIX", "intellinetpdu"),
    )
