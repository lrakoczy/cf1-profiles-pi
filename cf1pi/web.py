"""Web UI and JSON API (aiohttp). Meant for the home network only: there is no login.

GET  /api/state             fan, last check, straps heard, profiles, settings
POST /api/detect            automatic switch now ("Detect Rider Now")
POST /api/switch/{id}       Switch To this rider (needs the rider's strap worn)
POST /api/scan              list the straps the fan hears (drops the connected strap for ~15 s)
PUT  /api/profiles          replace the profile list (JSON list, Mac app keys)
PUT  /api/settings          {"autoSwitch": bool}
"""
from __future__ import annotations

import asyncio
import os
from typing import Optional

from aiohttp import web

from . import session as S
from .controller import SwitchController
from .profiles import Profile, Store, validate

STATIC = os.path.join(os.path.dirname(__file__), "static")


def outcome_is_problem(r: S.SessionResult, fan_on: bool) -> bool:
    k = r.outcome.kind
    return k in ("failed", "pairFailed") or (k == "fanNotFound" and fan_on)


def build_state(store: Store, controller: SwitchController, watcher) -> dict:
    fan_on = bool(watcher and watcher.fan_is_on) or controller.is_busy
    r = controller.last_result
    last = None
    if r is not None:
        rider = store.profile(r.paired_ant_id) if r.paired_ant_id is not None else None
        last = {
            "outcome": r.outcome.kind, "outcomeAntID": r.outcome.ant_id, "message": r.outcome.message,
            "pairedAntID": r.paired_ant_id, "pairedConnected": r.paired_connected,
            "rider": rider.to_json() if rider else None,
            "profile": r.profile.to_json() if r.profile else None,
            "power": r.power, "hr": r.hr,
            "time": controller.last_result_date.isoformat() if controller.last_result_date else None,
            "problem": outcome_is_problem(r, bool(watcher and watcher.fan_is_on)),
        }
    straps = []
    if watcher:
        for s in sorted(watcher.presence.straps.values(), key=lambda s: -s.rssi):
            p = store.profile(s.ant_id)
            straps.append({"antID": s.ant_id, "rssi": s.rssi, "name": p.name if p else None})
    st = controller.state
    return {
        "fan": {"on": fan_on},
        "controller": {"state": st.kind, "phase": st.phase, "attempt": st.attempt, "of": st.of},
        "last": last,
        "straps": straps,
        "profiles": [p.to_json() for p in store.profiles],
        "settings": {"autoSwitch": store.auto_switch},
    }


def make_app(store: Store, controller: SwitchController, watcher=None) -> web.Application:
    routes = web.RouteTableDef()

    @routes.get("/")
    async def index(_):
        return web.FileResponse(os.path.join(STATIC, "index.html"))

    @routes.get("/api/state")
    async def state(_):
        return web.json_response(build_state(store, controller, watcher))

    @routes.post("/api/detect")
    async def detect(_):
        if controller.is_busy:
            return web.json_response({"error": "busy"}, status=409)
        controller.run_auto("web")
        return web.json_response({"ok": True})

    @routes.post("/api/switch/{id}")
    async def switch(req):
        p = store.profile_by_id(req.match_info["id"].upper())
        if p is None:
            return web.json_response({"error": "unknownProfile"}, status=404)
        if controller.is_busy:
            return web.json_response({"error": "busy"}, status=409)
        controller.force(p)
        return web.json_response({"ok": True})

    @routes.post("/api/scan")
    async def scan(_):
        fut: "asyncio.Future[S.SessionResult]" = asyncio.get_running_loop().create_future()
        if not controller.scan(lambda r: fut.done() or fut.set_result(r)):
            return web.json_response({"error": "busy"}, status=409)
        r = await asyncio.wait_for(fut, 90)
        found = [{"antID": i, "rssi": rssi, "name": (store.profile(i).name if store.profile(i) else None)}
                 for i, rssi in sorted(r.found.items(), key=lambda kv: -kv[1])]
        return web.json_response({"outcome": r.outcome.kind, "message": r.outcome.message, "found": found})

    @routes.put("/api/profiles")
    async def put_profiles(req):
        try:
            profiles = [Profile.from_json(d) for d in await req.json()]
            for p in profiles:
                p.name = p.name.strip()
        except (ValueError, KeyError, TypeError) as e:
            return web.json_response({"errors": [f"invalid: {e}"]}, status=400)
        errors = validate(profiles)
        if errors:
            return web.json_response({"errors": errors}, status=400)
        store.set_profiles(profiles)
        return web.json_response({"ok": True})

    @routes.put("/api/settings")
    async def put_settings(req):
        d = await req.json()
        if "autoSwitch" in d:
            store.auto_switch = bool(d["autoSwitch"])
            store.save()
        return web.json_response({"ok": True})

    app = web.Application()
    app.add_routes(routes)
    return app
