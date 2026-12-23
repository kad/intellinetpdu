"""OTLP/HTTP with JSON encoding: just enough of it to send gauges and sums."""

import logging
import time
from urllib.parse import unquote, unquote_plus, urlsplit

import requests

from .._auth import no_auth
from .config import OtlpSettings, package_version
from .detail import cause_chain
from .metrics import Point

log = logging.getLogger("intellinetpdu")

_CUMULATIVE = 2


class PushError(Exception):
    """A push failed. The message and `detail` are safe to log."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail or message


def _value(value: object) -> dict:
    if isinstance(value, list):
        return {"arrayValue": {"values": [_value(item) for item in value]}}
    if isinstance(value, int):
        return {"intValue": str(value)}
    return {"stringValue": str(value)}


def _attributes(items) -> list[dict]:
    return [{"key": key, "value": _value(value)} for key, value in items]


def encode(resource: dict[str, object], points: list[Point], time_ns: int, start_ns: int) -> dict:
    """An ExportMetricsServiceRequest for one resource. 64-bit integers are strings."""
    metrics: dict[str, dict] = {}
    for point in points:
        kind = "sum" if point.is_sum else "gauge"
        metric = metrics.get(point.name)
        if metric is None:
            data: dict = {"dataPoints": []}
            if point.is_sum:
                data |= {"aggregationTemporality": _CUMULATIVE, "isMonotonic": False}
            metric = metrics[point.name] = {
                "name": point.name,
                "unit": point.unit,
                kind: data,
            }
        entry: dict = {"timeUnixNano": str(time_ns), "attributes": _attributes(point.attributes)}
        if point.is_sum:
            entry["startTimeUnixNano"] = str(start_ns)
        if isinstance(point.value, int):
            entry["asInt"] = str(point.value)
        else:
            entry["asDouble"] = point.value
        metric[kind]["dataPoints"].append(entry)

    scope = {"name": "intellinetpdu", "version": package_version()}
    return {
        "resourceMetrics": [
            {
                "resource": {"attributes": _attributes(resource.items())},
                "scopeMetrics": [{"scope": scope, "metrics": list(metrics.values())}],
            }
        ]
    }


_MEDIA_TYPES = {"application/json", "application/x-protobuf", "text/plain", "text/html"}
_DEFAULT_PATH = {"", "v1", "metrics"}


def _secrets(settings: OtlpSettings) -> list[str]:
    """Everything configured that a server might echo: header values and URL components."""
    found: set[str] = set()
    for value in settings.headers.values():
        found.add(value)
        found.update(value.split())
    parts = urlsplit(settings.url)
    pieces = [parts.username, parts.password, parts.fragment, *parts.path.split("/")]
    pieces += [part for pair in parts.query.split("&") for part in pair.partition("=")[::2]]
    for piece in pieces:
        if piece and piece not in _DEFAULT_PATH:
            found.update((piece, unquote(piece), unquote_plus(piece)))
    # Any length: a short secret is still a secret. Longest first, so a part cannot split one.
    return sorted((v for v in found if v), key=len, reverse=True)


def _redact(text: str, secrets: list[str], limit: int = 300) -> str:
    """Server text for the log: secrets removed, then cut, then control characters escaped."""
    for secret in secrets:
        text = text.replace(secret, "***")
    shown = text[:limit].encode("unicode_escape").decode()
    return shown + ("..." if len(text) > limit else "")


def _media_type(header: str) -> str:
    """Only a known media type is repeated: the header's text is chosen by the server."""
    media = header.partition(";")[0].strip().lower()
    return media if media in _MEDIA_TYPES else "other" if media else "none"


def _shape(response: requests.Response) -> str:
    """What the reply contains, without repeating any of its text."""
    try:
        data = response.json()
    except ValueError:
        return "not JSON"
    if not isinstance(data, dict):
        return "JSON but not an object"
    partial = data.get("partialSuccess")
    if not isinstance(partial, dict):
        return f"JSON object without partialSuccess ({len(data)} keys)"
    rejected = partial.get("rejectedDataPoints")
    return (
        f"partialSuccess: rejected {rejected if isinstance(rejected, int) else 'not given'}"
        f", message {'yes' if partial.get('errorMessage') else 'no'}"
    )


def send(settings: OtlpSettings, body: dict) -> None:
    """POST one request. Raises PushError; nothing is retried or queued."""
    target = urlsplit(settings.url)  # host and port only: the rest may hold a secret
    secrets = _secrets(settings)
    started = time.monotonic()
    try:
        with requests.Session() as session:
            session.auth = no_auth  # netrc must not replace the configured token
            response = session.post(
                settings.url,
                json=body,
                headers=settings.headers,
                timeout=settings.timeout,
                allow_redirects=False,
            )
    except Exception as error:
        # requests quotes header values in some messages, so keep only the type.
        raise PushError(type(error).__name__, cause_chain(error)) from None

    log.debug(
        "push to %s answered HTTP %s in %.2f s",
        target.hostname + (f":{target.port}" if target.port else ""),
        response.status_code,
        time.monotonic() - started,
    )
    log.debug(
        "push reply: %s, %d bytes, %s",
        _media_type(response.headers.get("Content-Type", "")),
        len(response.content),
        _shape(response),
    )
    if not 200 <= response.status_code < 300:
        raise PushError(f"HTTP {response.status_code}")
    try:
        partial = response.json()["partialSuccess"]
        rejected = int(partial["rejectedDataPoints"])
    except (ValueError, KeyError, TypeError):
        return
    if rejected:
        raise PushError(f"rejected {rejected} points")
    message = partial.get("errorMessage") if isinstance(partial, dict) else None
    if message:  # the OTLP spec's way for a server to warn about accepted data
        log.warning(
            "collector accepted the push with a warning: %s", _redact(str(message), secrets)
        )
