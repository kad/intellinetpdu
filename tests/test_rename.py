"""Renaming outlets, exercised only against the fake PDU."""

import pytest
from conftest import PASSWORD, USERNAME, WRONG_PASSWORD

from intellinetpdu import PDU, AuthenticationError, PDUResponseError
from intellinetpdu.cli import main


@pytest.fixture
def pdu(fake_pdu):
    return PDU(fake_pdu.url, USERNAME, PASSWORD)


@pytest.fixture(autouse=True)
def environment(fake_pdu, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INTELLINETPDU_URL", fake_pdu.url)
    monkeypatch.setenv("INTELLINETPDU_USERNAME", USERNAME)
    monkeypatch.setenv("INTELLINETPDU_PASSWORD", PASSWORD)


def test_rename_changes_only_that_name(pdu):
    before = pdu.get_outlets()
    pdu.rename_outlet(4, "NAS backup")
    after = pdu.get_outlets()
    assert after[3].name == "NAS backup"
    assert [o.name for o in after if o.number != 4] == [o.name for o in before if o.number != 4]
    assert [(o.on_delay, o.off_delay) for o in after] == [(o.on_delay, o.off_delay) for o in before]


def test_rename_submits_the_whole_form(fake_pdu, pdu):
    pdu.rename_outlet(1, "Router")
    ((page, fields),) = fake_pdu.posts
    assert page == "config_PDU.htm"
    assert len(fields) == 24
    assert (fields["otlt0"], fields["otlt7"], fields["ofdly7"]) == ("Router", "Steckdose8", "12")


def test_rename_keeps_non_ascii_names_already_on_the_device(fake_pdu, pdu):
    fake_pdu.apply("config_PDU.htm", {"otlt1": "\u673a\u67dc"})
    pdu.rename_outlet(1, "Router")
    assert pdu.get_outlets()[1].name == "\u673a\u67dc"


def test_rename_never_touches_the_control_page(fake_pdu, pdu):
    pdu.rename_outlet(1, "Router")
    assert not [r for r in fake_pdu.requests if "control" in r]


def test_redirect_after_saving_is_accepted(fake_pdu, pdu):
    fake_pdu.post_status_code = 302
    pdu.rename_outlet(1, "Router")
    assert pdu.get_outlets()[0].name == "Router"


def test_rename_that_does_not_stick_raises(fake_pdu, pdu):
    fake_pdu.ignore_posts = True
    with pytest.raises(PDUResponseError):
        pdu.rename_outlet(1, "Router")


def test_rejected_save_raises(fake_pdu, pdu):
    fake_pdu.post_status_code = 500
    with pytest.raises(PDUResponseError):
        pdu.rename_outlet(1, "Router")


def test_wrong_password_saves_nothing(fake_pdu):
    with pytest.raises(AuthenticationError):
        PDU(fake_pdu.url, USERNAME, WRONG_PASSWORD).rename_outlet(1, "Router")
    assert fake_pdu.posts == []


BAD_NAMES = ["", "   ", "x" * 12, "K\u00fcche", "a<b", "a>b", 'a"b', "a&b", "a\nb"]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_invalid_name_sends_nothing(fake_pdu, pdu, name):
    with pytest.raises(ValueError):
        pdu.rename_outlet(1, name)
    assert fake_pdu.requests == []
    assert fake_pdu.posts == []


@pytest.mark.parametrize("number", [0, 9, "1", True])
def test_invalid_outlet_sends_nothing(fake_pdu, pdu, number):
    with pytest.raises(ValueError):
        pdu.rename_outlet(number, "Router")
    assert fake_pdu.requests == []


def test_eleven_characters_are_allowed(pdu):
    pdu.rename_outlet(8, "x" * 11)
    assert pdu.get_outlets()[7].name == "x" * 11


def test_cli_rename(capsys):
    assert main(["rename", "2", "NAS backup"]) == 0
    assert capsys.readouterr().out == "Outlet 2 renamed to 'NAS backup'.\n"
    assert main(["outlets", "2"]) == 0
    assert capsys.readouterr().out.splitlines()[1].split(maxsplit=2)[2] == "NAS backup"


@pytest.mark.parametrize("argv", [["rename", "9", "x"], ["rename", "1", "x" * 12], ["rename", "1"]])
def test_cli_bad_rename_sends_nothing(fake_pdu, argv):
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    assert fake_pdu.requests == []
