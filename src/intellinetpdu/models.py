"""Data returned by the PDU."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Status:
    """Live readings. A sensor value is None when the device reports nothing."""

    current: float | None  # A, total load
    temperature: float | None  # degrees Celsius
    humidity: float | None  # %
    alarm: str  # "normal", "curwarning", "curoverload", "tempwarning", ...
    outlets: dict[int, bool]  # outlet number (1-8) -> is on


@dataclass(frozen=True)
class Outlet:
    number: int  # 1-8
    name: str
    is_on: bool
    on_delay: int  # seconds
    off_delay: int  # seconds


@dataclass(frozen=True)
class Thresholds:
    current_warning: float
    current_overload: float
    voltage_warning: float
    voltage_overload: float
    temperature_low: float
    temperature_high: float
    humidity_warning: float


@dataclass(frozen=True)
class SystemInfo:
    model: str
    firmware: str
    mac: str
    name: str
    administrator: str
    location: str


@dataclass(frozen=True)
class NetworkConfig:
    hostname: str
    ip: str
    netmask: str
    gateway: str
    dhcp: bool
    dns_primary: str
    dns_secondary: str
