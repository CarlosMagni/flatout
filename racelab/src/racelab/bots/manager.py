"""Software driver manager: 6 slots, each human or bot, and car 7 on a CU that drives it (LinkState.bot_slots).

A bot slot has a driver:
- `manual`  : a person: the UI slider, a console controller or a keyboard (like a controller);
- `profile` : a local autopilot (bots/profiles.py; the race brain: the bots extension, addons/bots);
- `api`     : an external (RL) agent via the API, with a dead-man switch.

The requested throttle goes through the safety gates before reaching the link
(`gate`); the link then applies its own locks (E-STOP, reconnection).
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..config import SafetyConfig
from ..events import BOT_SLOTS, C_SLOTS, LinkState
from .cardata import CarWatch, merge_held
from .learned import LearnedStore
from .profiles import (OTHER_CONF, POS_MAX_AGE_MS, STOP_V, Context, Profile, _conf, _in_zones, _unit_length, default_profile,
                       profile_from_dict)

logger = logging.getLogger(__name__)

DRIVERS = ("manual", "profile", "api")
RUNNING_STATES = ("running", "finishing")
LIGHT_PHASES = (1, 2, 3, 4, 5, 6, 8, 9)  # lights on / false start: throttle 0
SHORT_PHASES = (10, 11)  # the CU's short-circuit protection (track power cut a few seconds): throttle 0
PIT_GONE_S, PIT_MARGIN_M = 1.5, 0.5  # a car seen this far out of the pit zone for this long has left the pits
# A car that crashed has no power, so it is not heard until a hand puts it back: 6 s in the median, over 9 s for 1 in 3, over 25 s for 1 in 11
# (428 wrecks, 2026-12-21 to 26). Told driving on for HEARD_S, it is then told off, over 0.5 m from where it lies 51 times in 100, and less and
# less surely: after 9 s no bot saw it any more. So it is believed where it was told when last heard (HEARD_S ago, or `heard`, where its place
# comes with it), for `wreck_s` ([safety])
HEARD_S, WRECK_CONF = 1.1, 0.3
# ... and for BACK_S after it is heard again, unless it is told surely or drives off at BACK_V. It is put back 0.05 m from there (median), leaves
# 0.6 s later, and is told metres away meanwhile: a bot that waited for it drove into it, and into the hand, 6 times in 60, never with this (47 put
# back on 2026-12-26, simulated). A cut of the rails is no crash: every car goes silent at once, and the link is told lost 3 s later (CUT_S)
BACK_S, BACK_V, CUT_S = 1.5, 0.8, 3.5
# a car told standing that nobody is sure of any more, though it was believed not so long ago, or remembered from a place that was itself told under SURE_CONF:
# it stands somewhere near 91 times in 100, but within 1 m of there 47 times (2026-12-26). The bots pass there at walking pace: they neither stop nor race
DOUBT_S, DOUBT_V, SURE_CONF = 15.0, 0.3, 0.5
MANUAL_DEADMAN_S = 1.5  # the UI slider re-sends every 400 ms (pads, keys every 500 ms): silent longer -> let go


class BotLink(Protocol):
    def set_bot(self, slot: int, value: int | None) -> None: ...
    def lane(self, slot: int) -> None: ...
    def estop(self) -> None: ...
    def clear_estop(self) -> None: ...
    def resume_bots(self) -> None: ...


@dataclass
class BotSlot:
    slot: int
    driver: str | None = None  # None = human (physical controller)
    manual: int = 0
    manual_lane: bool = False  # the person driving holds the lane button down
    manual_t: float = 0.0  # when these two were last told (dead man)
    manual_by: str | None = None  # the client that told them: it leaving lets go of both
    last_by: str | None = None  # the same, kept when its page lets the car go: that page closed, the car is nobody's (app.py)
    manual_cut: bool = False  # let go for the player (dead man, STOP, link back): nothing counts until their 0
    profile: Profile = field(default_factory=default_profile)
    agent: str | None = None
    lent: str | None = None  # an agent claimed the car: who drove it before, and does again afterwards
    api_value: int = 0
    api_last: float = 0.0
    api_free: bool = False  # agent allowed outside a session (RL test bench)
    requested: int = 0
    output: int | None = None  # last value pushed to the link
    gate: str | None = None
    lane_pending_until: float = 0.0

    def let_go(self, cut: bool = False) -> None:
        """Nobody holds the trigger nor the lane button any more. `cut`: a hand may still, on a page that does not know."""
        self.manual_cut = cut and bool(self.manual_cut or self.manual or self.manual_lane)
        self.manual, self.manual_lane = 0, False


class BotManager:
    def __init__(self, link: BotLink, safety: SafetyConfig, *,
                 on_event: Callable[[str, dict], None] = lambda n, d: None,
                 clock: Callable[[], float] = time.monotonic):
        self._link = link
        self._safety = safety
        self._on_event = on_event
        self._clock = clock
        self.slots = [BotSlot(i) for i in C_SLOTS]
        self.bot_slots = len(BOT_SLOTS)  # how many of them the CU in use drives
        self._kept: dict[str, Any] = {}  # saved profiles no installed kind reads (an extension missing): kept as is
        self.enabled = True  # False in classic mode: no B is emitted
        self.estopped = False
        self.link_state = "connecting"
        self.bots_supported: bool | None = None
        self._reconnected = False
        self._session_state = "idle"
        self._phase = 0
        self._fuel_mode = False
        self._session: dict[str, Any] = {}
        self._cu: dict[str, Any] = {}
        self._cars: dict[int, dict[str, Any]] = {}
        self._positions: dict[str, Any] | None = None  # state["positions"], as last given to tick()
        self._geometry: dict[str, Any] | None = None
        self._positions_at = 0.0
        self.references: Callable[[str], dict[str, Any] | None] | None = None  # the "copy" pilot's laps
        self._out_since: dict[int, float] = {}  # slot -> seen out of the pits since, its pit flag still up (-inf: it is out)
        self._past: dict[int, deque] = {}  # slot -> (time, position) while it was told on the track, the last seconds
        self._sure: dict[int, float] = {}  # slot -> last believed
        # slot -> [told off since, as it was last heard (None: not known), heard again since (None: silent)]
        self._wrecks: dict[int, list[Any]] = {}
        self._watch = CarWatch()  # what the human drivers show of their cars (bots/cardata.py)
        # what bots learn per (layout, car), kept between sessions; all three set = persistence on
        self.store: LearnedStore | None = None
        self.layout: Callable[[], str] | None = None  # the layout in use
        self.car_of: Callable[[int], str] | None = None  # the car model of a slot
        # the sections add-ons contributed to a garage car (its measured physics...): handed as is to the pilot,
        # which reads what it knows (`car_sections`); the manager knows nothing of them
        self.car_sections: Callable[[str], dict[str, Any] | None] | None = None

    # ------------------------------------------------------------ commands

    def take(self, slot: int, driver: str = "manual") -> None:
        """The slot becomes a bot (the CU ignores the physical controller)."""
        self._check_usable()
        if driver not in DRIVERS:
            raise ValueError(f"unknown driver: {driver}")
        s = self._slot(slot)
        if driver != "api" or s.driver != "api":
            s.agent, s.api_value = None, 0
        s.driver = driver
        s.let_go()
        s.manual_by = s.last_by = s.lent = None
        s.manual_t = self._clock()
        self._reset(s)
        self._push(s, force=True)
        self._on_event("bot", {"slot": slot, "driver": driver})

    def release(self, slot: int) -> None:
        """Hand the slot back to the physical controller (B<addr>A command)."""
        s = self._slot(slot)
        s.driver = s.agent = s.output = s.manual_by = None
        s.let_go()
        s.api_value = 0
        self._link.set_bot(slot, None)
        self._on_event("bot", {"slot": slot, "driver": None})

    def release_all(self) -> None:
        for s in self.slots:
            if s.driver is not None:
                self.release(s.slot)

    def set_manual(self, slot: int, value: int, client: str | None = None, lane: bool | None = None) -> None:
        """All the person driving holds: the throttle, and the lane button (`lane`) until told otherwise. A player says
        both, the slider and scripts no `lane`: after a cut, only a player's hand has to be seen empty first."""
        s = self._slot(slot)
        if s.driver != "manual":
            raise ValueError("the slot is not under manual control")
        if s.manual_by not in (None, client):
            raise ValueError("this car is driven from another screen")
        value = _clamp(value)
        if lane is not None:
            s.manual_cut = (s.manual_cut or self.estopped) and bool(value or lane)
        if self.estopped or (s.manual_cut and lane is not None):
            value, lane = 0, False  # a page that does not know yet: nothing of it is left for after the cut
        s.manual = value
        s.manual_t, s.manual_by, s.last_by = self._clock(), client, client
        pressed, s.manual_lane = bool(lane) and not s.manual_lane, bool(lane)
        self._push(s)
        if pressed and s.gate is None:
            self.lane(slot)  # a tap let go before the next frame still goes out
        self._hold_lane(s, s.manual_t)
        getattr(self._link, "hurry", lambda: None)()  # a real link: a hand feels the delay

    def set_profile(self, slot: int, data: dict[str, Any]) -> dict[str, Any]:
        s = self._slot(slot)
        new = profile_from_dict(data)
        self._save(s)  # a setting changed by hand must not cost the car what its bot learnt: it goes to the new one
        s.profile = new
        key = self._learn_key(slot)
        doc = self.store.load(*key) if key and s.driver == "profile" else None
        if doc and hasattr(new, "import_learned"):
            new.import_learned(doc["profile"], saved=doc.get("saved"))
        self._real_car(new, key)
        self._kept.pop(str(slot), None)
        return s.profile.to_dict()

    def lane(self, slot: int) -> None:
        s = self._slot(slot)
        if s.driver is None:
            raise ValueError("lane change: the slot is not a bot")
        if s.driver == "profile":
            getattr(s.profile, "arm_lane", lambda: None)()  # the pilot slows for the changer
        self._link.lane(slot)
        s.lane_pending_until = self._clock() + 0.3

    def brain_request(self, slot: int, what: str) -> None:
        """Race brain one-shot ("pit" or "lane"): timed by the brain, sent through the lane path above."""
        s = self._slot(slot)
        if s.driver != "profile" or s.profile.kind != "brain":
            raise ValueError("this car is not driven by the race brain (Auto with the Race brain profile)")
        s.profile.request(what)

    def set_params(self, slot: int, params: dict[str, Any]) -> dict[str, Any]:
        """Live profile parameters (`bot.params`): changed in place, everything learned is kept
        (`level`, the MPC pilot's `risk`). Only profiles that implement `set_params` — the race brain."""
        s = self._slot(slot)
        if s.driver != "profile" or not hasattr(s.profile, "set_params"):
            raise ValueError("this car has no profile taking live parameters (the Race brain does)")
        return s.profile.set_params(params)

    def estop(self) -> None:
        """Throttle 0 everywhere. API agents lose their claim: after the E-STOP is
        lifted, an agent must `bot.claim` again (nothing restarts by itself at its old throttle)."""
        self.estopped = True
        self._link.estop()
        for s in self.slots:
            s.let_go(cut=True)
            s.api_value = 0
            self._reset(s)
            if s.driver == "api" and s.agent is not None:
                self._on_event("agent_lost", {"slot": s.slot, "agent": s.agent, "reason": "estop"})
                s.agent = None
        self._on_event("estop", {"active": True})

    def clear_estop(self) -> None:
        self.estopped = False
        self._link.clear_estop()
        self._on_event("estop", {"active": False})

    # ------------------------------------------------------------ API agents

    def api_claim(self, slot: int, agent: str, *, free: bool = False) -> None:
        s = self._slot(slot)
        if s.driver == "api" and s.agent not in (None, agent):
            raise ValueError(f"slot {slot} already driven by agent {s.agent}")
        if s.driver != "api":
            before = s.driver
            self.take(slot, "api")
            s.lent = before
        s.agent, s.api_value, s.api_free = agent, 0, free
        s.api_last = self._clock()

    def api_action(self, slot: int, agent: str, throttle: int | None = None,
                   lane: bool = False) -> None:
        s = self._slot(slot)
        if s.driver != "api" or s.agent != agent:
            raise ValueError(f"slot {slot} not claimed by this agent (bot.claim first)")
        s.api_last = self._clock()
        if throttle is not None:
            s.api_value = _clamp(throttle)
        if lane:
            self.lane(slot)
        self._push(s)

    def api_release(self, slot: int, agent: str) -> None:
        """The agent is done with the car: the computer's again if it was before the claim, else it stands."""
        s = self._slot(slot)
        if s.driver == "api" and s.agent == agent:
            s.agent, s.api_value = None, 0
            self.take(slot, s.lent or "api")

    def agent_gone(self, agent: str) -> None:
        """Agent (or UI client) disconnected: its slots drop to 0 (the bot stays in charge of the slot)."""
        for s in self.slots:
            if s.driver == "manual" and s.last_by == agent:
                s.manual_t = self._clock()  # gone since now
                if s.manual_by == agent:
                    s.let_go()
                    s.manual_by = None
                    self._push(s)  # the lane button: at the next tick
            if s.driver == "api" and s.agent == agent:
                s.api_value = 0
                s.agent = None
                self._push(s)
                self._on_event("agent_lost", {"slot": s.slot, "agent": agent})

    # ------------------------------------------------------------ inputs

    def on_link(self, st: LinkState) -> None:
        if st.state == "connected" and self.link_state == "lost":
            self._reconnected = True
        self.link_state = st.state
        self.bots_supported = st.bots_supported
        self.bot_slots = st.bot_slots
        for s in self.slots[self.bot_slots:]:  # car 7, on a CU that does not drive it: nothing to hand back
            s.driver = s.agent = s.output = None

    def outage(self) -> None:
        """The way to the cars came back after an outage outside the CU link (a controller interface):
        same as a reconnection, every bot restarts from throttle 0."""
        self._reconnected = True

    def on_engine_event(self, name: str, data: dict[str, Any]) -> None:
        if name == "lap":
            s = self._slot_or_none(data["slot"])
            if s is not None and (s.driver == "manual" or s.driver is None and s.slot in BOT_SLOTS):  # nobody holds car 7: a ghost's laps
                self._keep_held(s.slot)  # a human's lap: what it showed of the car is kept for its bots
            if s is not None and s.driver == "profile":
                # empty tank: the car crawls, this lap teaches the profile nothing
                skip = data.get("neutralized", False) or self._fuel_empty(s.slot)
                s.profile.on_lap(data["lap"], data["ms"], skip)
                self._save(s)
        elif name == "session":
            if data.get("state") != "finishing":  # (the flag is out: what lies on the track still does)
                self._wrecks.clear()  # a pause: hands were at every car
                self._past.clear()
            if data.get("state") == "grid":
                for s in self.slots:
                    self._reset(s)

    def tick(self, engine_snapshot: dict[str, Any], positions: dict[str, Any] | None = None,
             geometry: dict[str, Any] | None = None) -> None:
        """20 Hz: compute each bot's throttle and push it to the link.

        `positions` (state["positions"]) and `geometry` (the track shape) come from the virtual
        CU or a track connector; they are optional, profiles must work without them."""
        now = self._clock()
        self._positions, self._geometry, self._positions_at = positions, geometry, now
        self._session = engine_snapshot["session"]
        self._session_state = self._session["state"]
        self._cu = engine_snapshot["cu"]
        self._phase = self._cu["phase"]
        self._fuel_mode = bool(self._cu.get("fuel_mode"))
        self._cars = {c["slot"]: c for c in engine_snapshot["cars"]}
        if self._reconnected:
            # docs/bot-protocol.md §1: after an outage, throttle 0 before resuming
            self._reconnected = False
            for s in self.slots:
                s.let_go(cut=True)
                s.api_value = 0
                self._reset(s)
            self._link.resume_bots()
            self._on_event("bots_reset", {"reason": "reconnection"})
        fresh = {c["slot"]: c for c in self._fresh_positions(now)} if positions and geometry else {}
        self._see_wrecks(fresh.values(), now)
        self._see_pits(fresh, now)
        for s in self.slots:
            if s.driver in (None, "manual") and (fresh or s.slot in self._watch._cur):
                self._watch.observe(s.slot, fresh.get(s.slot), geometry)  # a person drives, Carrera controller or game pad: its corner speeds
            if s.driver is None:
                continue
            self._push(s, now=now, force=True)  # every tick: the link's watchdog sees the manager alive
            # a bot that is free to drive (no gate), whatever its throttle right now: 0 is its brake, used in every
            # corner, and a request that waited for the next non-zero throttle missed its changer
            if s.driver == "profile" and s.output is not None and s.gate is None and s.profile.take_lane_request():
                self.lane(s.slot)
            self._hold_lane(s, now)

    def _hold_lane(self, s: BotSlot, now: float) -> None:
        """The lane button as the slot's driver holds it, a person or a profile until the changer is passed."""
        hold = getattr(self._link, "hold_lane", None)  # a real link
        if hold is None:
            return
        held = s.output is not None and s.gate is None and bool(
            s.manual_lane if s.driver == "manual"
            else s.driver == "profile" and getattr(s.profile, "lane_held", lambda: False)())
        hold(s.slot, held)
        if held:
            s.lane_pending_until = now + 0.3

    # ------------------------------------------------------------ what bots learned

    def _learn_key(self, slot: int) -> tuple[str, str] | None:
        """(layout, car) the learning of `slot` is kept under; None = no persistence or no layout name."""
        if self.store is None or self.layout is None:
            return None
        layout = (self.layout() or "").strip()
        car = (self.car_of(slot) if self.car_of else "") or ""
        return (layout, car.strip()) if layout else None

    def _save(self, s: BotSlot) -> None:
        key = self._learn_key(s.slot)
        data = getattr(s.profile, "export_learned", lambda: None)() if key and s.driver == "profile" else None
        if data:
            old = (self.store.load(*key) or {}).get("profile") or {}
            # what the humans hold is theirs to write (_keep_held): the bot's copy is from its session's start
            self.store.save(*key, {**data, "held_at": old.get("held_at") or data.get("held_at") or []})

    def _keep_held(self, slot: int) -> None:
        """The speeds the human on `slot` holds in the corners, into the car's file (the bots' priors)."""
        key, held = self._learn_key(slot), self._watch.held(slot)
        if not key or not key[1] or not held:
            return
        doc = self.store.load(*key) or {}
        old = doc.get("profile") or {}
        merged = merge_held(old.get("held_at"), held)
        if merged != old.get("held_at"):
            self.store.save(*key, {**old, "held_at": merged})

    def _reset(self, s: BotSlot) -> None:
        """New session for the profile: it forgets, then takes back what was saved for this layout and car."""
        self._save(s)
        s.profile.reset()
        key = self._learn_key(s.slot)
        doc = self.store.load(*key) if key and s.driver == "profile" else None
        if doc and hasattr(s.profile, "import_learned"):
            s.profile.import_learned(doc["profile"], saved=doc.get("saved"))
        self._real_car(s.profile, key)

    def _real_car(self, profile: Profile, key: tuple[str, str] | None) -> None:
        """Tell a pilot it drives a real car (a layout that is not the virtual CU's "sim:..."): its motor is not
        the simulator's first-order one, and what the garage holds of the car is its own ({} on the simulator)."""
        real = bool(key and not key[0].startswith("sim:"))
        if real:
            getattr(profile, "real_car", lambda on: None)(True)
        sections = self.car_sections(key[1]) if real and key[1] and self.car_sections else None
        getattr(profile, "car_sections", lambda s: None)(sections or {})

    def learned(self, slot: int) -> dict[str, Any]:
        """`bot.learned`: what is stored for the slot's layout and car, and what the profile holds now."""
        s = self._slot(slot)
        key = self._learn_key(slot)
        doc = self.store.load(*key) if key else None
        return {"layout": key[0] if key else None, "car": key[1] if key else None, "stored": doc,
                "live": getattr(s.profile, "export_learned", lambda: None)()}

    def forget(self, slot: int) -> dict[str, Any]:
        """`bot.forget`: wipe what is stored for the slot's layout and car, and what the profile learned."""
        s = self._slot(slot)
        key = self._learn_key(slot)
        removed = bool(key and self.store.forget(*key))
        s.profile.reset()
        return {"removed": removed}

    # ------------------------------------------------------------ computation

    def _requested(self, s: BotSlot, now: float) -> int:
        if s.driver == "manual":
            return s.manual
        if s.driver == "api":
            return s.api_value
        car = self._cars.get(s.slot, {})
        since = car.get("since_cross_ms")
        rival_ms = None
        if s.profile.kind == "rival":
            rival = self._cars.get(getattr(s.profile, "rival_slot", -1), {})
            best = sorted(ms for ms in rival.get("recent") or [] if ms)[:3]
            if best:
                rival_ms = sum(best) / len(best)
        fresh = self._fresh_positions(now)
        laps_target = self._session.get("laps")
        if laps_target is not None and self._session_state == "finishing":
            laps_target = car.get("laps", 0) + 1  # the leader is in: this lap is the car's last
        ctx = Context(now=now, since_cross_s=None if since is None else since / 1000,
                      laps=car.get("laps", 0), rival_lap_ms=rival_ms,
                      pos=next((c for c in fresh if c["slot"] == s.slot), None), geometry=self._geometry,
                      fuel=car.get("fuel"), in_pit=self._in_pit(s.slot),
                      fuel_mode=self._has_tank(s.slot), pit_lane=bool(self._cu.get("pit_lane")),
                      slot=s.slot, position=car.get("position"), settings=car.get("settings"),
                      session_laps=laps_target, remaining_s=self._session.get("remaining_s"),
                      # the pit lane is another road: a car refuelling there is nobody's obstacle on the track,
                      # and in the pit lane only the cars in it count (the CU's pit flag)
                      others=[self._as_seen(c, now) for c in fresh if c["slot"] != s.slot and (not self._cars or c["slot"] in self._cars)
                              and self._in_pit(c["slot"]) == self._in_pit(s.slot)],
                      refs=self.references, safety=self._safety)
        try:
            return s.profile.output(ctx)
        except Exception:
            # a profile bug must not leave the previous throttle applied: stop the car
            logger.exception("profile of slot %d failed: throttle 0", s.slot)
            return 0

    def _see_pits(self, seen: dict[int, dict[str, Any]], now: float) -> None:
        """The CU lowers its pit flag when the car drives out over the pit exit. Taken off in there and put back on the
        track, a car kept it for the rest of the session: its bot drove at the pit throttle (live 2026-12-22), and the cars
        on the track and it did not see each other. A car seen out of the pits for PIT_GONE_S is out, until the flag comes
        up again. Only where the map knows its pit lane."""
        geo = self._geometry or {}
        pit, fin, length = geo.get("pit"), geo.get("finish") or 0.0, _unit_length(geo)
        for slot, car in self._cars.items():
            if not car.get("pit"):
                self._out_since.pop(slot, None)
                continue
            p = seen.get(slot)
            if not (pit and length and p) or not isinstance(p.get("s"), (int, float)) or p["off"] or _conf(p.get("conf")) < 0.5 or self._in_pit(slot) is False:
                continue
            m = PIT_MARGIN_M / length
            if _in_zones([((pit[0] - fin - m) % 1.0, (pit[1] - fin + m) % 1.0)], p["s"]):
                self._out_since.pop(slot, None)
            elif now - self._out_since.setdefault(slot, now) >= PIT_GONE_S:
                self._out_since[slot] = -math.inf  # out for good

    def _see_wrecks(self, cars: Any, now: float) -> None:
        if self._phase in SHORT_PHASES or self.link_state != "connected":
            self._wrecks = {k: w for k, w in self._wrecks.items() if now - w[0] > CUT_S}
            self._past.clear()
            return
        for c in cars:
            k, v, sure = c["slot"], c.get("v"), _conf(c.get("conf")) >= OTHER_CONF
            v = v if isinstance(v, (int, float)) else math.inf
            past, w = self._past.setdefault(k, deque(maxlen=80)), self._wrecks.get(k)
            if sure:
                self._sure[k] = now
            if c["off"]:
                if w is None:
                    heard = now - c.get("heard", HEARD_S)
                    last = next((p for t, p in reversed(past) if heard - HEARD_S <= t <= heard), None)
                    self._wrecks[k] = [now, last if c.get("why") and last and _conf(last.get("conf")) >= OTHER_CONF else None, None]
                else:
                    w[2] = None  # silent again
                continue
            past.append((now, c))
            if w is not None:
                w[2] = w[2] if w[2] is not None else now
                since = self._cars.get(k, {}).get("since_cross_ms")
                if w[1] is None or sure or v >= BACK_V or now - w[2] >= BACK_S or since is not None and since < 1000 * HEARD_S:
                    del self._wrecks[k]

    def _as_seen(self, c: dict[str, Any], now: float) -> dict[str, Any]:
        """Another car as the bots are to see it. One that went off lies where it was last heard. One told off without a reason that moves is
        not off: its sensor is silent and the CU saw it cross the line since (told over 1 m from where it is 2 times in 3, the bots stopped for it 15
        times in the race of 2026-12-26, evening; a car driven by hand ran into the back of one). `doubt`: it stands there or near, or it is gone."""
        keep, v = self._safety.wreck_s, c.get("v")
        if not keep or "blocks" in c:
            return c
        v = v if isinstance(v, (int, float)) else math.inf
        since, last, back = self._wrecks.get(c["slot"], (now, None, None))
        if last is not None and (c["off"] or back is not None):
            if now - since >= keep + DOUBT_S:
                return c  # taken away for good
            sure = _conf(last.get("conf")) >= SURE_CONF and now - since < keep  # (else both bots stood 10 s for a place nobody was sure of, simulated)
            return {**c, "off": True, "s": last["s"], "lane": last["lane"], "lane_known": last.get("lane_known"),
                    "conf": max(_conf(c.get("conf")), WRECK_CONF) if sure else 0.0, "doubt": not sure}
        if _conf(c.get("conf")) < OTHER_CONF and v < DOUBT_V and now - self._sure.get(c["slot"], -math.inf) < DOUBT_S:
            return {**c, "doubt": True}
        return {**c, "off": False} if c["off"] and not c.get("why") and STOP_V <= v < math.inf else c

    def _in_pit(self, slot: int) -> bool:
        return bool(self._cars.get(slot, {}).get("pit")) and self._out_since.get(slot) != -math.inf

    def _fresh_positions(self, now: float) -> list[dict[str, Any]]:
        """The published positions, [] when missing or stale (profiles then fall back)."""
        feed = self._positions
        if not feed or feed.get("stale"):
            return []
        age = feed.get("age_ms", 0) + (now - self._positions_at) * 1000
        if age > POS_MAX_AGE_MS:
            return []
        # every field the source gives (conf, blocks, hit...) goes through: the profiles use them
        return [{**c, "lane": c.get("lane", 0), "off": bool(c.get("off")), "age_ms": age} for c in feed.get("cars") or []]

    def _gate(self, s: BotSlot, now: float) -> str | None:
        if self.estopped:
            return "estop"
        if self.link_state != "connected":
            return "link"
        if self._phase in LIGHT_PHASES:
            return "lights"
        if self._phase in SHORT_PHASES:
            return "short"
        if s.driver == "manual" and (s.manual or s.manual_lane) and now - s.manual_t > MANUAL_DEADMAN_S:
            s.let_go(cut=True)  # the page went silent (tablet off, browser gone): never resume at the old value
            return "deadman"
        car = self._cars.get(s.slot, {})
        if s.driver in ("profile", "api"):
            if car.get("finished") or car.get("eliminated"):
                return "finished"
            if s.driver == "api":
                if s.agent is None:
                    return "agent"
                if (now - s.api_last) * 1000 > self._safety.deadman_ms:
                    s.api_value = 0  # a later act without a throttle must not revive the stale one
                    return "deadman"
                if not s.api_free and self._session_state not in RUNNING_STATES:
                    return "session"
            elif self._session_state not in RUNNING_STATES:
                return "session"
        return None

    def _push(self, s: BotSlot, *, now: float | None = None, force: bool = False) -> None:
        if s.driver is None or not self.enabled:
            return
        now = self._clock() if now is None else now
        s.requested = self._requested(s, now)
        s.gate = self._gate(s, now)
        value = 0 if s.gate else min(s.requested, self._safety.max_throttle)
        if s.driver == "profile" and s.gate:
            s.profile.relaunch()  # the next start ramps up again
        if force or value != s.output:
            s.output = value
            self._link.set_bot(s.slot, value)

    def _has_tank(self, slot: int) -> bool:
        """The CU counts fuel for the cars of the 6 controllers: for car 7 it always says 0."""
        return self._fuel_mode and slot in BOT_SLOTS

    def _fuel_empty(self, slot: int) -> bool:
        return self._has_tank(slot) and self._cars.get(slot, {}).get("fuel") == 0

    # ------------------------------------------------------------ reading

    def snapshot(self, applied: list[int | None] | None = None) -> list[dict[str, Any]]:
        now = self._clock()
        out = []
        for s in self.slots[:self.bot_slots]:
            out.append({
                "slot": s.slot,
                "active": s.driver is not None,
                "driver": s.driver,
                "throttle": s.output if s.driver else None,
                "requested": s.requested if s.driver else None,
                "applied": applied[s.slot] if applied else None,
                "manual": s.manual,
                "manual_by": s.manual_by,
                "manual_cut": s.manual_cut,
                "gate": s.gate if s.driver else None,
                "profile": s.profile.to_dict(),
                "drive": getattr(s.profile, "source", None),  # corners profile: "map" or "pace"
                "brain": getattr(s.profile, "status", None),  # race brain: intent, policies, next move
                "agent": s.agent,
                "api_age_ms": round((now - s.api_last) * 1000) if s.driver == "api" else None,
                "lane_pending": now < s.lane_pending_until,
                "fuel_empty": bool(s.driver) and self._fuel_empty(s.slot),
            })
        return out

    def load_profiles(self, data: dict[str, Any]) -> None:
        for key, value in data.items():
            try:
                self.slots[C_SLOTS.index(int(key))].profile = profile_from_dict(value)  # car 7's too: no CU known yet
            except (ValueError, TypeError) as e:
                logger.warning("profile of slot %s ignored: %s", key, e)
                self._kept[str(key)] = value  # saved back untouched: it works again once the extension is back

    def dump_profiles(self) -> dict[str, Any]:
        return {str(s.slot): s.profile.to_dict() for s in self.slots} | self._kept

    def active_slots(self) -> list[int]:
        return [s.slot for s in self.slots if s.driver is not None]

    def computer_slots(self) -> list[int]:
        """Slots the computer drives (a profile or an agent): the fader is a person driving."""
        return [s.slot for s in self.slots if s.driver not in (None, "manual")]

    # ------------------------------------------------------------ helpers

    def _check_usable(self) -> None:
        if not self.enabled:
            raise ValueError("software drivers unavailable in classic mode")
        if self.bots_supported is False:
            raise ValueError("the CU firmware does not support the B command")

    def _slot(self, slot: int) -> BotSlot:
        if not isinstance(slot, int) or slot not in range(self.bot_slots):
            raise ValueError(f"invalid bot slot (0..{self.bot_slots - 1})")
        return self.slots[slot]

    def _slot_or_none(self, slot: int) -> BotSlot | None:
        return self.slots[slot] if slot in range(self.bot_slots) else None


def _clamp(value: Any) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise ValueError("throttle: integer 0..15 expected") from None
    if not 0 <= v <= 15:
        raise ValueError("throttle: integer 0..15 expected")
    return v
