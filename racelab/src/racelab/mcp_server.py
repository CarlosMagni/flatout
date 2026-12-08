"""RaceLab as an MCP server: an AI assistant reads everything and drives RaceLab through its own API.

    python -m racelab.mcp_server            (stdio; RaceLab must be running)
    claude mcp add racelab -- <venv>/bin/python -m racelab.mcp_server

It is a thin layer over the API (docs/api.md): every command (`racelab_op`, listed by
`racelab_ops`), the state, the sessions and their laps, the log, and a live watch of the events
(laps, bot intents, log lines…). Nothing is decided here: the server's own rules apply (session
locks, E-STOP, bot watchdog, firmware confirmation). Bots drive real cars: `estop` stops them all.

Environment: RACELAB_URL (default http://127.0.0.1:8130), RACELAB_TOKEN (if the API has one).
Needs the `mcp` package (pip install "racelab[mcp]").
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:  # mcp 2.x renamed FastMCP to MCPServer (same decorators)
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

URL = os.environ.get("RACELAB_URL", "http://127.0.0.1:8130").rstrip("/")
TOKEN = os.environ.get("RACELAB_TOKEN", "")
AGENT = "mcp"  # how RaceLab names this client (bots it takes, connector cards, log)
DOCS = Path(__file__).resolve().parents[3] / "docs" / "api.md"  # repo checkout: flatout/docs
WATCH_MAX_S, WATCH_MAX_EVENTS = 120, 400

server = FastMCP("racelab", instructions=(
    "RaceLab runs a Carrera Digital slot-car race (CU, drivers, bots, race brain, track map). "
    "Start with racelab_state and racelab_ops; racelab_docs has the API reference. Commands that "
    "move cars (bot.*, cu.press) act on a real track: check the state first, and use the op "
    "'estop' at once if anything looks wrong."))


def _http(method: str, path: str, body: Any = None) -> Any:
    headers = {"X-Agent": AGENT}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except ValueError:
            return {"ok": False, "error": f"HTTP {e.code}"}
    except (urllib.error.URLError, TimeoutError) as e:
        return {"ok": False, "error": f"RaceLab unreachable at {URL} ({e}): is it running?"}


@server.tool()
def racelab_ops() -> Any:
    """Every command RaceLab takes, with what it does. Call one with racelab_op."""
    return _http("POST", "/api/ops.list", {})


@server.tool()
def racelab_op(op: str, args: dict[str, Any] | None = None) -> Any:
    """Run one RaceLab command (see racelab_ops), e.g. op="race.setup", args={"settings": {...}};
    op="bot.profile" to change a bot's driving; op="estop" stops every bot at once.
    Returns {"ok": true, "result": …} or {"ok": false, "error": …, "code": …}."""
    return _http("POST", f"/api/{op}", args or {})


@server.tool()
def racelab_state() -> Any:
    """The live state: link to the CU, session and standings, cars (laps, best, fuel, pit),
    bots and the race brain's intents, track positions, E-STOP."""
    return _http("GET", "/api/state")


@server.tool()
def racelab_meta() -> Any:
    """The setup: drivers, saved drivers, layout in use and its track map, session types, bot
    profiles and their defaults, safety limits, data folder."""
    return _http("GET", "/api/meta")


@server.tool()
def racelab_sessions(limit: int = 20) -> Any:
    """Recorded sessions, most recent first (id, type, date, winner, laps)."""
    out = _http("GET", "/api/sessions")
    return out[:limit] if isinstance(out, list) else out


@server.tool()
def racelab_session(session_id: str) -> Any:
    """One recorded session: its settings, drivers, every lap and every event."""
    return _http("GET", f"/api/sessions/{urllib.request.quote(session_id)}")


@server.tool()
def racelab_log(lines: int = 100) -> Any:
    """The latest log lines (connections, refusals, warnings, bots)."""
    out = _http("GET", "/api/log")
    return out[-lines:] if isinstance(out, list) else out


@server.tool()
def racelab_docs() -> str:
    """The API reference (docs/api.md): commands, state fields, events, the race brain's profile."""
    return DOCS.read_text(encoding="utf-8") if DOCS.is_file() else "docs/api.md not found"


@server.tool()
def racelab_connector(agent: str, path: str = "/api/status", method: str = "GET",
                      body: dict[str, Any] | None = None) -> Any:
    """Talk to an add-on plugged into RaceLab as a connector (IMU fusion, trackloc…): it is reached
    at the address on its connector card (state.connectors[].ui_url), on this machine only.
    E.g. agent="IMU", path="/api/params" (GET to read, POST with body to change its settings)."""
    state = _http("GET", "/api/state")
    cards = state.get("connectors") or [] if isinstance(state, dict) else []
    card = next((c for c in cards if agent in (c.get("agent"), c.get("name"))), None)
    if card is None or not card.get("ui_url"):
        return {"ok": False, "error": f"no connector {agent!r} with a page: {[c.get('name') for c in cards]}"}
    base = urllib.parse.urlsplit(card["ui_url"])
    if base.hostname not in ("127.0.0.1", "localhost", "::1"):
        return {"ok": False, "error": "only add-ons on this machine are reached"}
    url = f"{base.scheme}://{base.netloc}{path if path.startswith('/') else '/' + path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method.upper(),
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
    except (urllib.error.URLError, TimeoutError) as e:
        return {"ok": False, "error": f"{url}: {e}"}
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")[:20000]


@server.tool()
async def racelab_watch(seconds: float = 10.0, events: list[str] | None = None) -> Any:
    """Listen to RaceLab for a few seconds (max 120): the events it pushes (lap, sector, crossing,
    log, bot, phase, too_fast…), filtered by name if `events` is given, then the last state."""
    import aiohttp

    seconds = max(0.5, min(WATCH_MAX_S, float(seconds)))
    wanted = set(events or [])
    got: list[dict[str, Any]] = []
    state = None
    ws_url = URL.replace("http", "ws", 1) + "/ws?state_hz=2" + (f"&token={TOKEN}" if TOKEN else "")
    try:
        async with aiohttp.ClientSession(headers={"X-Agent": AGENT}) as http, http.ws_connect(ws_url) as ws:
            end = time.monotonic() + seconds
            while (left := end - time.monotonic()) > 0 and len(got) < WATCH_MAX_EVENTS:
                try:
                    msg = await ws.receive(timeout=left)
                except asyncio.TimeoutError:
                    break
                if msg.type != aiohttp.WSMsgType.TEXT:
                    break
                data = json.loads(msg.data)
                if data.get("type") == "state":
                    state = data.get("data")
                elif data.get("type") == "event" and (not wanted or data.get("name") in wanted):
                    got.append({"name": data.get("name"), "data": data.get("data")})
    except (aiohttp.ClientError, OSError) as e:
        return {"ok": False, "error": f"RaceLab unreachable at {URL} ({e}): is it running?"}
    return {"seconds": seconds, "events": got, "truncated": len(got) >= WATCH_MAX_EVENTS, "state": state}


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
