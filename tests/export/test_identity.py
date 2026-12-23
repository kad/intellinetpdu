"""Attributes describing the PDU the data comes from."""

import pytest
from conftest import PASSWORD, USERNAME

from intellinetpdu import PDU
from intellinetpdu.errors import AuthenticationError, PDUResponseError
from intellinetpdu.export.config import OtlpSettings, Target
from intellinetpdu.export.identity import Identity, read_identity, resource_attributes

ALWAYS = {
    "service.name",
    "service.instance.id",
    "service.version",
    "host.name",
    "server.address",
    "server.port",
    "hw.vendor",
}
IDENTITY = Identity("02-00-00-00-00-01", "192.0.2.100", "IP PDU", "1.0.6", "office")


def target(url="http://pdu1.example.com:8100", host_id=None):
    return Target("rack1", url, host_id=host_id)


def test_without_identity():
    attributes = resource_attributes(target(), None, None)
    assert set(attributes) == ALWAYS
    assert attributes["service.name"] == "intellinetpdu"
    assert attributes["service.instance.id"] == attributes["host.name"] == "rack1"
    assert (attributes["server.address"], attributes["server.port"]) == ("pdu1.example.com", 8100)
    assert attributes["hw.vendor"] == "Intellinet"


def test_with_identity(fake_pdu):
    with PDU(fake_pdu.url, USERNAME, PASSWORD) as pdu:
        identity = read_identity(pdu)
    attributes = resource_attributes(target(), identity, None)
    assert attributes["host.id"] == "02-00-00-00-00-01"
    assert attributes["host.mac"] == ["02-00-00-00-00-01"]
    assert attributes["host.ip"] == ["192.0.2.100"]
    assert attributes["host.type"] == "IP PDU"
    assert attributes["hw.firmware_version"] == "1.0.6"
    assert attributes["intellinetpdu.location"] == "office"


def test_read_identity_only_reads(fake_pdu):
    with PDU(fake_pdu.url, USERNAME, PASSWORD) as pdu:
        read_identity(pdu)
    assert fake_pdu.posts == []
    assert sorted(fake_pdu.requests) == [
        "/config_network.htm",
        "/config_threshold.htm",
        "/info_system.htm",
    ]


@pytest.mark.parametrize("identity", [None, IDENTITY])
def test_configured_host_id_wins(identity):
    attributes = resource_attributes(target(host_id="asset-42"), identity, None)
    assert attributes["host.id"] == "asset-42"


def test_unknown_values_are_omitted():
    attributes = resource_attributes(target(), Identity("", "", "", "", ""), None)
    assert set(attributes) == ALWAYS


@pytest.mark.parametrize(("url", "port"), [("http://a.example.com", 80), ("https://a", 443)])
def test_default_port(url, port):
    assert resource_attributes(target(url), None, None)["server.port"] == port


def test_url_credentials_never_appear():
    attributes = resource_attributes(target("http://someuser:hunter@a.example.com"), None, None)
    assert "someuser" not in str(attributes) and "hunter" not in str(attributes)


def test_otel_variables_cannot_merge_pdus():
    settings = OtlpSettings(
        "http://c",
        {},
        1.0,
        "my-service",
        {"deployment.environment": "lab", "host.name": "x", "service.instance.id": "y"},
    )
    attributes = resource_attributes(target(), None, settings)
    assert attributes["service.name"] == "my-service"
    assert attributes["deployment.environment"] == "lab"
    assert attributes["host.name"] == attributes["service.instance.id"] == "rack1"


@pytest.mark.parametrize("error", [PDUResponseError, AuthenticationError])
def test_unreadable_thresholds_keep_the_identity(fake_pdu, monkeypatch, error):
    with PDU(fake_pdu.url, USERNAME, PASSWORD) as pdu:
        monkeypatch.setattr(pdu, "get_thresholds", lambda: (_ for _ in ()).throw(error("no")))
        identity = read_identity(pdu)
    assert identity.mac and identity.limits is None
