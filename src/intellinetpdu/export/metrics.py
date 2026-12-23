"""Metric points, named after the OpenTelemetry hardware conventions where one fits."""

import math
import re
from dataclasses import dataclass

from ..models import Status, Thresholds

# OTel name -> the name the OTel to Prometheus translation gives it.
PROMETHEUS_NAMES = {
    "hw.host.ambient_temperature": "hw_host_ambient_temperature_celsius",
    "hw.status": "hw_status",
    "intellinetpdu.current": "intellinetpdu_current_amperes",
    "intellinetpdu.relative_humidity": "intellinetpdu_relative_humidity_ratio",
    "intellinetpdu.outlet.on": "intellinetpdu_outlet_on",
    "intellinetpdu.alarm": "intellinetpdu_alarm",
    "intellinetpdu.up": "intellinetpdu_up",
    "intellinetpdu.authorization": "intellinetpdu_authorization",
    "intellinetpdu.last_success.time": "intellinetpdu_last_success_time_seconds",
    "hw.temperature.limit": "hw_temperature_limit_celsius",
    "hw.voltage.limit": "hw_voltage_limit_volts",
    "intellinetpdu.current.limit": "intellinetpdu_current_limit_amperes",
    "intellinetpdu.relative_humidity.limit": "intellinetpdu_relative_humidity_limit_ratio",
}
ALARM_TYPES = (
    "normal",
    "curwarning",
    "curoverload",
    "volwarning",
    "voloverload",
    "tempwarning",
    "humwarning",
)


@dataclass(frozen=True)
class Point:
    name: str  # OTel name
    unit: str
    value: int | float
    attributes: tuple[tuple[str, str], ...]
    is_sum: bool = False  # a non-monotonic sum rather than a gauge


def _health(alarm: str) -> str:
    if alarm == "normal":
        return "ok"
    return "failed" if alarm.endswith("overload") else "degraded"


def build_points(
    hw_id: str,
    status: Status | None,
    last_success: float | None,
    limits: Thresholds | None = None,
    authorization: str | None = None,
) -> list[Point]:
    """Points for one PDU. A `status` of None means the last read failed.

    `limits` are the thresholds configured on the device, known only with its password.
    `authorization` is "ok", "failed" or "none" (no password given), or None if unknown.
    """
    base = (("hw.id", hw_id),)
    points: list[Point] = []

    def add(name, unit, value, *attributes, is_sum=False):
        if value is not None and math.isfinite(value):
            points.append(Point(name, unit, value, base + attributes, is_sum))

    add("intellinetpdu.up", "{state}", int(status is not None))
    add("intellinetpdu.last_success.time", "s", last_success)
    if authorization:
        for state in ("ok", "failed", "none"):
            attribute = ("intellinetpdu.authorization.state", state)
            add("intellinetpdu.authorization", "{state}", int(state == authorization), attribute)
    if status is None:
        return points

    add("hw.host.ambient_temperature", "Cel", status.temperature)
    add("intellinetpdu.current", "A", status.current)
    humidity = None if status.humidity is None else status.humidity / 100
    add("intellinetpdu.relative_humidity", "1", humidity)

    health = _health(status.alarm)
    for state in ("ok", "degraded", "failed"):
        add(
            "hw.status",
            "1",
            int(state == health),
            ("hw.type", "enclosure"),
            ("hw.state", state),
            is_sum=True,
        )
    for number, is_on in status.outlets.items():
        add("intellinetpdu.outlet.on", "{state}", int(is_on), ("intellinetpdu.outlet", str(number)))
    alarms = ALARM_TYPES if status.alarm in ALARM_TYPES else (*ALARM_TYPES, status.alarm)
    for alarm in alarms:
        add(
            "intellinetpdu.alarm",
            "{state}",
            int(alarm == status.alarm),
            ("intellinetpdu.alarm.type", alarm),
        )
    if limits:

        def add_limit(name, unit, limit_type, value, *attributes):
            add(name, unit, value, ("hw.limit_type", limit_type), *attributes)

        ambient = ("hw.sensor_location", "ambient")
        low, high = limits.temperature_low, limits.temperature_high
        add_limit("hw.temperature.limit", "Cel", "low.degraded", low, ambient)
        add_limit("hw.temperature.limit", "Cel", "high.degraded", high, ambient)
        add_limit("hw.voltage.limit", "V", "high.degraded", limits.voltage_warning)
        add_limit("hw.voltage.limit", "V", "high.critical", limits.voltage_overload)
        add_limit("intellinetpdu.current.limit", "A", "high.degraded", limits.current_warning)
        add_limit("intellinetpdu.current.limit", "A", "high.critical", limits.current_overload)
        humidity = limits.humidity_warning / 100
        add_limit("intellinetpdu.relative_humidity.limit", "1", "high.degraded", humidity)
    return points


def _label_name(key: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_]", "_", key)
    if name[:1].isdigit():
        return f"key_{name}"
    # Names starting with two underscores are reserved.
    return re.sub(r"^__+", "_", name)


def _sample(name: str, labels, value) -> str:
    merged: dict[str, list[tuple[str, str]]] = {}
    for key, label in labels:
        text = ",".join(map(str, label)) if isinstance(label, list) else str(label)
        merged.setdefault(_label_name(key), []).append((key, text))
    rendered = []
    for label_name, values in merged.items():
        # Keys that differ only in replaced characters share one label.
        text = ";".join(text for _, text in sorted(values))
        text = text.replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")
        rendered.append(f'{label_name}="{text}"')
    return f"{name}{{{','.join(rendered)}}} {value}"


def prometheus_text(pdus: list[tuple[dict[str, object], list[Point]]]) -> str:
    """Render (resource attributes, points) per PDU in the text format 0.0.4."""
    families: dict[str, list[str]] = {}
    for resource, points in pdus:
        info = families.setdefault("intellinetpdu_info", [])
        info.append(_sample("intellinetpdu_info", resource.items(), 1))
        for point in points:
            name = PROMETHEUS_NAMES[point.name]
            families.setdefault(name, []).append(_sample(name, point.attributes, point.value))
    lines = []
    for name, samples in families.items():
        lines += [f"# TYPE {name} gauge", *samples]
    return "".join(f"{line}\n" for line in lines)
