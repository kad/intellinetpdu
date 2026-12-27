"""Home Assistant MQTT messages and the publisher."""

import dataclasses
import json
import re
from types import SimpleNamespace

import paho.mqtt.client as paho
import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from intellinetpdu.export.config import ConfigError, MqttSettings
from intellinetpdu.export.identity import Identity
from intellinetpdu.export.mqtt import (
    OUTLETS,
    Features,
    MqttPublisher,
    availability_topic,
    bridge_topic,
    check_unique_node_ids,
    default_factory,
    discovery_messages,
    state_message,
    state_topic,
)
from intellinetpdu.models import Status, Thresholds

SETTINGS = MqttSettings("broker", 1883, False, None, None, "homeassistant", "intellinetpdu")
STATUS = Status(
    current=0.9,
    temperature=36.0,
    humidity=17.0,
    alarm="normal",
    outlets={n: n not in (4, 8) for n in OUTLETS},
)
IDENTITY = Identity(
    mac="00-04-A3-00-1E-5A", ip="10.0.0.2", model="163682", firmware="1.0", location="rack"
)


def configs(identity=None):
    return {
        topic: json.loads(payload)
        for topic, payload, retain in discovery_messages(SETTINGS, "rack1", identity)
        if retain and payload
    }


def test_topics():
    assert state_topic(SETTINGS, "rack1") == "intellinetpdu/rack1/state"
    assert availability_topic(SETTINGS, "rack1") == "intellinetpdu/rack1/availability"
    assert bridge_topic(SETTINGS) == "intellinetpdu/bridge/status"


def test_state_message():
    topic, payload, retain = state_message(SETTINGS, "rack1", STATUS)
    assert (topic, retain) == ("intellinetpdu/rack1/state", True)
    assert json.loads(payload) == {
        "current": 0.9,
        "temperature": 36.0,
        "humidity": 17.0,
        "alarm": "normal",
        **{f"outlet_{n}": "OFF" if n in (4, 8) else "ON" for n in OUTLETS},
    }


def test_unknown_alarm_passes_through():
    status = Status(0.9, 36.0, 17.0, "newkind", {})
    assert json.loads(state_message(SETTINGS, "rack1", status)[1])["alarm"] == "newkind"


def test_discovery_entities():
    found = configs()
    assert len(found) == 12
    for topic, config in found.items():
        component, node, object_id = topic.split("/")[1:4]
        assert topic.startswith("homeassistant/") and topic.endswith("/config")
        assert node == "rack1"
        assert config["unique_id"] == f"intellinetpdu_rack1_{object_id}"
        assert config["state_topic"] == "intellinetpdu/rack1/state"
        assert config["availability"] == [
            {"topic": "intellinetpdu/bridge/status"},
            {"topic": "intellinetpdu/rack1/availability"},
        ]
        assert config["availability_mode"] == "all"
        assert config["device"]["identifiers"] == ["intellinetpdu_rack1"]
        assert "command_topic" not in config
        assert component in ("sensor", "binary_sensor")
    current = found["homeassistant/sensor/rack1/current/config"]
    assert (current["device_class"], current["unit_of_measurement"]) == ("current", "A")
    assert current["state_class"] == "measurement"
    temperature = found["homeassistant/sensor/rack1/temperature/config"]
    assert (temperature["device_class"], temperature["unit_of_measurement"]) == (
        "temperature",
        "°C",
    )
    humidity = found["homeassistant/sensor/rack1/humidity/config"]
    assert (humidity["device_class"], humidity["unit_of_measurement"]) == ("humidity", "%")
    assert "device_class" not in found["homeassistant/sensor/rack1/alarm/config"]
    for number in OUTLETS:
        outlet = found[f"homeassistant/binary_sensor/rack1/outlet_{number}/config"]
        assert outlet["name"] == f"Outlet {number}"
        assert (outlet["payload_on"], outlet["payload_off"]) == ("ON", "OFF")


def test_discovery_without_identity_has_name_only():
    device = configs()["homeassistant/sensor/rack1/current/config"]["device"]
    assert device["name"] == "rack1"
    assert not {"connections", "sw_version", "model"} & set(device)


def test_discovery_with_identity():
    device = configs(IDENTITY)["homeassistant/sensor/rack1/current/config"]["device"]
    assert device["connections"] == [["mac", "00:04:a3:00:1e:5a"]]
    assert (device["model"], device["sw_version"]) == ("163682", "1.0")
    assert device["manufacturer"] == "Intellinet"


@pytest.mark.parametrize("key", ["current", "temperature", "humidity"])
def test_missing_values_are_null_in_state_and_plain_in_template(key):
    # Home Assistant maps the text "None" to an unknown state; any other text is an error
    # for a numeric sensor.
    template = configs()[f"homeassistant/sensor/rack1/{key}/config"]["value_template"]
    assert template == f"{{{{ value_json.{key} }}}}"
    state = json.loads(state_message(SETTINGS, "rack1", Status(None, None, None, "normal", {}))[1])
    assert state[key] is None


@pytest.mark.parametrize("name", ["192.168.1.50", "pdu.lan:8080", "rack1.pdu"])
def test_discovery_topics_and_ids_are_safe_for_home_assistant(name):
    pattern = re.compile(r"homeassistant/(\w+)/([a-zA-Z0-9_-]+)/([a-zA-Z0-9_-]+)/config")
    messages = discovery_messages(SETTINGS, name, None)
    messages = [message for message in messages if message[1]]
    assert len(messages) == 12
    for topic, payload, _ in messages:
        assert pattern.fullmatch(topic), topic
        config = json.loads(payload)
        assert re.fullmatch(r"[a-zA-Z0-9_-]+", config["unique_id"])
        assert config["device"]["name"] == name
        assert config["state_topic"] == f"intellinetpdu/{name}/state"


# --- publisher ---

SUCCESS = ReasonCode(PacketTypes.CONNACK, "Success")
REFUSED = ReasonCode(PacketTypes.CONNACK, "Not authorized")
PASSWORD = "pw-never-logged"


class FakeInfo:
    def __init__(self, rc=0):
        self.rc = rc
        self.published = False
        self.waited = False
        self.wait_error = None

    def is_published(self):
        return self.published

    def wait_for_publish(self, timeout=None):
        self.waited = True
        if self.wait_error:
            raise self.wait_error


class FakeClient:
    def __init__(self, connects=True):
        self.connects = connects
        self.calls = []
        self.published = []  # (topic, payload, retain)
        self.infos = []
        self.fail_with = None
        self.on_connect = None
        self.on_disconnect = None
        self.on_message = None
        self.subscribed = []

    def subscribe(self, topic, qos=0, options=None):
        self.subscribed.append(topic)
        self.subscribe_options = options

    def deliver(self, topic, payload, retain=False):
        self.on_message(self, None, SimpleNamespace(topic=topic, payload=payload, retain=retain))

    def username_pw_set(self, username, password):
        self.calls.append(("username_pw_set", username, password))

    def tls_set(self):
        self.calls.append(("tls_set",))

    def will_set(self, topic, payload, qos=0, retain=False):
        self.calls.append(("will_set", topic, payload, retain))

    def connect_async(self, host, port):
        self.calls.append(("connect_async", host, port))

    def loop_start(self):
        self.calls.append(("loop_start",))
        if self.connects:
            self.connect()

    def connect(self, code=SUCCESS):
        self.on_connect(self, None, None, code, None)

    def loop_stop(self):
        self.calls.append(("loop_stop",))

    def disconnect(self):
        self.calls.append(("disconnect",))

    def publish(self, topic, payload, qos=0, retain=False):
        if self.fail_with:
            raise self.fail_with
        self.published.append((topic, payload, retain))
        info = FakeInfo()
        self.infos.append(info)
        return info


def make_publisher(settings=SETTINGS, **kwargs):
    client = FakeClient(**kwargs)
    return MqttPublisher(settings, lambda: client), client


def topics(client):
    return [topic for topic, _, _ in client.published]


def test_start_sets_credentials_tls_and_will():
    settings = MqttSettings("b", 8883, True, "ha", PASSWORD, "homeassistant", "intellinetpdu")
    publisher, client = make_publisher(settings)
    assert publisher.start() is True
    assert ("username_pw_set", "ha", PASSWORD) in client.calls
    assert ("tls_set",) in client.calls
    assert ("will_set", "intellinetpdu/bridge/status", "offline", True) in client.calls
    assert ("connect_async", "b", 8883) in client.calls


def test_plain_connection_without_credentials_sets_neither():
    publisher, client = make_publisher()
    publisher.start()
    assert not {"username_pw_set", "tls_set"} & {call[0] for call in client.calls}


def test_connect_publishes_bridge_online():
    publisher, client = make_publisher()
    publisher.start()
    assert client.published == [("intellinetpdu/bridge/status", "online", True)]


def test_start_gives_up_waiting_when_broker_is_down():
    publisher, _ = make_publisher(connects=False)
    assert publisher.start(wait=0.05) is False


def test_publish_status_sends_availability_discovery_state_once():
    publisher, client = make_publisher()
    publisher.start()
    client.published.clear()
    assert publisher.publish_status("rack1", STATUS, None) is None
    sent = topics(client)
    assert sent[0] == "intellinetpdu/rack1/availability"
    assert sent[-1] == "intellinetpdu/rack1/state"
    assert sum(t.endswith("/config") for t, p, _ in client.published if p) == 12
    client.published.clear()
    assert publisher.publish_status("rack1", STATUS, None) is None
    assert topics(client) == ["intellinetpdu/rack1/state"]


def test_discovery_repeated_after_identity_change_and_reconnect():
    publisher, client = make_publisher()
    publisher.start()
    publisher.publish_status("rack1", STATUS, None)
    client.published.clear()
    publisher.publish_status("rack1", STATUS, IDENTITY)
    assert sum(t.endswith("/config") for t, p, _ in client.published if p) == 12
    client.published.clear()
    client.connect()
    publisher.publish_status("rack1", STATUS, IDENTITY)
    assert sum(t.endswith("/config") for t, p, _ in client.published if p) == 12


def test_not_connected_returns_error_without_raising():
    publisher, client = make_publisher(connects=False)
    publisher.start(wait=0)
    assert publisher.publish_status("rack1", STATUS, None) == "not connected"
    assert publisher.publish_unavailable("rack1") == "not connected"
    assert client.published == []


def test_refused_connection_names_the_reason_only():
    publisher, client = make_publisher(connects=False)
    publisher.start(wait=0)
    client.connect(REFUSED)
    error = publisher.publish_status("rack1", STATUS, None)
    assert error == "not connected (Not authorized)"


def test_disconnect_makes_publishing_fail_until_reconnect():
    publisher, client = make_publisher()
    publisher.start()
    client.on_disconnect(client, None, None, SUCCESS, None)
    assert publisher.publish_status("rack1", STATUS, None) == "not connected"
    client.connect()
    assert publisher.publish_status("rack1", STATUS, None) is None


def test_unavailable_publishes_offline_and_no_state():
    publisher, client = make_publisher()
    publisher.start()
    client.published.clear()
    assert publisher.publish_unavailable("rack1") is None
    assert client.published == [("intellinetpdu/rack1/availability", "offline", True)]


def test_publish_error_is_returned_not_raised_and_hides_secrets():
    publisher, client = make_publisher()
    publisher.start()
    client.fail_with = RuntimeError(PASSWORD)
    error = publisher.publish_status("rack1", STATUS, None)
    assert error == "RuntimeError"
    assert PASSWORD not in error


def test_close_publishes_bridge_offline_and_disconnects():
    publisher, client = make_publisher()
    publisher.start()
    client.published.clear()
    publisher.close()
    assert client.published == [("intellinetpdu/bridge/status", "offline", True)]
    assert [c[0] for c in client.calls][-2:] == ["disconnect", "loop_stop"]


def test_availability_is_sent_only_when_it_changes():
    publisher, client = make_publisher()
    publisher.start()
    availability = "intellinetpdu/rack1/availability"
    for call in (
        lambda: publisher.publish_unavailable("rack1"),
        lambda: publisher.publish_unavailable("rack1"),
        lambda: publisher.publish_status("rack1", STATUS, None),
        lambda: publisher.publish_status("rack1", STATUS, None),
        lambda: publisher.publish_unavailable("rack1"),
    ):
        assert call() is None
    sent = [payload for topic, payload, _ in client.published if topic == availability]
    assert sent == ["offline", "online", "offline"]


def test_availability_is_repeated_after_reconnect_and_after_a_failed_send():
    publisher, client = make_publisher()
    publisher.start()
    publisher.publish_unavailable("rack1")
    client.published.clear()
    client.connect()
    publisher.publish_unavailable("rack1")
    assert topics(client) == ["intellinetpdu/bridge/status", "intellinetpdu/rack1/availability"]
    client.published.clear()
    client.fail_with = RuntimeError("boom")
    publisher.publish_status("rack1", STATUS, None)
    client.fail_with = None
    publisher.publish_status("rack1", STATUS, None)
    assert "intellinetpdu/rack1/availability" in topics(client)


def test_names_that_share_a_home_assistant_id_are_rejected():
    check_unique_node_ids(["rack.1", "rack-1", "rack_2"])
    with pytest.raises(ConfigError) as error:
        check_unique_node_ids(["rack.1", "rack_1"])
    assert "rack.1" in str(error.value) and "rack_1" in str(error.value)


def test_refusal_reason_is_available_after_a_refused_connection():
    publisher, client = make_publisher(connects=False)
    publisher.start(wait=0)
    assert publisher.refusal is None
    client.connect(REFUSED)
    assert publisher.refusal == "Not authorized"
    client.connect()
    assert publisher.refusal is None


def test_close_waits_for_every_unpublished_message_not_just_the_newest():
    publisher, client = make_publisher()
    publisher.start()
    for number in range(8):  # 8 PDUs send well over 64 messages
        publisher.publish_status(f"rack{number}", STATUS, None)
    assert len(client.infos) > 64
    publisher.close()
    assert all(info.waited for info in client.infos)


def test_close_skips_messages_the_broker_has_already_acknowledged():
    publisher, client = make_publisher()
    publisher.start()
    for info in client.infos:
        info.published = True
    publisher.publish_status("rack1", STATUS, None)
    publisher.close()
    done = [info for info in client.infos if info.published]
    assert done and not any(info.waited for info in done)
    assert all(info.waited for info in client.infos if not info.published)


def test_close_keeps_waiting_after_one_message_failed():
    publisher, client = make_publisher()
    publisher.start()
    publisher.publish_status("rack1", STATUS, None)
    client.infos[1].wait_error = RuntimeError("Message publish failed")
    publisher.close()
    assert all(info.waited for info in client.infos)


LIMITS = Thresholds(14, 16, 250, 300, 5, 40, 80)
NAMES = ("NAS", "", "c", "d", "e", "f", "g", "h")


def found(identity=None, features=Features()):  # noqa: B008 - frozen, so safe to share
    return {
        topic: json.loads(payload) if payload else None
        for topic, payload, _ in discovery_messages(SETTINGS, "Rack1", identity, features)
    }


def test_outlet_names_and_stable_ids():
    entities = found(features=Features(True, True, NAMES))
    for component in ("binary_sensor", "switch"):
        first = entities[f"homeassistant/{component}/Rack1/outlet_1/config"]
        assert first["name"] == "NAS"
        assert first["default_entity_id"] == f"{component}.rack1_outlet_1"
        assert entities[f"homeassistant/{component}/Rack1/outlet_2/config"]["name"] == "Outlet 2"
    switch = entities["homeassistant/switch/Rack1/outlet_1/config"]
    assert switch["command_topic"] == "intellinetpdu/Rack1/outlet/1/set"
    assert (switch["optimistic"], switch["retain"]) == (False, False)
    assert (switch["state_on"], switch["state_off"]) == ("ON", "OFF")


@pytest.mark.parametrize(("control", "expected"), [(False, [None] * 8), (None, [])])
def test_switches_cleared_or_left_alone(control, expected):
    entities = found(features=Features(control=control))
    assert [v for t, v in entities.items() if "/switch/" in t] == expected
    assert sum("/binary_sensor/" in t for t in entities) == 8


def test_diagnostics():
    identity = dataclasses.replace(IDENTITY, limits=LIMITS)
    entities = found(identity, Features(credentials=True))
    mac = entities["homeassistant/sensor/Rack1/mac/config"]
    assert mac["entity_category"] == "diagnostic" and "state_class" not in mac
    overload = entities["homeassistant/sensor/Rack1/voltage_overload/config"]
    assert overload["unit_of_measurement"] == "V"
    state = json.loads(state_message(SETTINGS, "Rack1", STATUS, identity)[1])
    assert (state["mac"], state["firmware"], state["voltage_overload"]) == (
        identity.mac,
        "1.0",
        300,
    )


def test_diagnostics_cleared_only_without_credentials():
    topic = "homeassistant/sensor/Rack1/mac/config"
    assert found()[topic] is None
    assert topic not in found(features=Features(credentials=True))


def test_rename_republishes_discovery():
    publisher, client = make_publisher()
    publisher.start()
    publisher.publish_status("rack1", STATUS, None, Features(names=("a",) * 8))
    client.published.clear()
    publisher.publish_status("rack1", STATUS, None, Features(names=("b",) * 8))
    assert any(t.endswith("/config") for t in topics(client))


def listening():
    publisher, client = make_publisher()
    publisher.start()
    got = []
    publisher.listen("rack1", lambda outlet, on: got.append((outlet, on)))
    return client, got


def test_subscribes_now_and_after_reconnect():
    client, _ = listening()
    assert client.subscribed == ["intellinetpdu/rack1/outlet/+/set"]
    client.connect()
    assert client.subscribed == ["intellinetpdu/rack1/outlet/+/set"] * 2


def test_commands_reach_the_handler():
    client, got = listening()
    client.deliver("intellinetpdu/rack1/outlet/3/set", b"ON")
    client.deliver("intellinetpdu/rack1/outlet/8/set", b"OFF")
    assert got == [(3, True), (8, False)]


@pytest.mark.parametrize(
    ("topic", "payload", "retain"),
    [
        ("intellinetpdu/rack1/outlet/3/set", b"ON", True),
        ("intellinetpdu/rack1/outlet/3/set", b"on", False),
        ("intellinetpdu/rack1/outlet/3/set", b"", False),
        ("intellinetpdu/rack1/outlet/9/set", b"ON", False),
        ("intellinetpdu/rack1/outlet/03/set", b"ON", False),
        ("intellinetpdu/rack2/outlet/3/set", b"ON", False),
        ("other/rack1/outlet/3/set", b"ON", False),
    ],
)
def test_ignored_commands(topic, payload, retain):
    client, got = listening()
    client.deliver(topic, payload, retain)
    assert got == []


def test_a_failing_handler_does_not_break_the_connection(caplog):
    publisher, client = make_publisher()
    publisher.start()

    def broken(outlet, on):
        raise RuntimeError(PASSWORD)

    publisher.listen("rack1", broken)
    client.deliver("intellinetpdu/rack1/outlet/1/set", b"ON")
    assert "RuntimeError" in caplog.text and PASSWORD not in caplog.text


def test_listening_while_the_connection_completes_still_subscribes():
    publisher, client = make_publisher(connects=False)
    publisher.start(wait=0)
    send = client.publish

    def publish(topic, payload, qos=0, retain=False):
        # "online" goes out after the subscriptions and before the publisher counts as connected.
        publisher.listen("rack1", lambda outlet, on: None)
        return send(topic, payload, qos, retain)

    client.publish = publish
    client.connect()
    assert "intellinetpdu/rack1/outlet/+/set" in client.subscribed


def test_commands_ask_the_broker_to_keep_the_retain_flag():
    # Without this a broker clears the flag on a retained publish to an existing subscription.
    client, _ = listening()
    assert client.subscribe_options.retainAsPublished is True
    assert client.subscribe_options.QoS == 1


@pytest.mark.parametrize(("commands", "protocol"), [(False, paho.MQTTv311), (True, paho.MQTTv5)])
def test_mqtt_5_is_used_only_to_receive_commands(commands, protocol):
    assert default_factory(commands).protocol == protocol


def test_listening_works_with_a_real_client():
    publisher = MqttPublisher(SETTINGS, commands=True)
    publisher.listen("rack1", lambda outlet, on: None)  # not connected: must not raise


def test_diagnostics_that_disappear_are_cleared():
    # The identity was read, but the thresholds page no longer is.
    entities = found(IDENTITY, Features(credentials=True))
    assert entities["homeassistant/sensor/Rack1/voltage_overload/config"] is None
    assert entities["homeassistant/sensor/Rack1/mac/config"] is not None
