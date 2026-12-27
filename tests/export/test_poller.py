"""One PDU's poll loop."""

import logging
import threading
import time

import pytest
from conftest import PASSWORD, USERNAME, WRONG_PASSWORD, wait_for

from intellinetpdu.export.config import OtlpSettings, Target
from intellinetpdu.export.poller import Poller


def otlp(url, timeout=5.0):
    return OtlpSettings(f"{url}/v1/metrics", {}, timeout, "intellinetpdu", {})


def make(fake_pdu, collector=None, password=None, interval=30, clock=time.monotonic):
    username = USERNAME if password else None
    target = Target("rack1", fake_pdu.url, username, password)
    settings = otlp(collector.url) if collector else None
    return Poller(target, settings, interval, clock=clock)


def metric(body, name):
    metrics = body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]
    (found,) = [m for m in metrics if m["name"] == name]
    return found["gauge"]["dataPoints"][0]


def test_good_poll_pushes_readings(fake_pdu, fake_collector):
    poller = make(fake_pdu, fake_collector)
    assert poller.poll_once() is True
    ((_, _, body),) = fake_collector.requests
    assert metric(body, "intellinetpdu.up")["asInt"] == "1"
    assert fake_pdu.requests == ["/status.xml"]
    assert (poller.snapshot.read_ok, poller.snapshot.push_ok) == (True, True)


def test_without_otlp_nothing_is_pushed(fake_pdu):
    poller = make(fake_pdu)
    assert poller.poll_once() is True
    assert poller.snapshot.push_ok is None


def test_failed_read_pushes_up_zero(fake_pdu, fake_collector):
    fake_pdu.status_code = 500
    poller = make(fake_pdu, fake_collector)
    assert poller.poll_once() is False
    assert metric(fake_collector.requests[0][2], "intellinetpdu.up")["asInt"] == "0"
    assert poller.snapshot.read_error == "PDUResponseError"


def test_failed_push_is_reported(fake_pdu, fake_collector):
    fake_collector.status_code = 500
    poller = make(fake_pdu, fake_collector)
    assert poller.poll_once() is False
    assert (poller.snapshot.push_ok, poller.snapshot.push_error) == (False, "HTTP 500")


def test_last_success_survives_a_failed_read(fake_pdu):
    poller = make(fake_pdu)
    poller.poll_once()
    fake_pdu.status_code = 500
    poller.poll_once()
    names = [p.name for p in poller.snapshot.points]
    assert names == ["intellinetpdu.up", "intellinetpdu.last_success.time"]


def test_identity_read_once_then_hourly(fake_pdu):
    now = [1000.0]
    poller = make(fake_pdu, password=PASSWORD, clock=lambda: now[0])
    poller.poll_once()
    poller.poll_once()
    assert fake_pdu.requests.count("/info_system.htm") == 1
    assert poller.snapshot.resource["host.id"] == "02-00-00-00-00-01"
    now[0] += 3600
    poller.poll_once()
    assert fake_pdu.requests.count("/info_system.htm") == 2


def test_failed_identity_is_retried_each_poll(fake_pdu):
    page = fake_pdu.pages.pop("info_system.htm")
    poller = make(fake_pdu, password=PASSWORD)
    poller.poll_once()
    assert "host.id" not in poller.snapshot.resource
    fake_pdu.pages["info_system.htm"] = page
    poller.poll_once()
    assert "host.id" in poller.snapshot.resource


def test_wrong_password_keeps_readings_and_warns_once(fake_pdu, caplog):
    poller = make(fake_pdu, password=WRONG_PASSWORD)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert poller.poll_once() is True
    assert len(caplog.records) == 1
    assert WRONG_PASSWORD not in caplog.text
    assert "host.id" not in poller.snapshot.resource


def test_failures_are_logged_on_change_only(fake_pdu, caplog):
    fake_pdu.status_code = 500
    poller = make(fake_pdu)
    with caplog.at_level(logging.INFO):
        poller.poll_once()
        poller.poll_once()
        fake_pdu.status_code = 200
        poller.poll_once()
    assert [r.levelname for r in caplog.records] == ["WARNING", "INFO"]


def test_debug_log_reports_every_failure_with_its_cause(fake_pdu, caplog):
    poller = make(fake_pdu, password=WRONG_PASSWORD)
    fake_pdu.status_code = 500
    with caplog.at_level(logging.DEBUG, logger="intellinetpdu"):
        poller.poll_once()
        poller.poll_once()
    levels = [r.levelname for r in caplog.records]
    assert levels.count("WARNING") == 1
    failures = [r for r in caplog.records if r.levelname == "DEBUG" and "failed" in r.message]
    assert len(failures) == 2
    assert WRONG_PASSWORD not in caplog.text


def test_debug_log_reports_successes(fake_pdu, fake_collector, caplog):
    with caplog.at_level(logging.DEBUG, logger="intellinetpdu"):
        make(fake_pdu, fake_collector).poll_once()
    assert "rack1: read status in" in caplog.text
    assert "rack1: pushed" in caplog.text
    assert "answered HTTP 200" in caplog.text


def test_default_level_hides_successes(fake_pdu, fake_collector, caplog):
    with caplog.at_level(logging.INFO, logger="intellinetpdu"):
        make(fake_pdu, fake_collector).poll_once()
    assert caplog.records == []


def test_unexpected_error_logs_frames_not_message(fake_pdu, monkeypatch, caplog):
    poller = make(fake_pdu, interval=0.01)
    secret = f"secret-{WRONG_PASSWORD}"

    def broken():
        raise RuntimeError(secret)

    monkeypatch.setattr(poller, "poll_once", broken)
    stop = threading.Event()
    thread = threading.Thread(target=poller.run, args=(stop,))
    with caplog.at_level(logging.DEBUG, logger="intellinetpdu"):
        thread.start()
        wait_for(lambda: "in broken" in caplog.text)
        stop.set()
        thread.join(timeout=5)
    assert "poll failed unexpectedly: RuntimeError" in caplog.text
    assert secret not in caplog.text


def test_snapshot_is_stored_before_push(fake_pdu, fake_collector):
    fake_collector.delay = 0.2
    poller = make(fake_pdu, fake_collector)
    thread = threading.Thread(target=poller.poll_once)
    thread.start()
    wait_for(lambda: poller.snapshot is not None)
    assert poller.snapshot.push_ok is None
    assert thread.is_alive()
    thread.join()
    assert poller.snapshot.push_ok is True


def test_run_survives_errors_and_stops(fake_pdu, monkeypatch):
    poller = make(fake_pdu, interval=0.01)
    real = poller.poll_once
    calls = []

    def flaky():
        calls.append(None)
        if len(calls) == 1:
            raise RuntimeError("bug")
        return real()

    monkeypatch.setattr(poller, "poll_once", flaky)
    stop = threading.Event()
    thread = threading.Thread(target=poller.run, args=(stop,))
    thread.start()
    wait_for(lambda: poller.snapshot is not None)
    stop.set()
    thread.join(timeout=5)
    assert not thread.is_alive()


@pytest.mark.parametrize("pushing", [False, True])
def test_stalled(fake_pdu, fake_collector, pushing):
    now = [1000.0]
    poller = make(fake_pdu, fake_collector if pushing else None, clock=lambda: now[0])
    limit = 3 * 30 + 60 + (5 if pushing else 0)
    assert not poller.stalled(1000 + limit)
    assert poller.stalled(1000 + limit + 1)
    now[0] = 2000.0
    poller.poll_once()
    assert not poller.stalled(2000 + limit)
    assert poller.stalled(2000 + limit + 1)


def test_readings_do_not_send_the_password(fake_pdu):
    poller = make(fake_pdu, password=PASSWORD)
    poller.poll_once()
    poller.poll_once()
    sent = dict(zip(fake_pdu.requests, fake_pdu.auth_headers, strict=True))
    assert sent["/status.xml"] is None
    assert sent["/info_system.htm"] is not None


def test_password_is_used_if_readings_require_it(fake_pdu):
    fake_pdu.protect_status = True
    poller = make(fake_pdu, password=PASSWORD)
    assert poller.poll_once() is True
    assert poller.poll_once() is True
    # One refused attempt, then the password straight away.
    assert fake_pdu.requests.count("/status.xml") == 3


def test_protected_readings_without_password_fail(fake_pdu):
    fake_pdu.protect_status = True
    poller = make(fake_pdu)
    assert poller.poll_once() is False
    assert poller.snapshot.read_error == "AuthenticationError"


def test_limits_are_exported_with_credentials(fake_pdu):
    poller = make(fake_pdu, password=PASSWORD)
    poller.poll_once()
    poller.poll_once()
    assert [p.value for p in poller.snapshot.points if p.name == "hw.voltage.limit"] == [250, 300]
    assert fake_pdu.requests.count("/config_threshold.htm") == 1


def test_unreadable_limits_do_not_hide_identity(fake_pdu):
    del fake_pdu.pages["config_threshold.htm"]
    poller = make(fake_pdu, password=PASSWORD)
    poller.poll_once()
    assert "host.id" in poller.snapshot.resource
    assert not [p for p in poller.snapshot.points if p.name.endswith(".limit")]


def authorization(poller):
    """The current state, or None if the metric is absent."""
    found = [
        dict(p.attributes)["intellinetpdu.authorization.state"]
        for p in poller.snapshot.points
        if p.name == "intellinetpdu.authorization" and p.value == 1
    ]
    return found[0] if found else None


@pytest.mark.parametrize(
    ("password", "state"), [(PASSWORD, "ok"), (WRONG_PASSWORD, "failed"), (None, "none")]
)
def test_authorization_metric(fake_pdu, password, state):
    poller = make(fake_pdu, password=password)
    poller.poll_once()
    poller.poll_once()
    assert authorization(poller) == state


def test_authorization_recovers_when_the_password_is_accepted(fake_pdu):
    page = fake_pdu.pages.pop("info_system.htm")
    poller = make(fake_pdu, password=PASSWORD)
    poller.poll_once()
    assert authorization(poller) is None  # the page is broken: nothing was asked yet
    fake_pdu.pages["info_system.htm"] = page
    poller.poll_once()
    assert authorization(poller) == "ok"


@pytest.mark.parametrize("password", [WRONG_PASSWORD, None])
def test_refused_readings_report_failed_authorization(fake_pdu, password):
    fake_pdu.protect_status = True
    poller = make(fake_pdu, password=password)
    poller.poll_once()
    assert (poller.snapshot.read_ok, authorization(poller)) == (False, "failed")


def test_unreachable_pdu_reports_no_authorization_state(fake_pdu):
    poller = make(fake_pdu, password=PASSWORD)
    poller.poll_once()
    fake_pdu.status_code = 500
    poller.poll_once()
    assert authorization(poller) is None


def test_wrong_password_costs_one_refused_request_per_poll(fake_pdu):
    poller = make(fake_pdu, password=WRONG_PASSWORD)
    poller.poll_once()
    assert len(fake_pdu.requests) == 2  # status.xml and one identity page


class FakePublisher:
    def __init__(self, error=None):
        self.error = error
        self.statuses = []
        self.unavailable = []
        self.features = []

    def publish_status(self, name, status, identity, features=None):
        self.features.append(features)
        self.statuses.append((name, status, identity))
        return self.error

    def publish_unavailable(self, name):
        self.unavailable.append(name)
        return self.error


def make_with_mqtt(fake_pdu, publisher, collector=None):
    target = Target("rack1", fake_pdu.url)
    settings = otlp(collector.url) if collector else None
    return Poller(target, settings, 30, mqtt=publisher)


def test_good_poll_publishes_to_mqtt(fake_pdu):
    publisher = FakePublisher()
    poller = make_with_mqtt(fake_pdu, publisher)
    assert poller.poll_once() is True
    ((name, status, identity),) = publisher.statuses
    assert (name, status.alarm, identity) == ("rack1", "normal", None)


def test_failed_read_marks_unavailable_and_sends_no_state(fake_pdu):
    fake_pdu.status_code = 500
    publisher = FakePublisher()
    poller = make_with_mqtt(fake_pdu, publisher)
    assert poller.poll_once() is False
    assert publisher.unavailable == ["rack1"] and publisher.statuses == []


def test_mqtt_error_fails_the_poll_and_is_logged_on_change_only(fake_pdu, caplog):
    publisher = FakePublisher("not connected")
    poller = make_with_mqtt(fake_pdu, publisher)
    with caplog.at_level(logging.INFO):
        assert poller.poll_once() is False
        assert poller.poll_once() is False
        publisher.error = None
        assert poller.poll_once() is True
    assert [r.levelname for r in caplog.records] == ["WARNING", "INFO"]


def test_mqtt_and_otlp_both_must_work(fake_pdu, fake_collector):
    fake_collector.status_code = 500
    poller = make_with_mqtt(fake_pdu, FakePublisher(), fake_collector)
    assert poller.poll_once() is False
    assert poller.snapshot.push_ok is False


def controlled(fake_pdu, password=PASSWORD, once=False, collector=None):
    now = [1000.0]
    publisher = FakePublisher()
    target = Target("rack1", fake_pdu.url, USERNAME, password, control=True)
    settings = otlp(collector.url) if collector else None
    poller = Poller(target, settings, 30, clock=lambda: now[0], mqtt=publisher, once=once)
    return poller, publisher, now


def switches(fake_pdu):
    return [r for r in fake_pdu.requests if r.startswith("/control_outlet.htm")]


def test_names_read_every_five_minutes(fake_pdu):
    poller, publisher, now = controlled(fake_pdu)
    poller.poll_once()
    poller.poll_once()
    assert publisher.features[-1].names[0] == "Steckdose1"
    assert publisher.features[-1].credentials is True
    assert fake_pdu.requests.count("/config_PDU.htm") == 1
    now[0] += 300
    poller.poll_once()
    assert fake_pdu.requests.count("/config_PDU.htm") == 2


def test_failed_name_read_keeps_the_last_names(fake_pdu):
    poller, publisher, now = controlled(fake_pdu)
    poller.poll_once()
    del fake_pdu.pages["config_PDU.htm"]
    now[0] += 300
    assert poller.poll_once() is True
    assert publisher.features[-1].names[0] == "Steckdose1"


@pytest.mark.parametrize(("once", "control"), [(False, True), (True, None)])
def test_control_feature(fake_pdu, once, control):
    poller, publisher, _ = controlled(fake_pdu, once=once)
    poller.poll_once()
    assert publisher.features[-1].control is control


def test_command_switches_and_reads_back_without_pushing(fake_pdu, fake_collector):
    poller, publisher, now = controlled(fake_pdu, collector=fake_collector)
    poller.poll_once()
    poller.command(2, False)
    assert switches(fake_pdu) == []  # nothing happens on the MQTT thread
    poller.handle_commands()
    assert switches(fake_pdu) == ["/control_outlet.htm?outlet1=1&op=1&submit=Anwenden"]
    # The off delay of outlet 2 is 6 s.
    for at, reads in ((1000.5, 1), (1001, 2), (1006.5, 2), (1007, 3)):
        now[0] = at
        poller.read_back_due()
        assert len(publisher.statuses) == reads
    assert len(fake_collector.requests) == 1


def test_stale_command_is_dropped(fake_pdu, caplog):
    poller, _, now = controlled(fake_pdu)
    poller.command(1, True)
    now[0] += 31
    poller.handle_commands()
    assert switches(fake_pdu) == [] and "dropped" in caplog.text


def test_refused_command_is_not_retried(fake_pdu, caplog):
    poller, _, _ = controlled(fake_pdu, password=WRONG_PASSWORD)
    poller.command(1, True)
    poller.handle_commands()
    poller.handle_commands()
    assert len(switches(fake_pdu)) == 1
    assert "AuthenticationError" in caplog.text and WRONG_PASSWORD not in caplog.text


def test_stop_leaves_queued_commands_unsent(fake_pdu):
    poller, _, _ = controlled(fake_pdu)
    poller.command(1, True)
    stop = threading.Event()
    stop.set()
    poller.handle_commands(stop)
    assert switches(fake_pdu) == []


def test_burst_is_sent_in_order_while_polling_continues(fake_pdu):
    target = Target("rack1", fake_pdu.url, USERNAME, PASSWORD, control=True)
    publisher = FakePublisher()
    poller = Poller(target, None, 0.05, mqtt=publisher)
    stop = threading.Event()
    thread = threading.Thread(target=poller.run, args=(stop,))
    thread.start()
    try:
        for outlet in range(1, 9):
            poller.command(outlet, True)
        wait_for(lambda: len(switches(fake_pdu)) == 8 and len(publisher.statuses) >= 3)
    finally:  # a thread left running would keep pytest from exiting
        stop.set()
        thread.join(timeout=5)
    assert [r.split("?outlet")[1][0] for r in switches(fake_pdu)] == list("01234567")
    assert not thread.is_alive()


def test_outlet_names_reuse_the_status_just_read(fake_pdu):
    poller, _, _ = controlled(fake_pdu)
    poller.poll_once()
    assert fake_pdu.requests.count("/status.xml") == 1
