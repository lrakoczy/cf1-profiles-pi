"""One connect -> (search) -> pair -> power and HR range -> disconnect run against the fan, driven by fan
messages and timeouts. Same state machine and decisions as the macOS app's FanSession:

- auto: a connected strap is never replaced (not even one without a profile) and the fan is not even
  searched then, because searching makes it drop the strap;
- force (Switch To): pairs the rider's strap if the fan hears it; the fan rejects a strap it does not hear;
- scan: lists the straps, then restores the previous pairing;
- read: reads the paired strap and ranges, changes nothing.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import protocol as P
from .profiles import Profile


# --- Transport and timing abstractions (BlueZ in ble.py, fakes in tests) ----------------------------

@dataclass(frozen=True)
class TransportEvent:
    kind: str                 # "ready", "data", "failed", "disconnected"
    name: str = ""
    data: bytes = b""
    message: str = ""


class FanTransport:
    """One connection to the fan. Events are delivered on the event loop thread."""
    on_event: Optional[Callable[[TransportEvent], None]] = None

    def connect(self):
        raise NotImplementedError

    def write(self, data: bytes):
        raise NotImplementedError

    def disconnect(self):
        raise NotImplementedError


class Cancellable:
    def cancel(self):
        raise NotImplementedError


class Scheduler:
    def after(self, seconds: float, block: Callable[[], None]) -> Cancellable:
        raise NotImplementedError


class LoopScheduler(Scheduler):
    """Runs blocks on the asyncio event loop."""

    def __init__(self, loop: Optional[asyncio.AbstractEventLoop] = None):
        self.loop = loop

    def after(self, seconds, block):
        loop = self.loop or asyncio.get_event_loop()
        return loop.call_later(seconds, block)


# --- Results -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Outcome:
    kind: str                 # see the constants below
    ant_id: Optional[int] = None
    message: str = ""

    def __str__(self):
        return self.kind + (f"({self.ant_id})" if self.ant_id is not None else "") + \
            (f": {self.message}" if self.message else "")


UNCHANGED = Outcome("unchanged")
SWITCHED = Outcome("switched")
NO_STRAP_FOUND = Outcome("noStrapFound")      # no known strap transmits; previous pairing restored
SCANNED = Outcome("scanned")
CHECKED = Outcome("checked")                  # read only
FAN_NOT_FOUND = Outcome("fanNotFound")        # off, or another device is connected to it


def pair_failed(ant_id: int) -> Outcome:
    """The fan heard the strap but did not accept it or did not connect to it in time."""
    return Outcome("pairFailed", ant_id)


def strap_not_transmitting(ant_id: int) -> Outcome:
    """Switch To: the rider's strap is not transmitting, so it was not paired. Not a fault."""
    return Outcome("strapNotTransmitting", ant_id)


def failed(message: str) -> Outcome:
    return Outcome("failed", message=message)


# Range outcomes
NOT_NEEDED = "notNeeded"
ALREADY_SET = "alreadySet"
APPLIED = "applied"
NO_CONFIRMATION = "noConfirmation"
DIFFERS = "differs"                 # read only: the fan has another range than the profile
UNKNOWN_FAN_STATE = "unknownFanState"


@dataclass
class SessionResult:
    outcome: Outcome = UNCHANGED
    profile: Optional[Profile] = None
    paired_ant_id: Optional[int] = None     # HR strap paired in the fan at the end of the session
    paired_connected: bool = False
    power: str = NOT_NEEDED
    hr: str = NOT_NEEDED
    found: Dict[int, int] = field(default_factory=dict)   # straps heard while searching: ANT+ ID -> dBm
    fan_name: Optional[str] = None
    settings: Optional[P.FanSettings] = None


@dataclass
class SessionTiming:
    connect: float = 45     # finding and connecting to the fan. On the Pi 3 at -80 dBm a third or more of
                            # the attempts fail (0x3e), each costing ~5-10 s; 30 s (the Mac app) was too tight
    handshake: float = 4
    search: float = 12
    pair: float = 15
    range: float = 3


@dataclass(frozen=True)
class Mode:
    kind: str                       # "auto", "force", "scan", "read"
    profile: Optional[Profile] = None


AUTO = Mode("auto")
SCAN = Mode("scan")
READ = Mode("read")


def force(profile: Profile) -> Mode:
    return Mode("force", profile)


# --- Session -----------------------------------------------------------------------------------------

class FanSession:
    PHASES = ("idle", "connecting", "handshake", "searching", "pairing", "applyingRanges", "done")

    def __init__(self, transport: FanTransport, profiles: List[Profile], mode: Mode,
                 scheduler: Scheduler, timing: SessionTiming = SessionTiming()):
        self.transport = transport
        self.profiles = list(profiles)
        self.mode = mode
        self.scheduler = scheduler
        self.timing = timing
        self.phase = "idle"
        self.on_phase: Optional[Callable[[str], None]] = None
        self.on_finish: Optional[Callable[[SessionResult], None]] = None
        self.on_log: Optional[Callable[[str], None]] = None

        self._parser = P.FrameParser()
        self._seq = 0
        self._timer: Optional[Cancellable] = None
        self._hr_status: Optional[P.HRStatus] = None
        self._result = SessionResult()
        self._target: Optional[Profile] = None
        self._pairing_id: Optional[int] = None
        self._pair_accepted = False
        self._pending_ranges: List[str] = []
        self._current_range: Optional[str] = None

    def start(self):
        if self.phase != "idle":
            return
        self.transport.on_event = self._handle_event
        self._set("connecting")
        self._arm(self.timing.connect, lambda: self._finish(FAN_NOT_FOUND))
        self.transport.connect()

    def cancel(self):
        self._finish(failed("cancelled"))

    # Events

    def _handle_event(self, e: TransportEvent):
        if self.phase == "done":
            return
        if e.kind == "ready":
            self._result.fan_name = e.name
            self._log(f"connected to {e.name}")
            self._set("handshake")
            self._arm(self.timing.handshake, self._after_handshake)
        elif e.kind == "data":
            for f in self._parser.feed(e.data):
                if f.cmd != P.CMD_ACK:
                    self.transport.write(P.ack(f.seq))
                self._handle_message(P.decode(f))
        elif e.kind == "failed":
            self._finish(failed(e.message))
        elif e.kind == "disconnected":
            self._finish(failed("the fan disconnected"))

    def _handle_message(self, m):
        if isinstance(m, P.HRStatus):
            self._hr_status = m
            self._log(f"HR status: {m.ant_id} {'connected' if m.connected else 'not connected'}")
            if self.phase == "handshake" and self._result.settings is not None:
                self._after_handshake()
            if self.phase == "pairing" and m.ant_id == self._pairing_id and m.connected:
                self._pair_connected()
        elif isinstance(m, P.Settings):
            s = m.settings
            self._result.settings = s
            self._log(f"settings: {s.hex} (power {s.power_min}-{s.power_max} W, HR {s.hr_min}-{s.hr_max} bpm)")
            if self.phase == "handshake" and self._hr_status is not None:
                self._after_handshake()
        elif isinstance(m, P.HRFound):
            if self.phase == "searching":
                self._result.found[m.ant_id] = m.rssi
                self._log(f"found strap {m.ant_id} ({m.rssi} dBm)")
        elif isinstance(m, P.HRPairResult):
            if self.phase == "pairing":
                self._pair_accepted = m.accepted
                self._log(f"pair result: {'accepted' if m.accepted else 'rejected'}")
                if self._target is None:
                    # Restoring the previous strap: no need to wait for it to connect. The fan rejects a
                    # strap it does not hear (not worn), which is fine here.
                    self._finish(self._result.outcome)
                elif not m.accepted and self._pairing_id is not None:
                    self._finish(pair_failed(self._pairing_id))
        elif isinstance(m, P.PowerRange):
            self._log(f"power range now {m.min}-{m.max} W")
            t = self._target
            if self._current_range == "power" and t and (m.min, m.max) == (t.power_min, t.power_max):
                self._range_done(APPLIED)
        elif isinstance(m, P.HRRange):
            self._log(f"HR range now {m.min}-{m.max} bpm")
            t = self._target
            if self._current_range == "hr" and t and (m.min, m.max) == (t.hr_min, t.hr_max):
                self._range_done(APPLIED)

    # Steps

    def _after_handshake(self):
        if self.phase != "handshake":
            return
        self._cancel_timer()
        current = self._hr_status
        kind = self.mode.kind
        if kind == "auto":
            if current and current.connected:
                self._target = self._profile(current.ant_id)
                self._result.outcome = UNCHANGED
                self._mark_paired(current.ant_id, True)
                self._apply_ranges() if self._target else self._finish(UNCHANGED)
            else:
                self._start_search()
        elif kind == "force":
            profile = self.mode.profile
            self._target = profile
            if current and current.connected and current.ant_id == profile.ant_id:
                self._result.outcome = UNCHANGED
                self._mark_paired(current.ant_id, True)
                self._apply_ranges()
            else:
                self._start_search()
        elif kind == "scan":
            self._start_search()
        elif kind == "read":
            self._mark_paired(current.ant_id if current else None, current.connected if current else False)
            self._target = self._profile(current.ant_id) if current else None
            p = self._target
            if p:
                self._result.profile = p
                s = self._result.settings
                if s:
                    self._result.power = ALREADY_SET if (s.power_min, s.power_max) == (p.power_min, p.power_max) else DIFFERS
                    self._result.hr = ALREADY_SET if (s.hr_min, s.hr_max) == (p.hr_min, p.hr_max) else DIFFERS
                else:
                    self._result.power = self._result.hr = UNKNOWN_FAN_STATE
            self._finish(CHECKED)

    def _start_search(self):
        self._set("searching")
        self._result.found = {}
        self._send(P.search)
        self._arm(self.timing.search, self._search_done)

    def _search_done(self):
        if self.phase != "searching":
            return
        kind = self.mode.kind
        found = self._result.found
        if kind == "scan":
            self._result.outcome = SCANNED
            self._restore_or_finish()
        elif kind == "force":
            profile = self.mode.profile
            if profile.ant_id in found:
                self._result.outcome = SWITCHED
                self._pair(profile.ant_id)
            else:
                # The fan rejects pairing a strap it does not hear (measured 6 Dec 2026).
                self._result.outcome = strap_not_transmitting(profile.ant_id)
                self._restore_or_finish()
        elif kind == "auto":
            known = {i: r for i, r in found.items() if self._profile(i)}
            previous = self._hr_status.ant_id if self._hr_status else None
            if previous is not None and previous in found:
                # The paired strap is transmitting (it had only dropped out): keep it, whatever else
                # transmits and however strong.
                self._target = self._profile(previous)
                self._result.outcome = UNCHANGED
                self._pair(previous)
            elif known:
                best = max(known, key=lambda i: known[i])
                self._target = self._profile(best)
                self._result.outcome = SWITCHED
                self._pair(best)
            else:
                self._result.outcome = NO_STRAP_FOUND
                self._restore_or_finish()
        else:
            self._finish(CHECKED)

    def _restore_or_finish(self):
        """Searching makes the fan drop its strap, so pair the previous one again."""
        self._target = None
        if self._hr_status is not None:
            self._pair(self._hr_status.ant_id)
        else:
            self._finish(self._result.outcome)

    def _pair(self, ant_id: int):
        self._set("pairing")
        self._pairing_id = ant_id
        self._pair_accepted = False
        self._mark_paired(ant_id, False)
        self._send(lambda seq: P.pair(ant_id, seq))
        self._arm(self.timing.pair, self._pair_timed_out)

    def _pair_connected(self):
        self._cancel_timer()
        self._mark_paired(self._pairing_id, True)
        self._apply_ranges() if self._target else self._finish(self._result.outcome)

    def _pair_timed_out(self):
        if self.phase != "pairing" or self._pairing_id is None:
            return
        if self._target is None:
            self._finish(self._result.outcome)
        elif self._pair_accepted:
            self._apply_ranges()             # paired, the strap will connect once it transmits
        else:
            self._finish(pair_failed(self._pairing_id))

    def _apply_ranges(self):
        p = self._target
        if p is None:
            return self._finish(self._result.outcome)
        self._result.profile = p
        s = self._result.settings
        if s is None:
            self._result.power = self._result.hr = UNKNOWN_FAN_STATE
            return self._finish(self._result.outcome)
        self._pending_ranges = []
        if (s.power_min, s.power_max) == (p.power_min, p.power_max):
            self._result.power = ALREADY_SET
        else:
            self._pending_ranges.append("power")
        if (s.hr_min, s.hr_max) == (p.hr_min, p.hr_max):
            self._result.hr = ALREADY_SET
        else:
            self._pending_ranges.append("hr")
        self._next_range()

    def _next_range(self):
        """Sends the next range and waits for the fan to report it back, as it does to the CYCplus app."""
        p = self._target
        if p is None or not self._pending_ranges:
            return self._finish(self._result.outcome)
        kind = self._pending_ranges.pop(0)
        self._current_range = kind
        self._set("applyingRanges")
        if kind == "power":
            self._send(lambda seq: P.set_power_range(p.power_min, p.power_max, seq))
        else:
            self._send(lambda seq: P.set_hr_range(p.hr_min, p.hr_max, seq))
        self._arm(self.timing.range, lambda: self._range_done(NO_CONFIRMATION))

    def _range_done(self, outcome: str):
        if self.phase != "applyingRanges" or self._current_range is None:
            return
        self._cancel_timer()
        if self._current_range == "power":
            self._result.power = outcome
        else:
            self._result.hr = outcome
        self._current_range = None
        self._next_range()

    def _finish(self, outcome: Outcome):
        if self.phase == "done":
            return
        self._cancel_timer()
        self._result.outcome = outcome
        if outcome.kind == "pairFailed":
            self._result.paired_connected = False
        self._set("done")
        self.transport.on_event = None
        self.transport.disconnect()
        self._log(f"finished: {outcome}, power: {self._result.power}, HR: {self._result.hr}")
        if self.on_finish:
            self.on_finish(self._result)

    # Helpers

    def _profile(self, ant_id: Optional[int]) -> Optional[Profile]:
        return next((p for p in self.profiles if p.ant_id == ant_id), None)

    def _mark_paired(self, ant_id: Optional[int], connected: bool):
        self._result.paired_ant_id = ant_id
        self._result.paired_connected = connected

    def _send(self, build: Callable[[int], bytes]):
        self._seq = 1 if self._seq == 0xFF else self._seq + 1
        self.transport.write(build(self._seq))

    def _arm(self, seconds: float, block: Callable[[], None]):
        self._cancel_timer()
        self._timer = self.scheduler.after(seconds, block)

    def _cancel_timer(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None

    def _set(self, phase: str):
        self.phase = phase
        if self.on_phase:
            self.on_phase(phase)

    def _log(self, text: str):
        if self.on_log:
            self.on_log(text)
