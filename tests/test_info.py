"""The `info` command: everything about one PDU."""

import pytest
from conftest import PASSWORD, WRONG_PASSWORD

from intellinetpdu.cli import main

pytestmark = pytest.mark.usefixtures("cli_environment")


def test_info_shows_everything(fake_pdu, capsys):
    assert main(["info"]) == 0
    lines = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    for expected in (
        "Device",
        "Model: IP PDU",
        "Firmware: 1.0.6",
        "MAC address: 02:00:00:00:00:01",
        "Location: office",
        "Network",
        "Hostname: PDUBOARD",
        "IP address: 192.0.2.100",
        "DHCP: no",
        "DNS: 192.0.2.1, 192.0.2.5",
        "Sensors",
        "Temperature: 36 °C",
        "Alarm: normal",
        "Outlets",
        "4 off Steckdose4 8 s 8 s",
        "Limits Warning Overload",
        "Current 5 A 6 A",
        "Voltage 250 V 300 V",
        "Temperature 5 to 50 °C",
        "Humidity 80 %",
    ):
        assert expected in lines, expected
    assert fake_pdu.posts == []
    assert not [r for r in fake_pdu.requests if "control" in r]


def test_info_never_prints_the_password(capsys):
    main(["info"])
    assert PASSWORD not in capsys.readouterr().out


def test_info_prints_nothing_partial_on_failure(fake_pdu, capsys):
    del fake_pdu.pages["config_network.htm"]
    assert main(["info"]) == 1
    assert capsys.readouterr().out == ""


def test_info_needs_a_correct_password(monkeypatch, capsys):
    monkeypatch.setenv("INTELLINETPDU_PASSWORD", WRONG_PASSWORD)
    assert main(["info"]) == 1
    monkeypatch.delenv("INTELLINETPDU_PASSWORD")
    with pytest.raises(SystemExit) as exit_info:
        main(["info"])
    assert exit_info.value.code == 2


def test_info_reads_the_status_once(fake_pdu):
    assert main(["info"]) == 0
    assert fake_pdu.requests.count("/status.xml") == 1
