"""Service entry point: python -m cf1pi.app

Environment: CF1_STATE (JSON file, default ./state.json; systemd sets it under /var/lib/cf1-profiles),
CF1_PORT (default 8080), CF1_LOG (default INFO)."""
from __future__ import annotations

import asyncio
import logging
import os
import signal

from aiohttp import web

from .ble import BleakTransport, Watcher
from .controller import SwitchController, Triggers
from .profiles import Store
from .session import LoopScheduler
from .web import make_app

log = logging.getLogger("cf1")


async def main():
    logging.basicConfig(level=os.environ.get("CF1_LOG", "INFO"),
                        format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)   # the page polls every 2 s
    store = Store(os.environ.get("CF1_STATE", "state.json"))
    loop = asyncio.get_running_loop()
    watcher = Watcher()

    def remember(address: str):
        if store.fan_address != address:
            store.fan_address = address
            store.save()

    controller = SwitchController(store, LoopScheduler(loop), lambda: BleakTransport(watcher, remember))
    triggers = Triggers(store, controller)
    watcher.on_strap_event = lambda e: triggers.strap_event(e, watcher.present_ids())
    watcher.on_fan_on = lambda: triggers.fan_turned_on(watcher.present_ids())
    controller.on_session_finished = lambda r: r.fan_name and watcher.fan_connected()

    profiles = ", ".join(f"{p.name}={p.ant_id} {p.power_min}-{p.power_max}W {p.hr_min}-{p.hr_max}bpm"
                         for p in store.profiles)
    log.info("CF1 Profiles service; autoSwitch=%s; profiles: %s", store.auto_switch, profiles or "none")

    await watcher.start()
    runner = web.AppRunner(make_app(store, controller, watcher))
    await runner.setup()
    port = int(os.environ.get("CF1_PORT", "8080"))
    await web.TCPSite(runner, None, port).start()     # all addresses, IPv4 and IPv6
    log.info("Web UI on port %d", port)

    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    loop.add_signal_handler(signal.SIGUSR1, lambda: controller.run_auto("SIGUSR1"))
    await stop.wait()
    controller.stop()
    await watcher.stop()
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
