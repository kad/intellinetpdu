"""Turn the device's XML and HTML pages into model objects."""

from collections.abc import Callable
from functools import wraps
from html.parser import HTMLParser
from xml.etree import ElementTree

from .errors import PDUResponseError
from .models import NetworkConfig, Outlet, Status, SystemInfo, Thresholds

OUTLET_COUNT = 8
NAME_MAX_LENGTH = 11  # maxlength of the name fields on config_PDU.htm
# The device is not known to escape names, and these would break its pages.
_NAME_FORBIDDEN = '<>"&'


def check_outlet_number(number: int) -> None:
    if type(number) is not int or not 1 <= number <= OUTLET_COUNT:
        raise ValueError(f"outlet must be an integer 1-{OUTLET_COUNT}: {number!r}")


def check_outlet_name(name: str) -> None:
    if not (
        name.strip()
        and len(name) <= NAME_MAX_LENGTH
        and name.isascii()
        and name.isprintable()
        and not any(character in _NAME_FORBIDDEN for character in name)
    ):
        raise ValueError(
            f"outlet name must be 1-{NAME_MAX_LENGTH} printable ASCII characters "
            f"without {' '.join(_NAME_FORBIDDEN)}: {name!r}"
        )


class _PageParser(HTMLParser):
    """Collect form inputs by name, and the text of table cells by row."""

    def __init__(self, page: str):
        super().__init__()
        self.inputs: dict[str, dict[str, str | None]] = {}
        self.rows: list[list[str]] = []
        self._in_cell = False
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            attributes = dict(attrs)
            if name := attributes.get("name"):
                self.inputs[name] = attributes
        elif tag == "tr":
            self.rows.append([])
        elif tag == "td" and self.rows:
            self.rows[-1].append("")
            self._in_cell = True

    def handle_endtag(self, tag):
        if tag in ("td", "tr", "table"):
            self._in_cell = False

    def handle_data(self, data):
        if self._in_cell:
            self.rows[-1][-1] += data.strip()

    def value(self, name: str) -> str:
        return self.inputs[name]["value"] or ""


def _page_parser(function: Callable) -> Callable:
    """Report any failure to find or convert a field as PDUResponseError."""

    @wraps(function)
    def wrapper(*args):
        try:
            return function(*args)
        except (KeyError, IndexError, ValueError, ElementTree.ParseError) as error:
            raise PDUResponseError(f"unrecognised page ({function.__name__}): {error!r}") from error

    return wrapper


@_page_parser
def parse_status(xml: str) -> Status:
    root = ElementTree.fromstring(xml)
    fields = {child.tag: (child.text or "").strip() for child in root}

    def reading(tag: str) -> float | None:
        return float(fields[tag]) if fields[tag] else None

    outlets = {}
    for index in range(OUTLET_COUNT):
        state = fields[f"outletStat{index}"]
        if state not in ("on", "off"):
            raise ValueError(f"unknown outlet state {state!r}")
        outlets[index + 1] = state == "on"

    return Status(
        current=reading("curBan"),
        temperature=reading("tempBan"),
        humidity=reading("humBan"),
        alarm=fields["statBan"],
        outlets=outlets,
    )


@_page_parser
def parse_outlets(html: str, states: dict[int, bool]) -> list[Outlet]:
    page = _PageParser(html)
    return [
        Outlet(
            number=index + 1,
            name=page.value(f"otlt{index}"),
            is_on=states[index + 1],
            on_delay=int(page.value(f"ondly{index}")),
            off_delay=int(page.value(f"ofdly{index}")),
        )
        for index in range(OUTLET_COUNT)
    ]


@_page_parser
def parse_outlet_form(html: str) -> dict[str, str]:
    """Every field of the outlet settings form, as the browser would submit it."""
    page = _PageParser(html)
    return {
        f"{field}{index}": page.value(f"{field}{index}")
        for index in range(OUTLET_COUNT)
        for field in ("otlt", "ondly", "ofdly")
    }


@_page_parser
def parse_thresholds(html: str) -> Thresholds:
    page = _PageParser(html)
    return Thresholds(
        current_warning=float(page.value("wrncur")),
        current_overload=float(page.value("ovrcur")),
        voltage_warning=float(page.value("wrnvol")),
        voltage_overload=float(page.value("ovrvol")),
        temperature_low=float(page.value("wrntp1")),
        temperature_high=float(page.value("wrntp2")),
        humidity_warning=float(page.value("wrnhum")),
    )


@_page_parser
def parse_system_info(html: str) -> SystemInfo:
    page = _PageParser(html)
    # Model and firmware are the first two rows. Their labels are localised, so go by position.
    return SystemInfo(
        model=page.rows[0][1],
        firmware=page.rows[1][1],
        mac=page.value("mac"),
        name=page.value("sysnm"),
        administrator=page.value("admin"),
        location=page.value("loc"),
    )


@_page_parser
def parse_network_config(html: str) -> NetworkConfig:
    page = _PageParser(html)
    return NetworkConfig(
        hostname=page.value("host"),
        ip=page.value("ip"),
        netmask=page.value("mask"),
        gateway=page.value("gate"),
        dhcp="checked" in page.inputs["dhcp"],
        dns_primary=page.value("dns1"),
        dns_secondary=page.value("dns2"),
    )
