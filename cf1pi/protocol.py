"""CYCplus F1 frame protocol, reverse engineered from the CYCplus app (see docs/PROTOCOL.md).

    header | len | cmd | seq | data[len] | checksum (2 B, big-endian)

header: 55 A5 app -> fan, AA 5A fan -> app; checksum = ~(len + cmd + seq + data) & 0xFFFF.
Port of Sources/CF1Profiles/FanProtocol.swift.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional

APP_HEADER = bytes([0x55, 0xA5])
FAN_HEADER = bytes([0xAA, 0x5A])

CMD_ACK = 0xFF
CMD_HR_RANGE = 0x03       # app -> fan: set; fan -> app: the new range (confirmation)
CMD_POWER_RANGE = 0x04    # app -> fan: set; fan -> app: the new range (confirmation)
CMD_SENSOR_STATUS = 0x06  # fan -> app
CMD_SENSOR = 0x07         # fan -> app: sensor found while searching; app -> fan: pair this sensor
CMD_SEARCH = 0x09         # app -> fan
CMD_PAIR_RESULT = 0x0A    # fan -> app
CMD_SETTINGS = 0x10       # fan -> app on connect: settings block

SENSOR_TYPE_HR = 0x02


def checksum(body: Iterable[int]) -> int:
    return ~sum(body) & 0xFFFF


def frame(cmd: int, seq: int, data: bytes = b"", header: bytes = APP_HEADER) -> bytes:
    body = bytes([len(data), cmd, seq]) + bytes(data)
    s = checksum(body)
    return bytes(header) + body + bytes([s >> 8, s & 0xFF])


def ack(seq: int) -> bytes:
    return frame(CMD_ACK, seq)


def search(seq: int) -> bytes:
    return frame(CMD_SEARCH, seq, bytes([SENSOR_TYPE_HR]))


def pair(ant_id: int, seq: int) -> bytes:
    """The meaning of the leading and trailing 0x00 is unknown; they are sent exactly as the app does."""
    return frame(CMD_SENSOR, seq, b"\x00" + ant_id_bytes(ant_id) + b"\x00")


def power_range_data(min_w: int, max_w: int) -> bytes:
    """Maximum, then minimum, each 2 bytes little-endian (watts)."""
    return bytes([max_w & 0xFF, (max_w >> 8) & 0xFF, min_w & 0xFF, (min_w >> 8) & 0xFF])


def set_power_range(min_w: int, max_w: int, seq: int) -> bytes:
    return frame(CMD_POWER_RANGE, seq, power_range_data(min_w, max_w))


def hr_range_data(min_bpm: int, max_bpm: int) -> bytes:
    """Maximum, then minimum, 1 byte each (bpm)."""
    return bytes([max(0, min(255, max_bpm)), max(0, min(255, min_bpm))])


def set_hr_range(min_bpm: int, max_bpm: int, seq: int) -> bytes:
    return frame(CMD_HR_RANGE, seq, hr_range_data(min_bpm, max_bpm))


def ant_id_bytes(ant_id: int) -> bytes:
    """ANT+ device number as 3 bytes, little-endian (20-bit extended device numbers fit)."""
    return bytes([ant_id & 0xFF, (ant_id >> 8) & 0xFF, (ant_id >> 16) & 0xFF])


def ant_id(b: bytes) -> int:
    b = bytes(b[:3])
    if len(b) != 3:
        return 0
    return b[0] | b[1] << 8 | b[2] << 16


@dataclass(frozen=True)
class FanFrame:
    cmd: int
    seq: int
    data: bytes


@dataclass(frozen=True)
class FanSettings:
    """Settings block the fan sends on connect (cmd 0x10). Bytes 7-12 have the layout of the HR range
    (0x03) and power range (0x04) commands; the rest is unknown."""
    raw: bytes

    @property
    def hr_max(self) -> int:
        return self.raw[7]

    @property
    def hr_min(self) -> int:
        return self.raw[8]

    @property
    def power_max(self) -> int:
        return self.raw[9] | self.raw[10] << 8

    @property
    def power_min(self) -> int:
        return self.raw[11] | self.raw[12] << 8

    @property
    def hex(self) -> str:
        return " ".join(f"{b:02X}" for b in self.raw)


# Messages: small tuples-like dataclasses, compared by value in tests.
@dataclass(frozen=True)
class HRStatus:
    ant_id: int
    connected: bool


@dataclass(frozen=True)
class HRFound:
    ant_id: int
    rssi: int


@dataclass(frozen=True)
class HRPairResult:
    accepted: bool


@dataclass(frozen=True)
class Settings:
    settings: FanSettings


@dataclass(frozen=True)
class PowerRange:
    min: int
    max: int


@dataclass(frozen=True)
class HRRange:
    min: int
    max: int


@dataclass(frozen=True)
class Ack:
    seq: int


@dataclass(frozen=True)
class Other:
    cmd: int


def decode(f: FanFrame):
    """What a fan frame means for us."""
    d = f.data
    if f.cmd == CMD_SENSOR_STATUS and len(d) >= 6 and d[0] == SENSOR_TYPE_HR:
        return HRStatus(ant_id(d[3:]), d[2] == 1)
    if f.cmd == CMD_SENSOR and len(d) >= 6 and d[0] == SENSOR_TYPE_HR:
        rssi = d[5] - 256 if d[5] > 127 else d[5]
        return HRFound(ant_id(d[2:]), rssi)
    if f.cmd == CMD_PAIR_RESULT and len(d) >= 2 and d[0] == SENSOR_TYPE_HR:
        return HRPairResult(d[1] == 1)
    if f.cmd == CMD_SETTINGS and len(d) >= 13:
        return Settings(FanSettings(bytes(d)))
    if f.cmd == CMD_POWER_RANGE and len(d) == 4:
        return PowerRange(d[2] | d[3] << 8, d[0] | d[1] << 8)
    if f.cmd == CMD_HR_RANGE and len(d) == 2:
        return HRRange(d[1], d[0])
    if f.cmd == CMD_ACK:
        return Ack(f.seq)
    return Other(f.cmd)


class FrameParser:
    """Assembles frames from notifications; copes with frames that are split or glued together and
    resynchronizes on a bad checksum."""

    def __init__(self, header: bytes = FAN_HEADER):
        self.header = bytes(header)
        self.buffer = bytearray()

    def feed(self, chunk: bytes) -> List[FanFrame]:
        self.buffer += chunk
        frames: List[FanFrame] = []
        while True:
            start = self._find()
            if start is None:
                self.buffer = bytearray(self.header[:1]) if self.buffer[-1:] == self.header[:1] else bytearray()
                return frames
            del self.buffer[:start]
            if len(self.buffer) < 3:
                return frames
            n = self.buffer[2]
            total = 7 + n
            if len(self.buffer) < total:
                return frames
            body = self.buffer[2:5 + n]
            s = self.buffer[total - 2] << 8 | self.buffer[total - 1]
            if s != checksum(body):
                del self.buffer[:1]
                continue
            frames.append(FanFrame(self.buffer[3], self.buffer[4], bytes(self.buffer[5:5 + n])))
            del self.buffer[:total]

    def _find(self) -> Optional[int]:
        i = self.buffer.find(self.header)
        return None if i < 0 else i
