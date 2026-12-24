"""Command line interface. Settings come from the environment and an env file."""

import argparse
import os
import sys
from collections.abc import Mapping

from . import userconfig
from .client import PDU
from .errors import PDUError
from .export import command as export_command
from .export.config import ConfigError, Target
from .models import Status
from .parsing import OUTLET_COUNT, check_outlet_name

URL_VARIABLE = "INTELLINETPDU_URL"
USERNAME_VARIABLE = "INTELLINETPDU_USERNAME"
PASSWORD_VARIABLE = "INTELLINETPDU_PASSWORD"
DEFAULT_ENV_FILE = ".env"  # in the current directory

# These read only status.xml, which the PDU serves without a password.
_OPEN_COMMANDS = ("status", "sensors")

_SWITCH_COMMANDS = {
    "on": ("switch outlets on", PDU.turn_on),
    "off": ("switch outlets off", PDU.turn_off),
    "cycle": ("power-cycle outlets", PDU.cycle),
}


def read_env_file(path: str) -> dict[str, str]:
    """Read KEY=VALUE lines. Blank lines, # comments, `export` and quotes are allowed."""
    values = {}
    with open(path, encoding="utf-8") as file:
        for number, line in enumerate(file, start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.removeprefix("export ").partition("=")
            if not separator:
                # Don't quote the line: it may contain a password.
                raise ValueError(f"line {number} is not KEY=VALUE")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key.strip()] = value
    return values


def _outlet_number(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= OUTLET_COUNT:
        raise argparse.ArgumentTypeError(f"outlet must be 1-{OUTLET_COUNT}, not {text!r}")
    return int(text)


def _outlet_name(text: str) -> str:
    try:
        check_outlet_name(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    return text


def _add_selectors(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    """The options that say which PDU and which files; also accepted after the command."""
    default = {"default": argparse.SUPPRESS} if suppress else {}
    parser.add_argument(
        "-u",
        "--url",
        type=export_command.non_empty,
        help=f"device URL, overrides {URL_VARIABLE}",
        **default,
    )
    parser.add_argument(
        "-p",
        "--pdu",
        metavar="NAME",
        help="a PDU from the config file, instead of --url",
        **default,
    )
    parser.add_argument(
        "-c",
        "--config",
        metavar="PATH",
        help=f"config file (default: {userconfig.DEFAULT_PATH_HINT})",
        **default,
    )
    parser.add_argument(
        "-e",
        "--env-file",
        metavar="PATH",
        help=f"read settings from this file, over the environment (default: {DEFAULT_ENV_FILE})",
        **default,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="intellinetpdu",
        description="Query and control an Intellinet 163682 PDU.",
        epilog=(
            f"environment: {URL_VARIABLE} (device URL), "
            f"{USERNAME_VARIABLE}, {PASSWORD_VARIABLE} (not needed for status and sensors)"
        ),
    )
    _add_selectors(parser, suppress=False)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    for name, text in (
        ("status", "show sensors and outlet states, no password needed"),
        ("info", "show everything: readings, outlets, limits and settings"),
        ("sensors", "show current, temperature, humidity and alarm state"),
    ):
        _add_selectors(commands.add_parser(name, help=text), suppress=True)

    outlets = commands.add_parser("outlets", help="show outlet states and names")
    _add_selectors(outlets, suppress=True)
    outlets.add_argument(
        "outlets", nargs="*", type=_outlet_number, metavar="N", help="default: all outlets"
    )

    rename = commands.add_parser("rename", help="change an outlet's name")
    _add_selectors(rename, suppress=True)
    rename.add_argument("outlet", type=_outlet_number, metavar="N")
    rename.add_argument("name", type=_outlet_name, metavar="NAME")

    for command, (description, _) in _SWITCH_COMMANDS.items():
        switch = commands.add_parser(command, help=description)
        _add_selectors(switch, suppress=True)
        switch.add_argument("outlets", nargs="+", type=_outlet_number, metavar="N")

    export = commands.add_parser("export", help="send readings to a monitoring system")
    _add_selectors(export, suppress=True)
    export_command.add_arguments(export)

    return parser


def _show_sensors(status: Status, indent: str = "") -> None:
    for label, value, unit in (
        ("Current", status.current, "A"),
        ("Temperature", status.temperature, "°C"),
        ("Humidity", status.humidity, "%"),
    ):
        text = "n/a" if value is None else f"{value:g} {unit}"
        print(f"{indent}{label + ':':<13} {text}")
    print(f"{indent}{'Alarm:':<13} {status.alarm}")


def _show_status(status: Status) -> None:
    _show_sensors(status)
    print("\n#  State")
    for number, is_on in status.outlets.items():
        print(f"{number}  {'on' if is_on else 'off'}")


def _show_info(pdu: PDU) -> None:
    # Read everything first, so a failure does not leave half an overview.
    system = pdu.get_system_info()
    network = pdu.get_network_config()
    status = pdu.get_status()
    outlets = pdu.get_outlets(status)
    limits = pdu.get_thresholds()

    def section(title, rows):
        print(title)
        for label, value in rows:
            print(f"  {label + ':':<15} {value}")

    section(
        "Device",
        (
            ("Model", system.model),
            ("Firmware", system.firmware),
            ("MAC address", system.mac),
            ("System name", system.name),
            ("Administrator", system.administrator),
            ("Location", system.location),
        ),
    )
    print()
    section(
        "Network",
        (
            ("Hostname", network.hostname),
            ("IP address", network.ip),
            ("Netmask", network.netmask),
            ("Gateway", network.gateway),
            ("DHCP", "yes" if network.dhcp else "no"),
            ("DNS", f"{network.dns_primary}, {network.dns_secondary}"),
        ),
    )
    print("\nSensors")
    _show_sensors(status, indent="  ")
    print("\nOutlets")
    print(f"  {'#':<2} {'State':<6} {'Name':<12} {'On delay':<9} Off delay")
    for o in outlets:
        state = "on" if o.is_on else "off"
        on_delay = f"{o.on_delay} s"
        print(f"  {o.number:<2} {state:<6} {o.name:<12} {on_delay:<9} {o.off_delay} s")
    print(f"\n{'Limits':<17} {'Warning':<9} Overload")
    for label, warning, overload in (
        ("Current", f"{limits.current_warning:g} A", f"{limits.current_overload:g} A"),
        ("Voltage", f"{limits.voltage_warning:g} V", f"{limits.voltage_overload:g} V"),
        ("Temperature", f"{limits.temperature_low:g} to {limits.temperature_high:g} °C", ""),
        ("Humidity", f"{limits.humidity_warning:g} %", ""),
    ):
        print(f"  {label:<15} {warning:<9} {overload}".rstrip())


def _show_outlets(pdu: PDU, numbers: list[int]) -> None:
    outlets = pdu.get_outlets()
    print("#  State  Name")
    for outlet in outlets:
        if not numbers or outlet.number in numbers:
            print(f"{outlet.number}  {'on' if outlet.is_on else 'off':<5}  {outlet.name}")


def _resolve_pdu(
    args: argparse.Namespace,
    config: userconfig.UserConfig | None,
    settings: Mapping[str, str],
    parser: argparse.ArgumentParser,
) -> tuple[str, str | None, str | None, str | None]:
    """The (url, username, password, configured name) a one-shot command talks to.

    Order: --url, --pdu, INTELLINETPDU_URL, the config's only PDU. Credentials come from
    the environment for the first and third, and from the config for the others, so a stray
    exported credential never replaces a configured PDU's.
    """
    environment = (settings.get(USERNAME_VARIABLE), settings.get(PASSWORD_VARIABLE))
    targets = config.targets if config else []
    names = ", ".join(target.name for target in targets)
    chosen: Target | None = None
    if args.pdu is not None:
        if args.url:
            parser.error("--pdu cannot be combined with --url")
        if not targets:
            parser.error("--pdu needs a config file with [[pdu]] tables")
        chosen = next((target for target in targets if target.name == args.pdu), None)
        if chosen is None:
            parser.error(f"no PDU named {args.pdu!r} in {config.path}; configured: {names}")
    elif args.url:
        return args.url, *environment, None
    elif settings.get(URL_VARIABLE) and not (args.config and targets):
        # A config file named on the command line is not overridden by an exported URL.
        return settings[URL_VARIABLE], *environment, None
    elif len(targets) == 1:
        chosen = targets[0]
    elif targets:
        parser.error(f"several PDUs are configured; choose one with --pdu: {names}")
    else:
        parser.error(f"{URL_VARIABLE} is not set")
    return chosen.url, chosen.username, chosen.password, chosen.name


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    settings = dict(os.environ)
    env_file = args.env_file
    if env_file is None and os.path.isfile(DEFAULT_ENV_FILE):
        env_file = DEFAULT_ENV_FILE
    if env_file is not None:
        # The file wins: a test setup must not fall through to an exported device.
        try:
            settings |= read_env_file(env_file)
        except (OSError, ValueError) as error:
            parser.error(f"cannot read env file {env_file}: {error}")

    try:
        config = userconfig.find(args.config, os.environ)
    except ConfigError as error:
        parser.error(str(error))
    if config and config.warning:
        print(f"intellinetpdu: warning: {config.warning}", file=sys.stderr)
    if args.command == "export" and args.mqtt:
        # A broker from a flag never receives the file's broker credentials.
        settings["INTELLINETPDU_MQTT_URL"] = args.mqtt
    settings = userconfig.merge_settings(config, settings)

    if args.command == "export":
        if args.pdu is not None:
            parser.error("--pdu does not apply to export, which reads every configured PDU")
        url = args.url or settings.get(URL_VARIABLE)
        return export_command.run(
            args,
            settings,
            config,
            url,
            settings.get(USERNAME_VARIABLE),
            settings.get(PASSWORD_VARIABLE),
            parser.error,
        )
    url, username, password, configured = _resolve_pdu(args, config, settings, parser)
    if args.command not in _OPEN_COMMANDS and not (username and password):
        if configured:
            parser.error(f"PDU {configured!r} has no username and password in {config.path}")
        for variable, value in ((USERNAME_VARIABLE, username), (PASSWORD_VARIABLE, password)):
            if not value:
                parser.error(f"{variable} is not set")

    try:
        with PDU(url, username, password) as pdu:
            if args.command == "info":
                _show_info(pdu)
            elif args.command == "status":
                _show_status(pdu.get_status())
            elif args.command == "sensors":
                _show_sensors(pdu.get_status())
            elif args.command == "outlets":
                _show_outlets(pdu, args.outlets)
            elif args.command == "rename":
                pdu.rename_outlet(args.outlet, args.name)
                print(f"Outlet {args.outlet} renamed to {args.name!r}.")
            else:
                _, switch = _SWITCH_COMMANDS[args.command]
                switch(pdu, *args.outlets)
                numbers = ", ".join(str(n) for n in sorted(set(args.outlets)))
                print(f"Sent '{args.command}' for outlet(s) {numbers}.")
    except PDUError as error:
        print(f"intellinetpdu: error: {error}", file=sys.stderr)
        return 1
    return 0
