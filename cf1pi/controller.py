"""Runs fan sessions one at a time, merges requests, retries, and turns strap and fan events into checks.
Port of SwitchController and StrapTriggers in Sources/CF1Profiles/SwitchController.swift."""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable, Iterable, Optional

from . import session as S
from .profiles import Profile, Store

log = logging.getLogger("cf1.switch")

RETRY_INTERVAL = 30
MAX_RETRIES = 10
FAN_RETRIES = 3          # event checks when the fan is not found (the phone app or a Mac may hold it)
REQUEST_DELAY = 5        # strap events are coalesced


@dataclass(frozen=True)
class State:
    kind: str = "idle"           # "idle", "running", "waitingToRetry"
    phase: str = ""
    attempt: int = 0
    of: int = 0


IDLE = State()


@dataclass(frozen=True)
class Retry:
    attempt: int
    max: int
    on_no_strap: bool        # also when no known strap transmits, not only when the fan is not found


class SwitchController:
    def __init__(self, store: Store, scheduler: S.Scheduler, make_transport: Callable[[], S.FanTransport],
                 timing: S.SessionTiming = S.SessionTiming()):
        self.store = store
        self.scheduler = scheduler
        self.make_transport = make_transport
        self.timing = timing
        self.state = IDLE
        self.last_result: Optional[S.SessionResult] = None
        self.last_result_date: Optional[datetime] = None
        self.on_change: Optional[Callable[[], None]] = None
        self.on_session_start: Optional[Callable[[], None]] = None
        self.on_session_finished: Optional[Callable[[S.SessionResult], None]] = None
        self.request_jitter: Callable[[], float] = lambda: random.uniform(0, 10)
        self._session: Optional[S.FanSession] = None
        self._retry_timer: Optional[S.Cancellable] = None
        self._scan_completion: Optional[Callable[[S.SessionResult], None]] = None
        self._pending: Optional[tuple] = None        # (reason, retry, read_only)
        self._pending_timer: Optional[S.Cancellable] = None

    @property
    def is_busy(self) -> bool:
        return self.state.kind == "running"

    def _set_state(self, state: State):
        self.state = state
        self._changed()

    def _changed(self):
        if self.on_change:
            self.on_change()

    # Requests

    def run_auto(self, reason: str, retry: bool = False):
        self._run_auto(reason, Retry(1, MAX_RETRIES, True) if retry else None)

    def _run_auto(self, reason: str, retry: Optional[Retry]):
        log.info("Automatic switch: %s", reason)
        self._run(S.AUTO, retry)

    def request_auto(self, reason: str, retry: bool):
        """Automatic switch requested by an event. Requests within REQUEST_DELAY (+ jitter) are merged; one
        arriving while a session runs is carried out after it. If the fan is not found it is tried again
        (FAN_RETRIES); with `retry` also while no known strap transmits (MAX_RETRIES)."""
        if self._pending:
            r, rt, _ = self._pending
            self._pending = (f"{r}; {reason}", rt or retry, False)
        else:
            self._pending = (reason, retry, False)
        self._schedule_pending()

    def request_read(self, reason: str):
        """Reads what is set on the fan without changing anything. An automatic switch requested meanwhile
        reads the fan anyway."""
        if self._pending:
            r, rt, ro = self._pending
            self._pending = (f"{r}; {reason}", rt, ro)
        else:
            self._pending = (reason, False, True)
        self._schedule_pending()

    def _schedule_pending(self):
        if self._pending_timer:
            self._pending_timer.cancel()
        self._pending_timer = self.scheduler.after(REQUEST_DELAY + self.request_jitter(), self._fire_pending)

    def _fire_pending(self):
        self._pending_timer = None
        if self._session is not None or self._pending is None:
            return                                  # a running session fires it when it ends
        reason, retry, read_only = self._pending
        self._pending = None
        if read_only:
            log.info("Reading the fan: %s", reason)
            self._run(S.READ, None)
        else:
            self._run_auto(reason, Retry(1, MAX_RETRIES, True) if retry else Retry(1, FAN_RETRIES, False))

    def force(self, profile: Profile):
        log.info("Switch to %s", profile.name)
        self._run(S.force(profile), None)

    def scan(self, completion: Callable[[S.SessionResult], None]) -> bool:
        """Lists the straps that are transmitting. False when another session is running."""
        if self._session is not None:
            return False
        self._scan_completion = completion
        self._run(S.SCAN, None)
        return True

    def stop(self):
        if self._retry_timer:
            self._retry_timer.cancel()
            self._retry_timer = None
        if self._session:
            self._session.cancel()
        if self.state.kind == "waitingToRetry":
            self._set_state(IDLE)

    # Sessions

    def _run(self, mode: S.Mode, retry: Optional[Retry]):
        if self._session is not None:
            log.info("A session is already running - request ignored")
            return
        if self._retry_timer:
            self._retry_timer.cancel()
            self._retry_timer = None
        if self.on_session_start:
            self.on_session_start()
        session = S.FanSession(self.make_transport(), self.store.profiles, mode, self.scheduler, self.timing)
        self._session = session
        session.on_log = lambda text: log.debug("%s", text)
        session.on_phase = lambda phase: phase != "done" and self._set_state(State("running", phase))
        session.on_finish = lambda result: self._finished(result, mode, retry)
        session.start()

    def _finished(self, result: S.SessionResult, mode: S.Mode, retry: Optional[Retry]):
        self._session = None
        log.info("Result: %s, power %s, HR %s, paired %s", result.outcome, result.power, result.hr,
                 result.paired_ant_id)
        if mode.kind == "scan":
            completion, self._scan_completion = self._scan_completion, None
            if completion:
                completion(result)
        elif mode.kind == "read" and result.outcome != S.CHECKED:
            pass                                    # the phone app may be connected: keep what we knew
        else:
            self.last_result_date = datetime.now().astimezone()
            self.last_result = result
        if self.on_session_finished:
            self.on_session_finished(result)
        if result.fan_name and self._pending is not None and self._pending[2]:
            log.info("Not reading the fan again (%s): it was just read", self._pending[0])
            self._pending = None
            if self._pending_timer:
                self._pending_timer.cancel()
                self._pending_timer = None

        o = result.outcome
        if (mode.kind == "auto" and retry and retry.attempt < retry.max
                and (o == S.FAN_NOT_FOUND or (retry.on_no_strap and o == S.NO_STRAP_FOUND))):
            self._set_state(State("waitingToRetry", attempt=retry.attempt, of=retry.max))
            nxt = replace(retry, attempt=retry.attempt + 1)
            self._retry_timer = self.scheduler.after(RETRY_INTERVAL, lambda: self._run(S.AUTO, nxt))
        else:
            self._set_state(IDLE)
        if self._pending is not None and self._pending_timer is None:
            self._schedule_pending()


class Triggers:
    """Turns strap and fan events into checks."""

    def __init__(self, store: Store, controller: SwitchController):
        self.store = store
        self.controller = controller

    def strap_event(self, event: tuple, present: Iterable[int]):
        """`present`: ANT+ IDs of all straps heard right now (after the event)."""
        if not self.store.auto_switch:
            return
        kind, ant_id = event
        known = self.store.known_ids
        if kind == "appeared" and ant_id in known:
            # The fan may still be off, or not hear the strap yet: keep trying for a few minutes.
            self.controller.request_auto(f"strap {ant_id} put on", retry=True)
        elif kind == "disappeared" and ant_id in known and known & set(present):
            # Someone else's strap is still on: the fan may have to move to it.
            self.controller.request_auto(f"strap {ant_id} taken off", retry=False)

    def fan_turned_on(self, present: Iterable[int]):
        """If a rider already wears a strap, make sure the fan uses it; otherwise just read the fan."""
        if self.store.auto_switch and self.store.known_ids & set(present):
            self.controller.request_auto("fan turned on", retry=True)
        else:
            self.controller.request_read("fan turned on")
