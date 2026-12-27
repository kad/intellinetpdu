"""Poll one PDU: read it, remember the result, push it."""

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..client import PDU
from ..errors import AuthenticationError, PDUError
from ..models import Outlet, Status
from .config import OtlpSettings, Target
from .detail import cause_chain, frames
from .identity import Identity, read_identity, resource_attributes
from .metrics import Point, build_points
from .mqtt import Features, MqttPublisher
from .otlp import PushError, encode, send

log = logging.getLogger("intellinetpdu")

PDU_TIMEOUT = 10.0
IDENTITY_REFRESH = 3600.0
OUTLET_REFRESH = 300.0
COMMAND_EXPIRY = 30.0
FALLBACK_DELAY = 5  # seconds, if the outlet's delay has not been read


@dataclass(frozen=True)
class Snapshot:
    resource: dict[str, object]
    points: list[Point]
    push_ok: bool | None  # None: not pushing, or no push finished yet
    read_error: str | None
    push_error: str | None
    finished: float  # on the poller's clock

    @property
    def read_ok(self) -> bool:
        return self.read_error is None


class Poller:
    def __init__(
        self,
        target: Target,
        otlp: OtlpSettings | None,
        interval: float,
        clock: Callable[[], float] = time.monotonic,
        mqtt: MqttPublisher | None = None,
        once: bool = False,
    ):
        self.name = target.name
        self.snapshot: Snapshot | None = None  # replaced whole, so safe to read from any thread
        self._target = target
        self._otlp = otlp
        self._interval = interval
        self._clock = clock
        self._mqtt = mqtt
        self._pdu = PDU(target.url, target.username, target.password, timeout=PDU_TIMEOUT)
        self._created = clock()
        self._start_ns = time.time_ns()
        self._identity: Identity | None = None
        self._identity_read: float | None = None
        self._last_success: float | None = None
        self._working: dict[str, bool] = {}
        # None: leave the switches alone, because this run will not be there to serve them.
        self._control = (None if once else True) if target.control else False
        self._outlets: list[Outlet] = []
        self._outlets_read: float | None = None
        self._commands: queue.SimpleQueue[tuple[int, bool, float]] = queue.SimpleQueue()
        self._wake = threading.Event()
        self._read_backs: list[float] = []  # times on the poller's clock

    def _report(self, what: str, error: str | None, detail: str = "") -> None:
        """Warn when something starts failing and say when it recovers. Debug logs every failure."""
        was_working = self._working.get(what, True)
        if error:
            log.debug("%s: %s failed: %s", self.name, what, detail or error)
        if error and was_working:
            log.warning("%s: %s failed: %s", self.name, what, error)
        elif not error and not was_working:
            log.info("%s: %s works again", self.name, what)
        self._working[what] = not error

    def _refresh_identity(self) -> None:
        if not self._target.has_credentials:
            return
        now = self._clock()
        if self._identity_read is not None and now - self._identity_read < IDENTITY_REFRESH:
            return
        try:
            self._identity = read_identity(self._pdu)
        except PDUError as error:
            self._report("reading identity", type(error).__name__, cause_chain(error))
            return
        self._identity_read = now
        self._report("reading identity", None)

    def _refresh_outlets(self, status: Status) -> None:
        """Read outlet names and delays, which only Home Assistant uses."""
        if self._mqtt is None or not self._target.has_credentials:
            return
        now = self._clock()
        if self._outlets_read is not None and now - self._outlets_read < OUTLET_REFRESH:
            return
        try:
            self._outlets = self._pdu.get_outlets(status)
        except PDUError as error:
            self._report("reading outlet settings", type(error).__name__, cause_chain(error))
            return
        self._outlets_read = now
        self._report("reading outlet settings", None)

    def command(self, outlet: int, on: bool) -> None:
        """Ask for an outlet to be switched. Safe to call from any thread."""
        self._commands.put((outlet, on, self._clock()))
        self._wake.set()

    def handle_commands(self, stop: threading.Event | None = None) -> None:
        """Send the commands queued so far. Later arrivals wait, so polls are not starved."""
        for _ in range(self._commands.qsize()):
            if stop and stop.is_set():
                return
            self._switch(*self._commands.get())

    def _switch(self, outlet: int, on: bool, received: float) -> None:
        what = f"outlet {outlet} {'on' if on else 'off'}"
        if self._clock() - received > COMMAND_EXPIRY:
            log.warning("%s: %s: dropped, it waited too long", self.name, what)
            return
        # Never retried: after a failure the outlet's state is unknown until it is read.
        try:
            (self._pdu.turn_on if on else self._pdu.turn_off)(outlet)
            log.info("%s: %s: accepted", self.name, what)
        except PDUError as error:
            log.warning("%s: %s failed: %s", self.name, what, type(error).__name__)
            log.debug("%s: %s", self.name, cause_chain(error))
        delay = FALLBACK_DELAY
        if self._outlets:
            settings = self._outlets[outlet - 1]
            delay = settings.on_delay if on else settings.off_delay
        now = self._clock()
        self._read_backs += [now + 1, now + delay + 1]

    def read_back_due(self) -> None:
        """After a command: read the outlets again and tell Home Assistant."""
        now = self._clock()
        if not any(at <= now for at in self._read_backs):
            return
        self._read_backs = [at for at in self._read_backs if at > now]
        try:
            status = self._pdu.get_status()
        except PDUError as error:  # the next regular poll reports it
            log.debug("%s: read-back failed: %s", self.name, cause_chain(error))
            return
        self._publish_mqtt(status)

    def _authorization(self, status: Status | None, refused: bool) -> str | None:
        """What to report about the password: "ok", "failed", "none" or nothing."""
        if refused:
            return "failed"
        if status is None:
            return None  # unreachable: whatever was known may be stale
        if not self._target.has_credentials:
            return "none"
        accepted = self._pdu.password_accepted
        if accepted is None:
            return None
        return "ok" if accepted else "failed"

    def _publish_mqtt(self, status: Status | None) -> str | None:
        """Send the reading, or mark the PDU unavailable. Returns an error, or None."""
        if self._mqtt is None:
            return None
        if status is None:
            error = self._mqtt.publish_unavailable(self.name)
        else:
            features = Features(
                self._control,
                self._target.has_credentials,
                tuple(outlet.name for outlet in self._outlets),
            )
            error = self._mqtt.publish_status(self.name, status, self._identity, features)
        self._report("publishing to MQTT", error)
        return error

    def poll_once(self) -> bool:
        """Read and push once. True if both worked."""
        status, read_error, read_detail, refused = None, None, "", False
        started = time.monotonic()
        try:
            status = self._pdu.get_status()
            log.debug("%s: read status in %.2f s", self.name, time.monotonic() - started)
        except PDUError as error:
            read_error = type(error).__name__
            read_detail = cause_chain(error)
            refused = isinstance(error, AuthenticationError)
        self._report("reading", read_error, read_detail)
        if status is not None:
            self._last_success = time.time()
            self._refresh_identity()
            self._refresh_outlets(status)

        resource = resource_attributes(self._target, self._identity, self._otlp)
        limits = self._identity.limits if self._identity else None
        authorization = self._authorization(status, refused)
        points = build_points(self.name, status, self._last_success, limits, authorization)
        mqtt_worked = self._publish_mqtt(status) is None
        previous = self.snapshot
        self.snapshot = Snapshot(
            resource=resource,
            points=points,
            push_ok=previous.push_ok if previous else None,
            read_error=read_error,
            push_error=previous.push_error if previous else None,
            finished=self._clock(),
        )
        worked = status is not None and mqtt_worked
        if self._otlp is None:
            return worked

        push_error, push_detail = None, ""
        try:
            send(self._otlp, encode(resource, points, time.time_ns(), self._start_ns))
            log.debug("%s: pushed %d points", self.name, len(points))
        except PushError as error:
            push_error, push_detail = str(error), error.detail
        self._report("pushing", push_error, push_detail)
        self.snapshot = replace(self.snapshot, push_ok=push_error is None, push_error=push_error)
        return worked and push_error is None

    def _guarded(self, what: str, work: Callable[[], object]) -> None:
        try:
            work()
        except Exception as error:  # a bug must not silently end monitoring
            log.error("%s: %s failed unexpectedly: %s", self.name, what, type(error).__name__)
            log.debug("%s: %s\n%s", self.name, cause_chain(error), frames(error))

    def run(self, stop: threading.Event) -> None:
        next_poll = time.monotonic()
        while not stop.is_set():
            self._wake.clear()  # before draining, so a command arriving now is not missed
            self._guarded("command", lambda: self.handle_commands(stop))
            self._guarded("read-back", self.read_back_due)
            if not stop.is_set() and time.monotonic() >= next_poll:
                next_poll = time.monotonic() + self._interval
                self._guarded("poll", self.poll_once)
            # Short slices, so that stop and due read-backs are noticed.
            self._wake.wait(max(0.0, min(0.2, next_poll - time.monotonic())))

    def stalled(self, now: float) -> bool:
        """True if no poll has finished for far longer than it should take."""
        finished = self.snapshot.finished if self.snapshot else self._created
        allowed = 3 * self._interval + 6 * PDU_TIMEOUT
        if self._otlp:
            allowed += self._otlp.timeout
        return now - finished > allowed
