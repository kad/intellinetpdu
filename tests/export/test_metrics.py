"""Turning a reading into metric points and Prometheus text."""

import math

import pytest

from intellinetpdu import Status, Thresholds
from intellinetpdu.export.metrics import build_points, prometheus_text

OUTLETS = {n: n not in (4, 8) for n in range(1, 9)}


def status(current=0.9, temperature=36.0, humidity=17.0, alarm="normal"):
    return Status(current, temperature, humidity, alarm, OUTLETS)


def named(points, name):
    return [p for p in points if p.name == name]


def active(points, name, attribute):
    return [dict(p.attributes)[attribute] for p in named(points, name) if p.value == 1]


def test_points_for_a_good_reading():
    points = build_points("rack1", status(), 100.0)
    assert {(p.name, p.unit) for p in points} == {
        ("hw.host.ambient_temperature", "Cel"),
        ("hw.status", "1"),
        ("intellinetpdu.current", "A"),
        ("intellinetpdu.relative_humidity", "1"),
        ("intellinetpdu.outlet.on", "{state}"),
        ("intellinetpdu.alarm", "{state}"),
        ("intellinetpdu.up", "{state}"),
        ("intellinetpdu.last_success.time", "s"),
    }
    assert all(("hw.id", "rack1") in p.attributes for p in points)
    outlets = {
        dict(p.attributes)["intellinetpdu.outlet"]: p.value
        for p in named(points, "intellinetpdu.outlet.on")
    }
    assert (outlets["1"], outlets["4"], len(outlets)) == (1, 0, 8)
    assert named(points, "intellinetpdu.relative_humidity")[0].value == pytest.approx(0.17)
    assert [p.is_sum for p in named(points, "hw.status")] == [True] * 3
    assert not any(p.is_sum for p in points if p.name != "hw.status")


@pytest.mark.parametrize(
    ("alarm", "state"),
    [
        ("normal", "ok"),
        ("tempwarning", "degraded"),
        ("voloverload", "failed"),
        ("weird", "degraded"),
    ],
)
def test_health_state(alarm, state):
    points = build_points("rack1", status(alarm=alarm), 1.0)
    assert len(named(points, "hw.status")) == 3
    assert all(("hw.type", "enclosure") in p.attributes for p in named(points, "hw.status"))
    assert active(points, "hw.status", "hw.state") == [state]


def test_alarm_types():
    key = "intellinetpdu.alarm.type"
    known = build_points("rack1", status(alarm="curwarning"), 1.0)
    assert len(named(known, "intellinetpdu.alarm")) == 7
    assert active(known, "intellinetpdu.alarm", key) == ["curwarning"]
    unknown = build_points("rack1", status(alarm="weird"), 1.0)
    assert len(named(unknown, "intellinetpdu.alarm")) == 8
    assert active(unknown, "intellinetpdu.alarm", key) == ["weird"]


def test_failed_read():
    (up,) = build_points("rack1", None, None)
    assert (up.name, up.value) == ("intellinetpdu.up", 0)
    assert [p.name for p in build_points("rack1", None, 5.0)] == [
        "intellinetpdu.up",
        "intellinetpdu.last_success.time",
    ]


@pytest.mark.parametrize("bad", [None, math.nan, math.inf, -math.inf])
def test_missing_and_non_finite_values_are_omitted(bad):
    points = build_points("rack1", status(current=bad, temperature=bad, humidity=bad), 1.0)
    assert not [p for p in points if p.name.startswith(("hw.host", "intellinetpdu.current"))]
    assert not named(points, "intellinetpdu.relative_humidity")
    assert named(points, "intellinetpdu.up")[0].value == 1


def test_prometheus_text():
    pdus = [({}, build_points(name, status(), 1.0)) for name in ("rack1", "rack2")]
    text = prometheus_text(pdus)
    lines = text.splitlines()
    assert text.endswith("\n")
    assert lines.count("# TYPE hw_status gauge") == 1
    assert lines.count("# TYPE intellinetpdu_current_amperes gauge") == 1
    assert 'hw_status{hw_id="rack1",hw_type="enclosure",hw_state="ok"} 1' in lines
    assert 'intellinetpdu_outlet_on{hw_id="rack1",intellinetpdu_outlet="4"} 0' in lines
    assert 'hw_host_ambient_temperature_celsius{hw_id="rack2"} 36.0' in lines
    assert 'intellinetpdu_relative_humidity_ratio{hw_id="rack2"} 0.17' in lines
    assert 'intellinetpdu_last_success_time_seconds{hw_id="rack2"} 1.0' in lines


def test_info_metric_and_escaping():
    resource = {"host.mac": ["a", "b"], "server.port": 80, "x.y": 'q"\\\n'}
    lines = prometheus_text([(resource, [])]).splitlines()
    assert lines == [
        "# TYPE intellinetpdu_info gauge",
        'intellinetpdu_info{host_mac="a,b",server_port="80",x_y="q\\"\\\\\\n"} 1',
    ]


def test_attribute_names_are_made_valid_labels():
    (_, line) = prometheus_text([({"k8s.pod-name/1": "x"}, [])]).splitlines()
    assert line == 'intellinetpdu_info{k8s_pod_name_1="x"} 1'


LIMITS = Thresholds(5.0, 6.0, 250.0, 300.0, 5.0, 50.0, 80.0)


def limit_values(points, name):
    return {dict(p.attributes)["hw.limit_type"]: p.value for p in named(points, name)}


def test_limits():
    points = build_points("rack1", status(), 1.0, LIMITS)
    assert limit_values(points, "hw.temperature.limit") == {
        "low.degraded": 5.0,
        "high.degraded": 50.0,
    }
    assert limit_values(points, "hw.voltage.limit") == {
        "high.degraded": 250.0,
        "high.critical": 300.0,
    }
    assert limit_values(points, "intellinetpdu.current.limit") == {
        "high.degraded": 5.0,
        "high.critical": 6.0,
    }
    humidity = limit_values(points, "intellinetpdu.relative_humidity.limit")
    assert humidity == {"high.degraded": pytest.approx(0.8)}
    assert {(p.name, p.unit) for p in points if p.name.endswith(".limit")} == {
        ("hw.temperature.limit", "Cel"),
        ("hw.voltage.limit", "V"),
        ("intellinetpdu.current.limit", "A"),
        ("intellinetpdu.relative_humidity.limit", "1"),
    }
    assert ("hw.sensor_location", "ambient") in named(points, "hw.temperature.limit")[0].attributes


def test_no_limits_without_a_reading_or_credentials():
    for points in (build_points("a", status(), 1.0), build_points("a", None, 1.0, LIMITS)):
        assert not [p for p in points if p.name.endswith(".limit")]


def test_limit_names_in_prometheus_text():
    text = prometheus_text([({}, build_points("rack1", status(), 1.0, LIMITS))])
    for line in (
        'hw_temperature_limit_celsius{hw_id="rack1",hw_limit_type="low.degraded",'
        'hw_sensor_location="ambient"} 5.0',
        'hw_voltage_limit_volts{hw_id="rack1",hw_limit_type="high.critical"} 300.0',
        'intellinetpdu_current_limit_amperes{hw_id="rack1",hw_limit_type="high.degraded"} 5.0',
        'intellinetpdu_relative_humidity_limit_ratio{hw_id="rack1",hw_limit_type="high.degraded"}'
        " 0.8",
    ):
        assert line in text.splitlines()


@pytest.mark.parametrize("state", ["ok", "failed", "none"])
def test_authorization_state(state):
    points = build_points("rack1", status(), 1.0, authorization=state)
    key = "intellinetpdu.authorization.state"
    assert len(named(points, "intellinetpdu.authorization")) == 3
    assert active(points, "intellinetpdu.authorization", key) == [state]
    labels = f'hw_id="rack1",intellinetpdu_authorization_state="{state}"'
    line = f"intellinetpdu_authorization{{{labels}}} 1"
    assert line in prometheus_text([({}, points)]).splitlines()


def test_unknown_authorization_is_omitted():
    assert not named(build_points("rack1", status(), 1.0), "intellinetpdu.authorization")


def test_refused_authorization_is_reported_even_if_the_read_failed():
    points = build_points("rack1", None, None, authorization="failed")
    key = "intellinetpdu.authorization.state"
    assert active(points, "intellinetpdu.authorization", key) == ["failed"]


@pytest.mark.parametrize(
    ("key", "name"),
    [("1foo", "key_1foo"), ("..hidden", "_hidden"), ("__name__", "_name__")],
)
def test_label_names_are_valid_for_prometheus(key, name):
    lines = prometheus_text([({key: "bar"}, [])]).splitlines()
    assert lines[1] == f'intellinetpdu_info{{{name}="bar"}} 1'


def test_attributes_with_the_same_label_name_are_joined():
    resource = {"a_b": "second", "x": "other", "a.b": "first"}
    lines = prometheus_text([(resource, [])]).splitlines()
    assert lines[1] == 'intellinetpdu_info{a_b="first;second",x="other"} 1'
