"""Command line interface. Settings come from the environment and an env file."""

import argparse
import os
import sys

from .client import PDU
from .errors import PDUError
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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="intellinetpdu",
        description="Query and control an Intellinet 163682 PDU.",
        epilog=(
            f"environment: {URL_VARIABLE} (device URL), "
            f"{USERNAME_VARIABLE}, {PASSWORD_VARIABLE} (not needed for status and sensors)"
        ),
    )
    parser.add_argument("--url", help=f"device URL, overrides {URL_VARIABLE}")
    parser.add_argument(
        "--env-file",
        metavar="PATH",
        help=f"read settings from this file, over the environment (default: {DEFAULT_ENV_FILE})",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    commands.add_parser("status", help="show sensors and outlet states, no password needed")
    commands.add_parser("sensors", help="show current, temperature, humidity and alarm state")

    outlets = commands.add_parser("outlets", help="show outlet states and names")
    outlets.add_argument(
        "outlets", nargs="*", type=_outlet_number, metavar="N", help="default: all outlets"
    )

    rename = commands.add_parser("rename", help="change an outlet's name")
    rename.add_argument("outlet", type=_outlet_number, metavar="N")
    rename.add_argument("name", type=_outlet_name, metavar="NAME")

    for command, (description, _) in _SWITCH_COMMANDS.items():
        switch = commands.add_parser(command, help=description)
        switch.add_argument("outlets", nargs="+", type=_outlet_number, metavar="N")

    return parser


def _show_sensors(status: Status) -> None:
    for label, value, unit in (
        ("Current", status.current, "A"),
        ("Temperature", status.temperature, "°C"),
        ("Humidity", status.humidity, "%"),
    ):
        text = "n/a" if value is None else f"{value:g} {unit}"
        print(f"{label + ':':<13} {text}")
    print(f"{'Alarm:':<13} {status.alarm}")


def _show_status(status: Status) -> None:
    _show_sensors(status)
    print("\n#  State")
    for number, is_on in status.outlets.items():
        print(f"{number}  {'on' if is_on else 'off'}")


def _show_outlets(pdu: PDU, numbers: list[int]) -> None:
    outlets = pdu.get_outlets()
    print("#  State  Name")
    for outlet in outlets:
        if not numbers or outlet.number in numbers:
            print(f"{outlet.number}  {'on' if outlet.is_on else 'off':<5}  {outlet.name}")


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

    url = args.url or settings.get(URL_VARIABLE)
    username = settings.get(USERNAME_VARIABLE)
    password = settings.get(PASSWORD_VARIABLE)
    required = [(URL_VARIABLE, url)]
    if args.command not in _OPEN_COMMANDS:
        required += [(USERNAME_VARIABLE, username), (PASSWORD_VARIABLE, password)]
    for variable, value in required:
        if not value:
            parser.error(f"{variable} is not set")

    try:
        with PDU(url, username, password) as pdu:
            if args.command == "status":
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
