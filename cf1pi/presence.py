"""Which straps are worn and whether the fan is on, from Bluetooth advertisements.
Port of StrapPresence / FanPresence in Sources/CF1Profiles/StrapWatcher.swift."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

FAN_NAME_PREFIX = "F1_"     # "F1_E2C6"


def ant_id_from_name(name: Optional[str]) -> Optional[int]:
    """Garmin straps put their ANT+ ID in the advertised name: "HRM200:204518", "HRMPro+:227435"."""
    if not name or ":" not in name:
        return None
    digits = name.rsplit(":", 1)[1]
    if not (1 <= len(digits) <= 7) or not digits.isascii() or not digits.isdigit():
        return None
    value = int(digits)
    return value if 1 <= value <= 0xFFFFF else None


@dataclass
class Strap:
    ant_id: int
    rssi: int
    last_seen: float


class StrapPresence:
    """A Garmin strap only advertises while worn. It counts as gone after `absence_timeout` without an
    advertisement: a strap connected to an app advertises only about every 10 s, and Garmin straps keep
    advertising for a while after being taken off."""

    def __init__(self, absence_timeout: float = 60):
        self.absence_timeout = absence_timeout
        self.straps: Dict[int, Strap] = {}

    def seen(self, ant_id: int, rssi: int, now: float) -> List[Tuple[str, int]]:
        new = ant_id not in self.straps
        self.straps[ant_id] = Strap(ant_id, rssi, now)
        return [("appeared", ant_id)] if new else []

    def tick(self, now: float) -> List[Tuple[str, int]]:
        gone = sorted(i for i, s in self.straps.items() if now - s.last_seen > self.absence_timeout)
        for i in gone:
            del self.straps[i]
        return [("disappeared", i) for i in gone]

    def shift(self, seconds: float):
        """Listening was paused (while we talk to the fan): that time does not count as silence."""
        for s in self.straps.values():
            s.last_seen += seconds

    def reset(self) -> List[Tuple[str, int]]:
        gone = sorted(self.straps)
        self.straps = {}
        return [("disappeared", i) for i in gone]


class FanPresence:
    """The fan advertises (about every 1.3 s) while it is on and nothing is connected to it. A first
    advertisement after more than `silence_before_on` means it was just turned on; our own sessions keep it
    silent for well under that. For display, `silence_before_off` of silence means off (or busy)."""

    def __init__(self, silence_before_on: float = 120, silence_before_off: float = 30):
        self.silence_before_on = silence_before_on
        self.silence_before_off = silence_before_off
        self.last_seen: Optional[float] = None

    def seen(self, now: float) -> bool:
        """True when this advertisement means the fan was just turned on."""
        turned_on = self.last_seen is None or now - self.last_seen > self.silence_before_on
        self.last_seen = now
        return turned_on

    def connected(self, now: float):
        """One of our sessions was just connected: the fan is on, though silent meanwhile."""
        self.last_seen = now

    def reset(self):
        self.last_seen = None

    def is_on(self, now: float) -> bool:
        return self.last_seen is not None and now - self.last_seen <= self.silence_before_off
