import pytest
from conftest import PASSWORD, USERNAME, WRONG_PASSWORD

from intellinetpdu import PDU, AuthenticationError, PDUConnectionError, PDUResponseError


@pytest.fixture
def pdu(fake_pdu):
    return PDU(fake_pdu.url, USERNAME, PASSWORD)


def test_status_reports_sensors(pdu):
    status = pdu.get_status()
    assert status.current == 0.9
    assert status.temperature == 36
    assert status.humidity == 17
    assert status.alarm == "normal"


def test_status_reports_outlet_states_numbered_from_one(pdu):
    outlets = pdu.get_status().outlets
    assert outlets == {1: True, 2: True, 3: True, 4: False, 5: True, 6: True, 7: True, 8: False}


def test_missing_sensor_value_is_none(fake_pdu, pdu):
    page = fake_pdu.pages["status.xml"]
    fake_pdu.pages["status.xml"] = page.replace(b"<humBan>17</humBan>", b"<humBan></humBan>")
    assert pdu.get_status().humidity is None


def test_outlets_combine_name_state_and_delays(pdu):
    outlets = pdu.get_outlets()
    assert [o.number for o in outlets] == list(range(1, 9))
    fourth = outlets[3]
    assert (fourth.name, fourth.is_on, fourth.on_delay, fourth.off_delay) == (
        "Steckdose4",
        False,
        8,
        8,
    )


def test_thresholds(pdu):
    t = pdu.get_thresholds()
    assert (t.current_warning, t.current_overload) == (5.0, 6.0)
    assert (t.voltage_warning, t.voltage_overload) == (250, 300)
    assert (t.temperature_low, t.temperature_high) == (5, 50)
    assert t.humidity_warning == 80


def test_system_info(fake_pdu, pdu):
    fake_pdu.apply("info_system.htm", {"admin": USERNAME})
    info = pdu.get_system_info()
    assert info.model == "IP PDU"
    assert info.firmware == "1.0.6"
    assert info.mac == "02:00:00:00:00:01"
    assert (info.name, info.administrator, info.location) == ("IP PDU", USERNAME, "office")


def test_network_config(pdu):
    net = pdu.get_network_config()
    assert net.hostname == "PDUBOARD"
    assert (net.ip, net.netmask, net.gateway) == ("192.0.2.100", "255.255.255.0", "192.0.2.1")
    assert (net.dns_primary, net.dns_secondary) == ("192.0.2.1", "192.0.2.5")
    assert net.dhcp is False


def test_dhcp_checked_box_is_reported(fake_pdu, pdu):
    page = fake_pdu.pages["config_network.htm"]
    fake_pdu.pages["config_network.htm"] = page.replace(b'value="1" !DEF=""', b'value="1" checked')
    assert pdu.get_network_config().dhcp is True


def test_wrong_password_raises(fake_pdu):
    with pytest.raises(AuthenticationError):
        PDU(fake_pdu.url, USERNAME, WRONG_PASSWORD).get_thresholds()


def test_http_error_raises(fake_pdu, pdu):
    fake_pdu.status_code = 500
    with pytest.raises(PDUResponseError):
        pdu.get_status()


@pytest.mark.parametrize("page", ["status.xml", "config_threshold.htm", "info_system.htm"])
def test_unexpected_page_content_raises(fake_pdu, pdu, page):
    fake_pdu.pages[page] = b"<html>something else</html>"
    call = {
        "status.xml": pdu.get_status,
        "config_threshold.htm": pdu.get_thresholds,
        "info_system.htm": pdu.get_system_info,
    }[page]
    with pytest.raises(PDUResponseError):
        call()


def test_unreachable_device_raises():
    with pytest.raises(PDUConnectionError):
        PDU("http://127.0.0.1:1", USERNAME, PASSWORD, timeout=2).get_status()


def test_reading_never_touches_the_control_page(fake_pdu, pdu):
    pdu.get_status()
    pdu.get_outlets()
    pdu.get_thresholds()
    pdu.get_system_info()
    pdu.get_network_config()
    assert not [r for r in fake_pdu.requests if "control" in r]


def test_status_is_readable_without_credentials(fake_pdu):
    assert PDU(fake_pdu.url).get_status().current == 0.9


def test_protected_page_without_credentials_raises(fake_pdu):
    with pytest.raises(AuthenticationError):
        PDU(fake_pdu.url).get_outlets()


def test_status_does_not_send_the_password(fake_pdu, pdu):
    pdu.get_status()
    assert fake_pdu.auth_headers == [None]


def test_outlets_reuse_a_status_already_read(fake_pdu, pdu):
    pdu.get_outlets(pdu.get_status())
    assert fake_pdu.requests == ["/status.xml", "/config_PDU.htm"]


def test_password_verdict(fake_pdu, pdu):
    pdu.get_status()
    assert pdu.password_accepted is None  # nothing sent yet
    pdu.get_thresholds()
    assert pdu.password_accepted is True
    refused = PDU(fake_pdu.url, USERNAME, WRONG_PASSWORD)
    with pytest.raises(AuthenticationError):
        refused.get_thresholds()
    assert refused.password_accepted is False
