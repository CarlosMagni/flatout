"""Fast headless training of the bots on the virtual CU: races as fast as the CPU goes, learning kept like the app does.

    python -m racelab_bots.train --data-dir DIR --layout "Maison (brouillon)" --preset maison --races 4 --laps 80

Six bots (the race brain with the MPC pilot, the profiles and car names of DIR/settings.json when present, lane policy
overtake otherwise) race on the assembled layout saved in DIR/layouts, one seed per race. What each learns is saved per
(layout "sim:<name>", car) in DIR/bots/learned, exactly as the app does, and loaded again at the start of every race: the
app's virtual CU then starts from it. Prints, per race and car, the best lap, the mean of the last 10 laps, off tracks,
contacts caused and pit stops. DIR is never written outside bots/learned.
"""

from __future__ import annotations

import argparse
import dataclasses
import statistics
import time
from pathlib import Path
from typing import Any

from carreralib import ControlUnit

from racelab.assembler import LayoutStore, build
from racelab.bots.learned import LearnedStore
from racelab.bots.manager import BotManager
from racelab.config import SIM_PRESETS, SafetyConfig, load_config
from racelab.events import LinkState
from racelab.sim import Simulator
from racelab.sim.track import Track

STEP = 0.05  # s, one CU rail cycle: the bots' tick
DEFAULT_PROFILE = {"kind": "brain", "pilot": "mpc", "lane": {"policy": "overtake"}, "pit": {"policy": "auto"}}


class _Link:
    """The manager's link, straight into the virtual CU's bot firmware (a lane request arrives one tick late)."""

    def __init__(self, cu: ControlUnit) -> None:
        self.cu, self.queue, self.estopped = cu, [], False

    def set_bot(self, slot: int, value: int | None) -> None:
        self.cu.botrelease(slot) if value is None else self.cu.setbot(slot, value)

    def lane(self, slot: int) -> None:
        self.queue.append([1, slot])

    def flush(self) -> None:
        for item in list(self.queue):
            item[0] -= 1
            if item[0] < 0:
                self.cu.botlane(item[1])
                self.queue.remove(item)

    def estop(self) -> None:
        self.estopped = True

    def clear_estop(self) -> None:
        self.estopped = False

    def resume_bots(self) -> None:
        pass


def layout_geometry(data_dir: Path, name: str) -> dict[str, Any]:
    store = LayoutStore(data_dir / "layouts")
    names = [row["name"] for row in store.list()]
    match = next((n for n in names if n.casefold() == name.casefold()), None) \
        or next((n for n in names if n.casefold().startswith(name.casefold())), None)
    if match is None:
        raise SystemExit(f"no layout named {name!r} in {data_dir / 'layouts'} (have: {', '.join(names) or 'none'})")
    doc = store.get(match)
    geo = build(doc["pieces"], name=doc["name"])["geometry"]
    if geo is None:
        raise SystemExit(f"layout {match!r} does not close: no track to race on")
    geo["name"] = match
    return geo


def race(cfg, geo: dict[str, Any], store: LearnedStore, seed: int, laps: int) -> dict[int, dict[str, Any]]:
    """One race of `laps` laps for every bot; returns per slot {laps_ms, offs, contacts, stops}."""
    slots = [d.slot for d in cfg.drivers if d.enabled and d.driven_by == "bot" and d.slot < 6] or list(range(6))
    simcfg = dataclasses.replace(cfg.sim, seed=seed, humans=[], latency_ms=0.0, jitter_ms=0.0, duplicate_rate=0.0)
    sim = Simulator(simcfg, realtime=False, track=Track(plan=geo, grip=simcfg.grip))
    sim.bot_watchdog_s = None
    sim.set_participants(set(slots))
    link = _Link(ControlUnit(sim.connect(0.01)))
    bots = BotManager(link, SafetyConfig(deadman_ms=500, max_throttle=15), clock=lambda: sim.t)
    bots.store = store
    bots.layout = lambda: "sim:" + geo["name"]
    cars = {d.slot: d.car for d in cfg.drivers}
    bots.car_of = lambda slot: cars.get(slot, "")
    bots.on_link(LinkState("connected", "sim", bots_supported=True))
    for slot in slots:
        bots.set_profile(slot, cfg.bots.get(str(slot)) or DEFAULT_PROFILE)
        bots.take(slot, "profile")
    bots.on_engine_event("session", {"state": "grid"})  # each bot takes back what it learned
    stats = {s: {"laps_ms": [], "offs": 0, "stops": 0, "last": None, "crossings": sim.cars[s].laps,
                 "was_off": False, "was_pit": False} for s in slots}
    done_laps = {s: 0 for s in slots}
    guard = laps * 16.0 + 120.0
    while sim.t < guard and min(done_laps.values()) < laps:
        snap = sim.snapshot()
        cars_state = [{"slot": c["slot"], "laps": done_laps.get(c["slot"], 0), "fuel": min(15, int(c["fuel"])),
                       "pit": c["pit"], "settings": {"speed": sim.cars[c["slot"]].speed,
                                                     "brake": sim.cars[c["slot"]].brake,
                                                     "fuel": sim.cars[c["slot"]].tank}}
                      for c in snap["cars"] if c["slot"] in slots]
        engine = {"session": {"state": "running", "laps": laps, "remaining_s": None},
                  "cu": {"phase": 0, "fuel_mode": simcfg.fuel_mode, "pit_lane": simcfg.pit_lane}, "cars": cars_state}
        positions = {"source": "sim", "age_ms": 0, "stale": False,
                     "cars": [{"slot": c["slot"], "s": c["s"], "lane": c["lane"], "v": c["v"], "off": c["off"],
                               "hit": c["contacts"]["taken"], **({"blocks": c["blocks"]} if simcfg.wreck_seen else {})}
                              for c in snap["cars"] if c["slot"] in slots]}
        bots.tick(engine, positions, sim.track_geometry())
        link.flush()
        sim.step(STEP)
        for slot in slots:
            car, st = sim.cars[slot], stats[slot]
            if car.off and not st["was_off"]:
                st["offs"] += 1
            st["was_off"] = car.off
            if car.in_pit and not st["was_pit"]:
                st["stops"] += 1
            st["was_pit"] = car.in_pit
            if car.laps > st["crossings"]:
                st["crossings"] = car.laps
                if st["last"] is not None and done_laps[slot] < laps:
                    ms = round((sim.t - st["last"]) * 1000)
                    st["laps_ms"].append(ms)
                    done_laps[slot] += 1
                    bots.on_engine_event("lap", {"slot": slot, "lap": done_laps[slot], "ms": ms, "neutralized": False})
                st["last"] = sim.t
    for slot in slots:
        stats[slot]["contacts"] = sim.cars[slot].contacts_caused
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", required=True, help="the app's data directory (settings.json, layouts/, bots/learned/)")
    ap.add_argument("--layout", required=True, help="a saved assembled layout (name or prefix)")
    ap.add_argument("--preset", default=None, help="simulator calibration (config.SIM_PRESETS), e.g. maison")
    ap.add_argument("--races", type=int, default=4)
    ap.add_argument("--laps", type=int, default=80)
    ap.add_argument("--seed0", type=int, default=1000)
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser()
    cfg = load_config(overrides=True, data_dir=str(data_dir))
    if args.preset:
        if args.preset not in SIM_PRESETS:
            raise SystemExit(f"unknown preset {args.preset!r} ({', '.join(SIM_PRESETS)})")
        cfg.sim = dataclasses.replace(cfg.sim, preset=args.preset, **SIM_PRESETS[args.preset])
    geo = layout_geometry(data_dir, args.layout)
    store = LearnedStore(data_dir / "bots" / "learned")
    names = {d.slot: d.car or d.name for d in cfg.drivers}
    print(f"{geo['name']}: {args.races} races of {args.laps} laps, preset {cfg.sim.preset or '-'}, "
          f"learning in {store.folder}")
    for k in range(args.races):
        t0 = time.time()
        stats = race(cfg, geo, store, args.seed0 + k, args.laps)
        print(f"race {k + 1}  ({time.time() - t0:.0f} s)")
        print(f"  {'car':<10} {'best':>7} {'last10':>7} {'offs':>5} {'hits':>5} {'pits':>5}")
        for slot, st in sorted(stats.items()):
            laps = [ms / 1000 for ms in st["laps_ms"]]
            if laps:
                print(f"  {names.get(slot, slot):<10} {min(laps):7.2f} {statistics.mean(laps[-10:]):7.2f} "
                      f"{st['offs']:>5} {st['contacts']:>5} {st['stops']:>5}", flush=True)
            else:
                print(f"  {names.get(slot, slot):<10} no lap", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
