"""Outlet switching, exercised only against the fake PDU."""

from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import PASSWORD, USERNAME

from intellinetpdu import PDU, PDUResponseError


@pytest.fixture
def pdu(fake_pdu):
    return PDU(fake_pdu.url, USERNAME, PASSWORD)


def sent(fake_pdu):
    assert len(fake_pdu.requests) == 1
    url = urlsplit(fake_pdu.requests[0])
    assert url.path == "/control_outlet.htm"
    return parse_qs(url.query)


@pytest.mark.parametrize(("method", "op"), [("turn_on", "0"), ("turn_off", "1"), ("cycle", "2")])
def test_single_outlet(fake_pdu, pdu, method, op):
    getattr(pdu, method)(1)
    assert sent(fake_pdu) == {"outlet0": ["1"], "op": [op], "submit": ["Anwenden"]}


def test_several_outlets_go_in_one_request(fake_pdu, pdu):
    pdu.turn_off(8, 3, 3)
    assert sent(fake_pdu) == {
        "outlet2": ["1"],
        "outlet7": ["1"],
        "op": ["1"],
        "submit": ["Anwenden"],
    }


@pytest.mark.parametrize("outlets", [(), (0,), (9,), (-1,), ("1",), (1.0,), (True,), (1, 9)])
def test_invalid_outlets_send_nothing(fake_pdu, pdu, outlets):
    with pytest.raises(ValueError):
        pdu.turn_off(*outlets)
    assert fake_pdu.requests == []


def test_failed_switch_raises_and_is_not_retried(fake_pdu, pdu):
    fake_pdu.status_code = 500
    with pytest.raises(PDUResponseError):
        pdu.turn_on(2)
    assert len(fake_pdu.requests) == 1
