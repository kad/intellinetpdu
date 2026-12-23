"""Resource attributes: the PDU is the origin of the data, not the machine we run on."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from ..client import PDU
from ..errors import AuthenticationError, PDUResponseError
from ..models import Thresholds
from .config import SERVICE_NAME, OtlpSettings, Target, package_version


@dataclass(frozen=True)
class Identity:
    mac: str  # "00-04-A3-00-1E-5A" form
    ip: str
    model: str
    firmware: str
    location: str
    limits: Thresholds | None = None


def read_identity(pdu: PDU) -> Identity:
    """Read what the device says about itself. Needs the device password."""
    system = pdu.get_system_info()
    network = pdu.get_network_config()
    try:
        limits = pdu.get_thresholds()
    except (PDUResponseError, AuthenticationError):
        limits = None  # an unreadable thresholds page must not hide who the device is
    return Identity(
        mac=system.mac.replace(":", "-").upper(),
        ip=network.ip,
        model=system.model,
        firmware=system.firmware,
        location=system.location,
        limits=limits,
    )


def resource_attributes(
    target: Target, identity: Identity | None, otlp: OtlpSettings | None
) -> dict[str, object]:
    url = urlsplit(target.url)
    extra = otlp.resource_attributes if otlp else {}
    # host.* must describe this PDU, whatever OTEL_RESOURCE_ATTRIBUTES says.
    attributes: dict[str, object] = {
        k: v for k, v in extra.items() if not k.startswith(("host.", "server."))
    } | {
        "service.name": otlp.service_name if otlp else SERVICE_NAME,
        "service.instance.id": target.name,
        "service.version": package_version(),
        "host.name": target.name,
        "server.address": url.hostname,
        "server.port": url.port or (443 if url.scheme == "https" else 80),
        "hw.vendor": "Intellinet",
    }
    found: dict[str, object] = {}
    if identity:
        found = {
            "host.id": identity.mac,
            "host.mac": [identity.mac] if identity.mac else None,
            "host.ip": [identity.ip] if identity.ip else None,
            "host.type": identity.model,
            "hw.firmware_version": identity.firmware,
            "intellinetpdu.location": identity.location,
        }
    if target.host_id:
        found["host.id"] = target.host_id
    return attributes | {key: value for key, value in found.items() if value}
