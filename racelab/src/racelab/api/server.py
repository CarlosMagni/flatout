"""HTTP/WebSocket server: web UI + API (same protocol for the UI and agents).

- `GET  /`                 the UI
- `GET  /ws`               WebSocket (see docs/api.md) — `?agent=<name>&state_hz=<n>&token=<t>`
- `GET  /api/state|meta|laps|sessions|sessions/<id>|log`
- `POST /api/<op>`         JSON body = arguments (e.g. `POST /api/bot.throttle {"slot":0,"value":6}`)
- `POST /api/firmware/upload`, `POST /api/radio/upload`   a CU image (.HMF), a radio node image (.bin)
- `GET  /plugins/<id>/<path>`  a plugin's web files (only under its `web` module's folder)
"""

from __future__ import annotations

import asyncio
import ipaddress
import itertools
import json
import logging
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from ..app import RaceLabApp
from ..errors import OpError

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_STATE_HZ = 20.0
MAX_UPLOAD = 512 * 1024
MAX_NODE_UPLOAD = 2 * 1024 * 1024  # an ESP32 node image (radio/images.py checks it further)
_ids = itertools.count(1)
_LAUNCH = secrets.token_hex(3)  # a page may outlive this process: another must never get the name it had, and its cars with it


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda d: json.dumps(d, ensure_ascii=False))


def _refusal(e: OpError) -> dict[str, Any]:
    """The error reply of a refused command: its English text, and its reason code when it has one."""
    return {"error": str(e), "code": e.code, "params": e.params} if e.code else {"error": str(e)}


def _split_host(value: str) -> tuple[str, int | None] | None:
    """`host[:port]` (also `[v6]:port`) -> (lowercase host, port), None if malformed."""
    try:
        parts = urlsplit("//" + value)
        host = parts.hostname
        return (host, parts.port) if host and not parts.path else None
    except ValueError:
        return None


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _origin_ok(origin: str, host_header: str, scheme: str, allowed: set[str]) -> bool:
    """Same-origin check: the Origin's scheme, host and port are the request's own."""
    if origin.rstrip("/").lower() in allowed:
        return True
    try:
        parts = urlsplit(origin)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != scheme or not parts.hostname or parts.path not in ("", "/"):
        return False  # includes the opaque origin "null"
    want = _split_host(host_header)
    if want is None:
        return False
    default = 443 if scheme == "https" else 80
    return (parts.hostname, port or default) == (want[0], want[1] or default)


def check_request(request: web.Request, cfg_api, bind_host: str = "") -> str | None:
    """Reject DNS rebinding (bad Host) and cross-site requests (foreign Origin).

    Returns an error message, or None if the request may go on. A request
    without Origin is not from a browser page (client, curl): it stays allowed.
    """
    host = _split_host(request.headers.get("Host", ""))
    allowed_hosts = {h.lower() for h in cfg_api.allowed_hosts}
    if bind_host:
        allowed_hosts.add(bind_host.lower())
    if host is None or not (host[0] == "localhost" or _is_ip(host[0]) or host[0] in allowed_hosts):
        return "host not allowed (see [api] allowed_hosts)"
    origin = request.headers.get("Origin")
    if origin is not None and (request.path.startswith("/api") or request.path == "/ws"):
        allowed = {o.rstrip("/").lower() for o in cfg_api.allowed_origins}
        if not _origin_ok(origin, request.headers["Host"], request.scheme, allowed):
            return "cross-origin request refused (see [api] allowed_origins)"
    return None


class WSClient:
    def __init__(self, ws: web.WebSocketResponse, name: str, state_hz: float):
        self.ws = ws
        self.name = name
        self.state_every = 1.0 / max(0.5, min(MAX_STATE_HZ, state_hz))
        self.last_state = 0.0
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=512)
        self.dropped = 0

    def push(self, msg: dict[str, Any]) -> None:
        if msg["type"] == "state":
            now = time.monotonic()
            if now - self.last_state < self.state_every * 0.95:
                return
            self.last_state = now
        try:
            self.queue.put_nowait(json.dumps(msg, ensure_ascii=False))
        except asyncio.QueueFull:
            self.dropped += 1  # client too slow: never block the loop

    async def pump(self) -> None:
        while True:
            text = await self.queue.get()
            await self.ws.send_str(text)


def create_web_app(app: RaceLabApp) -> web.Application:
    token = app.cfg.api.token
    names = app.clients

    @web.middleware
    async def origin_guard(request: web.Request, handler):
        error = check_request(request, app.cfg.api, app.cfg.app.host)
        if error:
            logger.warning("%s %s refused: %s (Host=%r Origin=%r)", request.method, request.path,
                           error, request.headers.get("Host"), request.headers.get("Origin"))
            return _json({"ok": False, "error": error}, 403)
        return await handler(request)

    @web.middleware
    async def auth(request: web.Request, handler):
        if token and (request.path.startswith("/api") or request.path == "/ws"):
            given = request.query.get("token") or request.headers.get("Authorization", "").removeprefix("Bearer ")
            if given != token:
                return _json({"ok": False, "error": "invalid API token"}, 401)
        return await handler(request)

    @web.middleware
    async def revalidate(request: web.Request, handler):
        # the UI changes with every app update: never serve a stale version
        response = await handler(request)
        if request.path.startswith(("/ui/", "/plugins/")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    async def index(request: web.Request) -> web.StreamResponse:
        return web.FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    async def plugin_file(request: web.Request) -> web.StreamResponse:
        m = app.plugins.manifests.get(request.match_info["pid"])
        path = m.web_file(request.match_info["path"]) if m else None
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def get_state(request):
        return _json(app.snapshot())

    async def get_meta(request):
        return _json(app.meta())

    async def get_laps(request):
        slot = request.query.get("slot")
        return _json(app.engine.laps(None if slot is None else int(slot)))

    async def get_sessions(request):
        return _json(app.recorder.list())

    async def get_session(request):
        try:
            return _json(app.recorder.load(request.match_info["sid"]))
        except (FileNotFoundError, KeyError, ValueError):
            return _json({"ok": False, "error": "session not found"}, 404)

    async def get_log(request):
        return _json(list(app.log))

    async def read_body(request: web.Request, limit: int) -> bytes | None:
        # read() returns whatever has arrived so far: loop until the end of the body
        data = bytearray()
        while chunk := await request.content.read(64 * 1024):
            data += chunk
            if len(data) > limit:
                return None
        return bytes(data)

    async def post_firmware(request: web.Request):
        data = await read_body(request, MAX_UPLOAD)
        if data is None:
            return _json({"ok": False, "error": "file too large for a CU image"}, 413)
        try:
            info = app.add_firmware(data, request.query.get("name", "image.HMF"))
        except OpError as e:
            return _json({"ok": False, "error": str(e)}, 400)
        return _json({"ok": True, "result": info})

    async def post_radio_image(request: web.Request):
        data = await read_body(request, MAX_NODE_UPLOAD)
        if data is None:
            return _json({"ok": False, "error": "file too large for a node image"}, 413)
        try:
            info = app.add_radio_image(data, request.query.get("name", "firmware.bin"))
        except OpError as e:
            return _json({"ok": False, "error": str(e)}, 400)
        return _json({"ok": True, "result": info})

    async def post_op(request: web.Request):
        op = request.match_info["op"]
        try:
            args = await request.json() if request.can_read_body else {}
        except json.JSONDecodeError:
            return _json({"ok": False, "error": "invalid JSON body"}, 400)
        if not isinstance(args, dict):
            return _json({"ok": False, "error": "the body must be a JSON object"}, 400)
        client = request.headers.get("X-Agent", "rest")
        if op.startswith("connector."):  # a card is removed when its connection closes: REST has none
            return _json({"ok": False, "error": "connector cards need a WebSocket connection (/ws)"}, 400)
        try:
            result = await app.handle(op, args, client)
        except OpError as e:
            return _json({"ok": False, **_refusal(e)}, 400)
        return _json({"ok": True, "result": result})

    async def websocket(request: web.Request):
        ws = web.WebSocketResponse(heartbeat=10.0, max_msg_size=1 << 20)
        await ws.prepare(request)
        base = request.query.get("agent") or f"ui-{_LAUNCH}-{next(_ids)}"
        name = base
        n = 2
        while name in names:
            name, n = f"{base}#{n}", n + 1
        names.add(name)
        try:
            hz = float(request.query.get("state_hz", app.cfg.api.state_hz))
        except ValueError:
            hz = app.cfg.api.state_hz
        client = WSClient(ws, name, hz)
        app.page_seen = app.page_seen or "agent" not in request.query  # an agent says its name, a page does not
        unsubscribe = {"state": app.subscribe(client.push)}  # + "raw", "radio" on request
        pump = asyncio.create_task(client.pump())
        await ws.send_json({"type": "hello", "client": name, "meta": app.meta(),
                            "state": app.snapshot(), "log": list(app.log)})
        background: set[asyncio.Task] = set()

        async def answer(rid, op: str, req: dict) -> None:
            try:
                result = await app.handle(op, req, name)
                reply = {"type": "reply", "id": rid, "ok": True, "result": result}
            except OpError as e:
                reply = {"type": "reply", "id": rid, "ok": False, **_refusal(e)}
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("op %s", op)
                reply = {"type": "reply", "id": rid, "ok": False, "error": "internal error"}
            client.push(reply)

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type == WSMsgType.ERROR:
                        logger.debug("ws %s : %s", name, ws.exception())
                    continue
                try:
                    req = json.loads(msg.data)
                    if not isinstance(req, dict):
                        raise ValueError
                except ValueError:
                    client.push({"type": "reply", "id": None, "ok": False, "error": "invalid JSON"})
                    continue
                rid = req.pop("id", None)
                op = req.pop("op", None)
                if op == "subscribe":
                    if "state_hz" in req:
                        client.state_every = 1.0 / max(0.5, min(MAX_STATE_HZ, float(req["state_hz"])))
                    if req.get("raw") and "raw" not in unsubscribe:
                        # polls only when the console asked for them (the debug log may trace them anyway)
                        unsubscribe["raw"] = app.subscribe(
                            lambda m: None if m.get("poll") and not app.console_polls else client.push(m), raw=True)
                    elif req.get("raw") is False and "raw" in unsubscribe:
                        unsubscribe.pop("raw")()
                    if req.get("radio") and "radio" not in unsubscribe:  # the hub's IMU lines (the imu add-on)
                        unsubscribe["radio"] = app.subscribe_radio(client.push)
                    elif req.get("radio") is False and "radio" in unsubscribe:
                        unsubscribe.pop("radio")()
                    client.push({"type": "reply", "id": rid, "ok": True, "result": None})
                    continue
                if str(op) in app.long_ops:  # answered in the background: STOP must not wait behind it
                    task = asyncio.create_task(answer(rid, str(op), req))
                    background.add(task)
                    task.add_done_callback(background.discard)
                else:
                    await answer(rid, str(op), req)
        finally:
            # a client that goes away mid-test: the test's own `finally` zeroes and releases the slot
            for task in list(background):
                task.cancel()
            if background:
                await asyncio.gather(*background, return_exceptions=True)
            for unsub in unsubscribe.values():
                unsub()
            pump.cancel()
            names.discard(name)
            app.client_gone(name)
        return ws

    web_app = web.Application(middlewares=[origin_guard, auth, revalidate])
    web_app.add_routes([
        web.get("/", index),
        web.get("/ws", websocket),
        web.get("/api/state", get_state),
        web.get("/api/meta", get_meta),
        web.get("/api/laps", get_laps),
        web.get("/api/sessions", get_sessions),
        web.get("/api/sessions/{sid}", get_session),
        web.get("/api/log", get_log),
        web.post("/api/firmware/upload", post_firmware),
        web.post("/api/radio/upload", post_radio_image),
        web.post("/api/{op}", post_op),
        web.static("/ui", WEB_DIR, append_version=False),
        web.get("/plugins/{pid}/{path:.+}", plugin_file),
    ])
    return web_app
