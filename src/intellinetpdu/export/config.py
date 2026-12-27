"""Which PDUs to watch, and where to send their readings."""

import functools
import ipaddress
import logging
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.metadata import version
from urllib.parse import unquote, urlsplit

log = logging.getLogger("intellinetpdu")

SERVICE_NAME = "intellinetpdu"
_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_TOKEN = re.compile(r"[\x21-\x7e]+")
_PDU_KEYS = {"name", "url", "username", "password", "password_file", "host_id", "control"}
INLINE_TOKEN_KEY = "_INTELLINETPDU_OTLP_TOKEN"  # set by the config file, not a public variable


class ConfigError(Exception):
    """The exporter is configured wrongly. The message never contains a secret."""


@functools.cache
def package_version() -> str:
    return version("intellinetpdu")


@dataclass(frozen=True)
class Target:
    name: str
    url: str = field(repr=False)  # may carry a password
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    host_id: str | None = None
    control: bool = False  # may its outlets be switched over MQTT

    @property
    def has_credentials(self) -> bool:
        return bool(self.username and self.password)


@dataclass(frozen=True)
class OtlpSettings:
    url: str = field(repr=False)  # full metrics URL; may carry a password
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


def check_url(url: str, what: str, schemes: tuple[str, ...] = ("http", "https")) -> None:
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
    check_url(url, "the PDU URL")
    name = urlsplit(url).netloc.rpartition("@")[2]
    return Target(name, url, username or None, password or None)


def parse_pdus(tables: object, where: str, base: str) -> list[Target]:
    """Validate decoded [[pdu]] tables. `where` prefixes errors; `base` holds password files."""
    if not isinstance(tables, list):
        raise ConfigError(f"{where}: pdu must be a list of [[pdu]] tables")
    targets: list[Target] = []
    for number, table in enumerate(tables, start=1):
        here = f"{where}, pdu {number}"
        if not isinstance(table, dict) or not all(
            isinstance(v, str) for k, v in table.items() if k != "control"
        ):
            raise ConfigError(f"{here}: every value must be a string")
        if unknown := set(table) - _PDU_KEYS:
            raise ConfigError(f"{here}: unknown keys {', '.join(sorted(unknown))}")
        if missing := {"name", "url"} - set(table):
            raise ConfigError(f"{here}: missing {', '.join(sorted(missing))}")
        name = table["name"]
        if not _NAME.fullmatch(name):
            raise ConfigError(f"{here}: name may only contain letters, digits, '_', '.', '-'")
        if any(target.name == name for target in targets):
            raise ConfigError(f"{here}: name {name!r} is used twice")
        check_url(table["url"], f"{here}: url")
        if "@" in urlsplit(table["url"]).netloc:
            # The client ignores them, and they would be a second place for a password.
            raise ConfigError(
                f"{here}: url must not contain credentials; use username and password"
            )
        if "password" in table and "password_file" in table:
            raise ConfigError(f"{here}: set only one of password and password_file")
        if ("username" in table) != ("password" in table or "password_file" in table):
            raise ConfigError(f"{here}: username and a password go together")
        if table.get("username") == "":
            raise ConfigError(f"{here}: username is empty")
        if table.get("password") == "":
            raise ConfigError(f"{here}: password is empty")

        control = table.get("control", False)
        if not isinstance(control, bool):
            raise ConfigError(f"{here}: control must be true or false")
        if control and "username" not in table:
            raise ConfigError(f"{here}: control needs username and a password")

        password = table.get("password")
        if "password_file" in table:
            password = _read_secret(os.path.join(base, table["password_file"]), "password file")
        targets.append(
            Target(
                name,
                table["url"],
                table.get("username"),
                password,
                table.get("host_id"),
                control,
            )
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
    check_url(url, "the OTLP endpoint")

    variable = "OTEL_EXPORTER_OTLP_METRICS_HEADERS"
    if not settings.get(variable):
        variable = "OTEL_EXPORTER_OTLP_HEADERS"
    headers = _pairs(settings.get(variable, ""), variable)

    token_file = settings.get("INTELLINETPDU_OTLP_TOKEN_FILE")
    if token_file or settings.get(INLINE_TOKEN_KEY):
        if token_file:
            token = _read_secret(token_file, "token file")
            if not _TOKEN.fullmatch(token):
                raise ConfigError(f"token file {token_file} must hold one token without spaces")
        else:
            token = settings[INLINE_TOKEN_KEY]
            if not _TOKEN.fullmatch(token):
                raise ConfigError("the OTLP token must be one token without spaces")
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
    check_url(url, "the MQTT URL", ("mqtt", "mqtts"))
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
