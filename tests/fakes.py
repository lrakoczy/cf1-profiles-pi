"""Simulated fan and clock, the same as in the macOS app's tests. The fan behaves like the one in docs/captures/."""
from __future__ import annotations

from typing import Dict, List, Optional

from cf1pi import protocol as P
from cf1pi.profiles import Profile, Store
from cf1pi.session import Cancellable, FanSession, FanTransport, Scheduler, SessionResult, TransportEvent


def hx(s: str) -> bytes:
    return bytes.fromhex(s.replace(" ", ""))


class FakeScheduler(Scheduler):
    class Item(Cancellable):
        def __init__(self, t, block):
            self.time, self.block, self.cancelled = t, block, False

        def cancel(self):
            self.cancelled = True

    def __init__(self):
        self.now = 0.0
        self.items: List[FakeScheduler.Item] = []

    def after(self, seconds, block):
        item = FakeScheduler.Item(self.now + seconds, block)
        self.items.append(item)
        return item

    def advance(self, seconds):
        """Runs everything due within `seconds`, in time order (including items scheduled meanwhile)."""
        end = self.now + seconds
        while True:
            due = [i for i in self.items if not i.cancelled and i.time <= end]
            if not due:
                break
            nxt = min(due, key=lambda i: i.time)
            self.items.remove(nxt)
            self.now = nxt.time
            nxt.block()
        self.now = end


class FakeFan(FanTransport):
    """Replies arrive 0.1-3 s after a write, like the real fan."""

    def __init__(self, scheduler: FakeScheduler):
        self.scheduler = scheduler
        self.on_event = None
        self.reachable = True
        self.paired_id: Optional[int] = None
        self.transmitting: Dict[int, int] = {}          # ANT+ ID -> RSSI
        self.settings = bytearray(hx("C8 77 64 04 14 64 00 A5 87 72 01 C8 00 14 28 3C 50 64"))  # HR 135-165, 200-370 W
        self.reject_pairing = False
        self.ignore_ranges = False
        self.send_settings = True
        self.connected_on_connect: Optional[bool] = None
        self.written: List[P.FanFrame] = []
        self.raw_written: List[bytes] = []
        self.connects = 0
        self.disconnects = 0
        self._parser = P.FrameParser(P.APP_HEADER)
        self._seq = 0
        self._connected = False

    @property
    def fan_settings(self) -> P.FanSettings:
        return P.FanSettings(bytes(self.settings))

    @property
    def commands(self) -> List[P.FanFrame]:
        return [f for f in self.written if f.cmd != P.CMD_ACK]

    @property
    def acks(self) -> List[int]:
        return [f.seq for f in self.written if f.cmd == P.CMD_ACK]

    def connect(self):
        self.connects += 1
        if not self.reachable:
            return
        self._connected = True
        self._later(0.5, lambda: self.on_event and self.on_event(TransportEvent("ready", name="F1_E2C6")))
        if self.send_settings:
            self._send(0x10, bytes(self.settings), 0.8)
        if self.paired_id is not None:
            self._status(self.paired_id, self.connected_on_connect, 0.9)

    def write(self, data: bytes):
        self.raw_written.append(bytes(data))
        for f in self._parser.feed(data):
            self.written.append(f)
            if f.cmd == P.CMD_ACK:
                continue
            self._send(0xFF, b"", 0.1, seq=f.seq)
            if f.cmd == P.CMD_SEARCH:
                if self.paired_id is not None:
                    self._status(self.paired_id, False, 0.2)
                t = 1.0
                for i, rssi in sorted(self.transmitting.items()):
                    self._send(0x07, bytes([0x02, 0x00]) + P.ant_id_bytes(i) + bytes([rssi & 0xFF]), t)
                    t += 1
            elif f.cmd == P.CMD_POWER_RANGE and not self.ignore_ranges and len(f.data) == 4:
                self.settings[9:13] = f.data
                self._send(0x04, f.data, 0.3)
            elif f.cmd == P.CMD_HR_RANGE and not self.ignore_ranges and len(f.data) == 2:
                self.settings[7:9] = f.data
                self._send(0x03, f.data, 0.3)
            elif f.cmd == P.CMD_SENSOR:
                i = P.ant_id(f.data[1:])
                # The real fan rejects a strap it does not hear (measured 6 Dec 2026).
                rejected = self.reject_pairing or i not in self.transmitting
                self._send(0x0A, bytes([0x02, 0x00 if rejected else 0x01]), 0.3)
                if rejected:
                    continue
                self.paired_id = i
                self._status(i, False, 0.5)
                if i in self.transmitting:
                    self._status(i, True, 3)

    def disconnect(self):
        self.disconnects += 1
        self._connected = False

    def _status(self, i, connected, after):
        on = (i in self.transmitting) if connected is None else connected
        self._send(0x06, bytes([0x02, 0x00, 1 if on else 0]) + P.ant_id_bytes(i), after)

    def _send(self, cmd, data, after, seq=None):
        if seq is None:
            self._seq = (self._seq + 1) & 0xFF
            seq = self._seq
        frame = P.frame(cmd, seq, data, P.FAN_HEADER)
        self._later(after, lambda: self.on_event and self.on_event(TransportEvent("data", data=frame)))

    def _later(self, t, block):
        def run():
            if self._connected:
                block()
        self.scheduler.after(t, run)


LUKASZ = Profile(name="Łukasz", ant_id=204518, power_min=200, power_max=370, hr_min=135, hr_max=165)
ZONA = Profile(name="Żona", ant_id=227435, power_min=100, power_max=200, hr_min=120, hr_max=160)
PROFILES = [LUKASZ, ZONA]


def setup(paired: Optional[int] = LUKASZ.ant_id, transmitting=None):
    s = FakeScheduler()
    fan = FakeFan(s)
    fan.paired_id = paired
    fan.transmitting = dict(transmitting or {})
    return fan, s


def run_session(fan, scheduler, mode, profiles=PROFILES) -> Optional[SessionResult]:
    out = []
    session = FanSession(fan, profiles, mode, scheduler)
    session.on_finish = out.append
    session.start()
    scheduler.advance(120)
    return out[0] if out else None


def memory_store(profiles=PROFILES) -> Store:
    store = Store(None)
    store.profiles = list(profiles)
    return store
