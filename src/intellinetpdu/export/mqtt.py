"""Publish a PDU's readings to an MQTT broker, with Home Assistant discovery."""

import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable

import paho.mqtt.client as paho

from ..models import Status
from .config import ConfigError, MqttSettings
from .identity import Identity

log = logging.getLogger("intellinetpdu")

Message = tuple[str, str, bool]  # topic, payload, retain

OUTLETS = range(1, 9)
# State key, entity name, device class, unit.
SENSORS = (
    ("current", "Current", "current", "A"),
    ("temperature", "Temperature", "temperature", "°C"),
    ("humidity", "Humidity", "humidity", "%"),
)


def bridge_topic(settings: MqttSettings) -> str:
    return f"{settings.topic_prefix}/bridge/status"


def availability_topic(settings: MqttSettings, name: str) -> str:
    return f"{settings.topic_prefix}/{name}/availability"


def state_topic(settings: MqttSettings, name: str) -> str:
    return f"{settings.topic_prefix}/{name}/state"


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def state_message(settings: MqttSettings, name: str, status: Status) -> Message:
    state: dict[str, object] = {
        "current": status.current,
        "temperature": status.temperature,
        "humidity": status.humidity,
        "alarm": status.alarm,
    }
    for number in OUTLETS:
        state[f"outlet_{number}"] = "ON" if status.outlets.get(number) else "OFF"
    return state_topic(settings, name), _json(state), True


def _device(name: str, identity: Identity | None) -> dict[str, object]:
    device: dict[str, object] = {
        "identifiers": [f"intellinetpdu_{_node_id(name)}"],
        "name": name,
        "manufacturer": "Intellinet",
    }
    if identity:
        if identity.mac:
            device["connections"] = [["mac", identity.mac.replace("-", ":").lower()]]
        if identity.model:
            device["model"] = identity.model
        if identity.firmware:
            device["sw_version"] = identity.firmware
    return device


def _template(key: str) -> str:
    # A null reading renders as "None", which Home Assistant shows as unknown.
    return f"{{{{ value_json.{key} }}}}"


def _node_id(name: str) -> str:
    """Home Assistant only accepts letters, digits, '_' and '-' in discovery topics and IDs."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def check_unique_node_ids(names: list[str]) -> None:
    """Different names must stay different once made safe, or two PDUs share one device."""
    seen: dict[str, str] = {}
    for name in names:
        if (other := seen.setdefault(_node_id(name), name)) != name:
            raise ConfigError(
                f"PDU names {other!r} and {name!r} give the same Home Assistant ID; rename one"
            )


def discovery_messages(
    settings: MqttSettings, name: str, identity: Identity | None
) -> list[Message]:
    """Retained config messages that make Home Assistant create this PDU's entities."""
    common = {
        "state_topic": state_topic(settings, name),
        "availability": [
            {"topic": bridge_topic(settings)},
            {"topic": availability_topic(settings, name)},
        ],
        "availability_mode": "all",
        "device": _device(name, identity),
    }
    entities: list[tuple[str, str, dict[str, object]]] = [
        (
            "sensor",
            key,
            {
                "name": title,
                "device_class": device_class,
                "unit_of_measurement": unit,
                "state_class": "measurement",
                "value_template": _template(key),
            },
        )
        for key, title, device_class, unit in SENSORS
    ]
    entities.append(("sensor", "alarm", {"name": "Alarm", "value_template": _template("alarm")}))
    for number in OUTLETS:
        outlet = {
            "name": f"Outlet {number}",
            "payload_on": "ON",
            "payload_off": "OFF",
            "value_template": _template(f"outlet_{number}"),
        }
        entities.append(("binary_sensor", f"outlet_{number}", outlet))
    node = _node_id(name)
    return [
        (
            f"{settings.discovery_prefix}/{component}/{node}/{key}/config",
            _json({"unique_id": f"intellinetpdu_{node}_{key}", **entity, **common}),
            True,
        )
        for component, key, entity in entities
    ]


def default_factory() -> paho.Client:
    return paho.Client(
        paho.CallbackAPIVersion.VERSION2, client_id=f"intellinetpdu-{secrets.token_hex(4)}"
    )


class MqttPublisher:
    """One broker connection shared by all PDUs. Never raises on a broker problem."""

    def __init__(
        self, settings: MqttSettings, client_factory: Callable[[], paho.Client] = default_factory
    ):
        self._settings = settings
        self._client = client_factory()
        self._lock = threading.Lock()
        self._connected = threading.Event()
        self._refused: str | None = None
        self._discovered: dict[str, Identity | None] = {}
        self._availability: dict[str, str] = {}  # last value sent per PDU
        self._pending: list = []  # messages the broker has not acknowledged yet, under _lock

    def start(self, wait: float = 3.0) -> bool:
        """Begin connecting. Waits up to `wait` seconds; True if connected by then."""
        settings, client = self._settings, self._client
        if settings.username and settings.password:
            client.username_pw_set(settings.username, settings.password)
        if settings.tls:
            client.tls_set()
        client.will_set(bridge_topic(settings), "offline", qos=1, retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.connect_async(settings.host, settings.port)
        client.loop_start()
        return self._connected.wait(wait)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            self._refused = str(reason_code)
            log.debug("MQTT broker refused the connection: %s", self._refused)
            return
        self._refused = None
        with self._lock:
            self._discovered.clear()  # a restarted broker may have lost the retained messages
            self._availability.clear()
        self._send((bridge_topic(self._settings), "online", True))
        self._connected.set()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self._connected.clear()

    def _send(self, message: Message) -> bool:
        topic, payload, retain = message
        info = self._client.publish(topic, payload, qos=1, retain=retain)
        if info.rc != paho.MQTT_ERR_SUCCESS:
            return False
        with self._lock:
            self._pending = [other for other in self._pending if not other.is_published()]
            self._pending.append(info)
        return True

    @property
    def refusal(self) -> str | None:
        """Why the broker refused the last connection, or None."""
        return self._refused

    def _not_connected(self) -> str:
        return f"not connected ({self._refused})" if self._refused else "not connected"

    def _send_all(self, messages: list[Message]) -> str | None:
        if not self._connected.is_set():
            return self._not_connected()
        try:
            if not all([self._send(message) for message in messages]):
                return "publish failed"
        except Exception as error:  # the message could carry a secret: report the type only
            return type(error).__name__
        return None

    def _availability_changes(self, name: str, value: str) -> list[Message]:
        """The availability message, unless the broker already holds this value. Locked."""
        if self._availability.get(name) == value:
            return []
        self._availability[name] = value
        return [(availability_topic(self._settings, name), value, True)]

    def _forget(self, name: str) -> None:
        """After a failed send: repeat everything for this PDU next time."""
        with self._lock:
            self._discovered.pop(name, None)
            self._availability.pop(name, None)

    def publish_status(self, name: str, status: Status, identity: Identity | None) -> str | None:
        """Publish one good reading. None on success, else a short error."""
        with self._lock:
            messages = self._availability_changes(name, "online")
            if name not in self._discovered or self._discovered[name] != identity:
                messages += discovery_messages(self._settings, name, identity)
                self._discovered[name] = identity
        messages.append(state_message(self._settings, name, status))
        error = self._send_all(messages)
        if error:
            self._forget(name)
        return error

    def publish_unavailable(self, name: str) -> str | None:
        """Mark one PDU unavailable, for example when it could not be read."""
        with self._lock:
            messages = self._availability_changes(name, "offline")
        error = self._send_all(messages)
        if error:
            self._forget(name)
        return error

    def close(self, timeout: float = 3.0) -> None:
        """Say the bridge is going away, wait for every message to be delivered, and disconnect."""
        deadline = time.monotonic() + timeout
        if self._connected.is_set():
            try:
                self._send((bridge_topic(self._settings), "offline", True))
            except Exception as error:
                log.debug("MQTT close: %s", type(error).__name__)
            with self._lock:
                pending = list(self._pending)
            for info in pending:
                try:
                    info.wait_for_publish(max(0.0, deadline - time.monotonic()))
                except Exception as error:  # one failed message must not skip the others
                    log.debug("MQTT close: %s", type(error).__name__)
        self._client.disconnect()
        self._client.loop_stop()
