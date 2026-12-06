"""Bluetooth on Linux (BlueZ) through bleak: passive listening to straps and the fan, and the connection to
the fan's Nordic UART service. Port of StrapWatcher.swift and BluetoothTransport.swift."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, Optional, Set

from bleak import BleakClient, BleakScanner

from .presence import FAN_NAME_PREFIX, FanPresence, StrapPresence, ant_id_from_name
from .session import FanTransport, TransportEvent

log = logging.getLogger("cf1.ble")

UART_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
UART_TX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"    # app -> fan, write without response
UART_RX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"    # fan -> app, notify
TICK = 5


class Watcher:
    """Listens to advertisements (nothing is connected to) and reports straps put on and taken off and the
    fan being turned on. Listening is paused while we talk to the fan (the Pi 3's radio copes badly with
    scanning and connecting at once); that time does not count as silence."""

    def __init__(self):
        self.presence = StrapPresence()
        self.fan = FanPresence()
        self.on_strap_event: Optional[Callable[[tuple], None]] = None
        self.on_fan_on: Optional[Callable[[], None]] = None
        self.on_change: Optional[Callable[[], None]] = None
        self.fan_device = None
        self.fan_device_seen = 0.0
        self.fan_is_on = False
        self._scanner: Optional[BleakScanner] = None
        self._paused_at: Optional[float] = None
        self._pause_count = 0
        self._lock = asyncio.Lock()
        self._tick_task: Optional[asyncio.Task] = None

    @staticmethod
    def now() -> float:
        return time.monotonic()

    def present_ids(self) -> Set[int]:
        return set(self.presence.straps)

    async def start(self):
        self._scanner = BleakScanner(detection_callback=self._on_advertisement)
        await self._scanner.start()
        log.info("Listening for HR straps and the fan")
        self._tick_task = asyncio.get_running_loop().create_task(self._ticker())

    async def stop(self):
        if self._tick_task:
            self._tick_task.cancel()
        if self._scanner and self._paused_at is None:
            await self._scanner.stop()

    async def pause(self):
        async with self._lock:
            self._pause_count += 1
            if self._pause_count == 1 and self._scanner:
                self._paused_at = self.now()
                try:
                    await self._scanner.stop()
                except Exception as e:                      # noqa: BLE001
                    log.warning("Could not stop scanning: %s", e)

    async def resume(self):
        async with self._lock:
            self._pause_count = max(0, self._pause_count - 1)
            if self._pause_count == 0 and self._paused_at is not None and self._scanner:
                self.presence.shift(self.now() - self._paused_at)
                self._paused_at = None
                try:
                    await self._scanner.start()
                except Exception as e:                      # noqa: BLE001
                    log.error("Could not restart scanning: %s", e)

    def fan_connected(self):
        self.fan.connected(self.now())
        self._update_fan_on()

    async def _ticker(self):
        while True:
            await asyncio.sleep(TICK)
            if self._paused_at is None:
                self._emit(self.presence.tick(self.now()))
            self._update_fan_on()

    def _on_advertisement(self, device, adv):
        name = adv.local_name or device.name
        now = self.now()
        if name and name.startswith(FAN_NAME_PREFIX):
            self.fan_device, self.fan_device_seen = device, now
            turned_on = self.fan.seen(now)
            self._update_fan_on()
            if turned_on:
                log.info("Fan %s turned on (%s dBm)", name, adv.rssi)
                if self.on_fan_on:
                    self.on_fan_on()
            return
        ant_id = ant_id_from_name(name)
        if ant_id is None:
            return
        self._emit(self.presence.seen(ant_id, adv.rssi, now))

    def _update_fan_on(self):
        on = self.fan.is_on(self.now())
        if on != self.fan_is_on:
            self.fan_is_on = on
            log.info("Fan %s", "advertising" if on else "silent")
            self._changed()

    def _emit(self, events):
        for e in events:
            log.info("Strap %s %s", e[1], e[0])
            if self.on_strap_event:
                self.on_strap_event(e)
        if events:
            self._changed()

    def _changed(self):
        if self.on_change:
            self.on_change()


class BleakTransport(FanTransport):
    """One connection to the fan. Keeps trying to find and connect until the session gives up (its connect
    timeout), so a fan that is busy with a phone or a Mac for a moment is picked up when it is free."""

    def __init__(self, watcher: Watcher, remember_address: Callable[[str], None] = lambda a: None):
        self.watcher = watcher
        self.remember_address = remember_address
        self.on_event = None
        self._client: Optional[BleakClient] = None
        self._task: Optional[asyncio.Task] = None
        self._writes: "asyncio.Queue[bytes]" = asyncio.Queue()
        self._writer: Optional[asyncio.Task] = None
        self._closing = False

    def connect(self):
        self._task = asyncio.get_running_loop().create_task(self._connect())

    def write(self, data: bytes):
        self._writes.put_nowait(bytes(data))

    def disconnect(self):
        self._closing = True
        asyncio.get_running_loop().create_task(self._close())

    def _emit(self, event: TransportEvent):
        if self.on_event and not self._closing:
            self.on_event(event)

    async def _connect(self):
        await self.watcher.pause()
        while not self._closing:
            try:
                device = None
                if self.watcher.fan_device and Watcher.now() - self.watcher.fan_device_seen < 10:
                    device = self.watcher.fan_device
                else:
                    device = await BleakScanner.find_device_by_filter(
                        lambda d, ad: (ad.local_name or d.name or "").startswith(FAN_NAME_PREFIX), timeout=8)
                if device is None or self._closing:
                    continue
                log.info("Connecting to %s (%s)", device.name, device.address)
                client = BleakClient(device, disconnected_callback=self._on_disconnected)
                await client.connect(timeout=15)
                self._client = client
                if self._closing:
                    return
                await client.start_notify(UART_RX, self._on_notify)
                self.remember_address(device.address)
                self._writer = asyncio.get_running_loop().create_task(self._write_loop())
                self._emit(TransportEvent("ready", name=device.name or "CYCplus F1"))
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:                          # noqa: BLE001
                log.info("Connecting failed (%s), retrying", e)
                await self._drop_client()
                await asyncio.sleep(2)

    async def _write_loop(self):
        while True:
            data = await self._writes.get()
            try:
                await self._client.write_gatt_char(UART_TX, data, response=False)
            except Exception as e:                          # noqa: BLE001
                log.warning("Write failed: %s", e)

    def _on_notify(self, _char, data: bytearray):
        self._emit(TransportEvent("data", data=bytes(data)))

    def _on_disconnected(self, _client):
        if not self._closing:
            self._emit(TransportEvent("disconnected"))

    async def _drop_client(self):
        client, self._client = self._client, None
        if client:
            try:
                await client.disconnect()
            except Exception:                               # noqa: BLE001
                pass

    async def _close(self):
        if self._writer:
            self._writer.cancel()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):      # noqa: BLE001
                pass
        await self._drop_client()
        await self.watcher.resume()
