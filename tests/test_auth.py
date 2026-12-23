"""Nothing is sent as a password unless the caller gave one."""

from conftest import PASSWORD, USERNAME

from intellinetpdu import PDU


def test_netrc_is_not_sent_to_the_pdu(fake_pdu, netrc_for_localhost):
    PDU(fake_pdu.url).get_status()
    assert fake_pdu.auth_headers == [None]


def test_userinfo_in_the_url_is_not_sent(fake_pdu, netrc_for_localhost):
    url = fake_pdu.url.replace("//", f"//{USERNAME}:{PASSWORD}@")
    PDU(url).get_status()
    assert fake_pdu.auth_headers == [None]
