"""The add-on's own page and API (127.0.0.1:8140): status, params, camera fixes."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from . import params as params_mod
from .hub import Hub
from .link import Connector

LOOPBACK = {"127.0.0.1", "localhost", "[::1]", "::1"}


@web.middleware
async def guard(request: web.Request, handler: Any) -> web.StreamResponse:
    """DNS rebinding (Host) and cross-site requests (Origin): the page drives nothing else."""
    if request.url.host not in LOOPBACK:
        raise web.HTTPForbidden(text="host")
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc != request.host:
        raise web.HTTPForbidden(text="origin")
    return await handler(request)


def make_app(hub: Hub, connector: Connector | None = None, source: Any = None, save: bool = True) -> web.Application:
    app = web.Application(middlewares=[guard])

    async def page(_: web.Request) -> web.Response:
        return web.Response(text=(Path(__file__).parent / "page.html").read_text(), content_type="text/html")

    async def status(_: web.Request) -> web.Response:
        d = hub.status(time.monotonic())
        d["racelab"] = {"state": connector.state, "error": connector.error} if connector else None
        d["source"] = type(source).__name__ if source else None
        if source is not None:
            d["receiver"] = getattr(source, "health", {})
        return web.json_response(d)

    async def get_params(_: web.Request) -> web.Response:
        from dataclasses import asdict
        return web.json_response(asdict(hub.p))

    async def post_params(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("an object is expected")
            hub.p.update(body)
        except (ValueError, TypeError, AttributeError) as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        if save:
            params_mod.save(hub.p)
        return await get_params(request)

    async def camera(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            cars = body["cars"]
            age = float(body.get("age_ms", 0)) / 1000.0
            if not 0 <= age < 60:
                raise ValueError
            for c in cars:
                int(c["slot"]), float(c["s"])
        except (ValueError, TypeError, KeyError):
            return web.json_response({"ok": False, "error": "body: {cars: [{slot, s, lane?, v?, off?}], age_ms?}"}, status=400)
        hub.camera(cars, time.monotonic(), age)
        return web.json_response({"ok": True})

    app.add_routes([web.get("/", page), web.get("/api/status", status), web.get("/api/params", get_params),
                    web.post("/api/params", post_params), web.post("/camera", camera)])
    return app
