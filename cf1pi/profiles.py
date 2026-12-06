"""Rider profiles and settings, saved as one JSON file. Port of Sources/CF1Profiles/Profiles.swift
(same JSON keys as the Mac app's profiles)."""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from typing import Callable, List, Optional

POWER_LIMITS = (0, 2000)
HR_LIMITS = (30, 240)
DEFAULT_HR = (100, 160)


@dataclass
class Profile:
    name: str
    ant_id: int
    power_min: int
    power_max: int
    hr_min: int = DEFAULT_HR[0]
    hr_max: int = DEFAULT_HR[1]
    id: str = field(default_factory=lambda: str(uuid.uuid4()).upper())

    def validation_errors(self) -> List[str]:
        errors = []
        if not self.name.strip():
            errors.append("name")
        if not (1 <= self.ant_id <= 0xFFFFF):
            errors.append("antID")
        lo, hi = POWER_LIMITS
        if not (lo <= self.power_min < self.power_max <= hi):
            errors.append("power")
        lo, hi = HR_LIMITS
        if not (lo <= self.hr_min < self.hr_max <= hi):
            errors.append("hr")
        return errors

    def to_json(self) -> dict:
        return {"id": self.id, "name": self.name, "antID": self.ant_id, "powerMin": self.power_min,
                "powerMax": self.power_max, "hrMin": self.hr_min, "hrMax": self.hr_max}

    @classmethod
    def from_json(cls, d: dict) -> "Profile":
        return cls(id=str(d.get("id") or uuid.uuid4()).upper(), name=str(d["name"]), ant_id=int(d["antID"]),
                   power_min=int(d["powerMin"]), power_max=int(d["powerMax"]),
                   hr_min=int(d.get("hrMin", DEFAULT_HR[0])), hr_max=int(d.get("hrMax", DEFAULT_HR[1])))


def validate(profiles: List[Profile]) -> List[str]:
    """Problems that prevent saving the whole list, as "<profile name>: <field>" codes."""
    errors = [f"{p.name or '?'}: {e}" for p in profiles for e in p.validation_errors()]
    ids = [p.ant_id for p in profiles]
    if len(set(ids)) != len(ids):
        errors.append("duplicateAntID")
    return errors


class Store:
    """Profiles and settings in a JSON file (written atomically)."""

    def __init__(self, path: Optional[str] = None):
        self.path = path
        self.profiles: List[Profile] = []
        self.auto_switch = True
        self.fan_address: Optional[str] = None
        self.on_change: Optional[Callable[[], None]] = None
        if path and os.path.exists(path):
            self._load()

    def _load(self):
        with open(self.path, encoding="utf-8") as f:
            d = json.load(f)
        self.profiles = [Profile.from_json(p) for p in d.get("profiles", [])]
        self.auto_switch = bool(d.get("settings", {}).get("autoSwitch", True))
        self.fan_address = d.get("fan", {}).get("address")

    def save(self):
        if self.path:
            d = {"profiles": [p.to_json() for p in self.profiles],
                 "settings": {"autoSwitch": self.auto_switch},
                 "fan": {"address": self.fan_address}}
            directory = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".profiles-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        if self.on_change:
            self.on_change()

    def set_profiles(self, profiles: List[Profile]):
        self.profiles = list(profiles)
        self.save()

    def profile(self, ant_id: int) -> Optional[Profile]:
        return next((p for p in self.profiles if p.ant_id == ant_id), None)

    def profile_by_id(self, pid: str) -> Optional[Profile]:
        return next((p for p in self.profiles if p.id == pid), None)

    @property
    def known_ids(self) -> set:
        return {p.ant_id for p in self.profiles}
