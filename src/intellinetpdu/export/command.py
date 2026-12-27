"""The `intellinetpdu export` command."""

import argparse
import contextlib
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import NoReturn

from ..userconfig import UserConfig
from .config import ConfigError, mqtt_settings, otlp_settings, single_target
from .mqtt import MqttPublisher, check_unique_node_ids
from .poller import Poller
from .server import make_server, parse_listen

DEFAULT_INTERVAL = 30.0
ONCE_LIMIT = 32  # one thread each, so a run stays inside the systemd timeout
STOP_TIMEOUT = 3.0  # "docker stop" kills after 10 s
log = logging.getLogger("intellinetpdu")
MIN_INTERVAL = 5.0
LOG_LEVEL_VARIABLE = "INTELLINETPDU_LOG_LEVEL"
LOG_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING}


def _interval(text: str) -> float:
    try:
        seconds = float(text)
    except ValueError:
        seconds = 0.0
    if not MIN_INTERVAL <= seconds <= 86400:
        raise argparse.ArgumentTypeError(f"interval must be {MIN_INTERVAL:g}-86400 seconds")
    return seconds


def non_empty(text: str) -> str:
    """An empty flag value must not fall back to the environment or the config file."""
    if not text:
        raise argparse.ArgumentTypeError("must not be empty")
    return text


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--once", action="store_true", help="read and push once, then exit")
    parser.add_argument(
        "-i",
        "--interval",
        type=_interval,
        metavar="SECONDS",
        help=f"time between reads (default: {DEFAULT_INTERVAL:g})",
    )
    parser.add_argument(
        "-m",
        "--mqtt",
        type=non_empty,
        metavar="URL",
        help="publish to an MQTT broker for Home Assistant (mqtt[s]://host)",
    )
    parser.add_argument(
        "-l", "--listen", type=non_empty, metavar="HOST:PORT", help="serve /metrics and /health"
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help=f"log every read, push and failure; or set {LOG_LEVEL_VARIABLE}=debug",
    )


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return f"intellinetpdu: {record.levelname.lower()}: {record.getMessage()}"


@contextlib.contextmanager
def _logging_to_stderr(level: int):
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_Formatter())
    previous = log.level
    log.addHandler(handler)
    log.setLevel(level)
    try:
        yield
    finally:
        log.removeHandler(handler)
        log.setLevel(previous)


def _serve(pollers: list[Poller], server) -> None:
    """Poll until SIGTERM or SIGINT. Requests still in flight are abandoned."""
    signals: list[int] = []
    # The handler only records: setting an Event from a signal handler can deadlock.
    previous = {
        number: signal.signal(number, lambda received, frame: signals.append(received))
        for number in (signal.SIGTERM, signal.SIGINT)
    }
    stop = threading.Event()
    threads = [
        threading.Thread(target=poller.run, args=(stop,), name=poller.name, daemon=True)
        for poller in pollers
    ]
    try:
        for thread in threads:
            thread.start()
        if server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            host, port = server.server_address[:2]
            log.info("listening on %s:%s", f"[{host}]" if ":" in host else host, port)
        while not signals:
            time.sleep(0.2)
    finally:
        stop.set()
        if server:
            server.shutdown()
            server.server_close()
        deadline = time.monotonic() + STOP_TIMEOUT
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        for number, handler in previous.items():
            signal.signal(number, handler)


def run(
    args: argparse.Namespace,
    settings: Mapping[str, str],
    config: UserConfig | None,
    url: str | None,
    username: str | None,
    password: str | None,
    error: Callable[[str], NoReturn],
) -> int:
    """`url` and the credentials are for a single PDU; PDUs in --config replace them."""
    if args.once and args.listen:
        error("--once cannot be combined with --listen")
    if args.once and args.interval is not None:
        error("--once cannot be combined with --interval")
    pdus = config.targets if config else []
    if args.config and pdus and args.url:
        error("--config cannot be combined with --url")
    # The file's values only fill in what the flags left out. --once never serves or loops.
    listen = args.listen or (config.listen if config and not args.once else None)
    interval = args.interval or (config.interval if config else None) or DEFAULT_INTERVAL

    name = settings.get(LOG_LEVEL_VARIABLE, "info").strip().lower() or "info"
    if name not in LOG_LEVELS:
        error(f"{LOG_LEVEL_VARIABLE} must be one of {', '.join(LOG_LEVELS)}, not {name!r}")
    level = logging.DEBUG if args.verbose else LOG_LEVELS[name]

    with _logging_to_stderr(level):
        try:
            # PDUs from an explicit --config win over INTELLINETPDU_URL; the default file's
            # PDUs do not.
            if pdus and (args.config or not url):
                targets = pdus
            elif url:
                targets = [single_target(url, username, password)]
            else:
                error("no PDU configured: set INTELLINETPDU_URL or add [[pdu]] to a config file")
            otlp = otlp_settings(settings)
            mqtt = mqtt_settings(settings, args.mqtt)
            if mqtt:
                check_unique_node_ids([target.name for target in targets])
        except ConfigError as problem:
            error(str(problem))
        if args.once and len(targets) > ONCE_LIMIT:
            error(f"--once handles at most {ONCE_LIMIT} PDUs; run without --once for more")
        if otlp is None and mqtt is None and (args.once or not listen):
            error(
                "nothing to do: set OTEL_EXPORTER_OTLP_ENDPOINT or --mqtt"
                + ("" if args.once else " or --listen")
            )

        commands = not args.once and any(target.control for target in targets)
        publisher = MqttPublisher(mqtt, commands=commands) if mqtt else None
        if publisher and not publisher.start():
            problem = (
                f"refused the connection ({publisher.refusal})"
                if publisher.refusal
                else "is not reachable yet"
            )
            log.warning("MQTT broker %s:%s %s; still trying", mqtt.host, mqtt.port, problem)
        pollers = [
            Poller(target, otlp, interval, mqtt=publisher, once=args.once) for target in targets
        ]
        if publisher and not args.once:  # --once would be gone before a command could arrive
            for target, poller in zip(targets, pollers, strict=True):
                if target.control:
                    publisher.listen(target.name, poller.command)
        log.debug(
            "%d PDU(s), %s",
            len(pollers),
            "pushing to the collector" if otlp else "not pushing",
        )
        try:
            if args.once:
                with ThreadPoolExecutor(max_workers=len(pollers)) as pool:
                    results = list(pool.map(Poller.poll_once, pollers))
                return 0 if all(results) else 1
            server = None
            if listen:
                try:
                    server = make_server(*parse_listen(listen), pollers)
                except (ValueError, OSError) as problem:
                    error(f"cannot listen on {listen}: {problem}")
            _serve(pollers, server)
            return 0
        finally:
            if publisher:
                publisher.close()
