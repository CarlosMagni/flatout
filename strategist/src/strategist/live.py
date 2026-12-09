"""Live strategist: a RaceLab client that makes the brain's decisions for one car.

On the track, configure the car as Auto with the Race brain (pilot mpc, lane keep, pit
off) — by hand in the UI, or send `bot.profile` first. Then:

    python -m strategist.live --policy out/maison/policy.npz                  # localhost:8130
    python -m strategist.live --policy out/maison/policy.npz --dry-run        # print, send nothing
    python -m strategist.live --policy out/maison/policy.npz --no-fuel        # fuel not managed: never a pit

Every state message feeds the observation memory. A decision is made at each of our laps and,
for a checkpoint trained with `--per-changer`, also on the approach of each lane changer (so it
can plan an overtake over several changers); the greedy action goes out: `bot.params` for the
risk, `bot.brain` for a lane change or a pit stop. A pit stop is never requested when the CU's
fuel mode is off (or with `--no-fuel`). Safety is the app's: STOP, dead-man, lights and
session gates stay in front of everything. Not exercised on hardware yet.
"""

from __future__ import annotations

import argparse
import time

from racelab.client import DEFAULT_URL, SyncClient

from .env import action_parts
from .observation import DECIDE_AHEAD_S, DECIDE_BASE_M, ObsState, next_changer
from .policy import NumpyPolicy


def choose(policy: NumpyPolicy, obs_state: ObsState, state: dict, geometry: dict | None, *,
           kind: str, fuel: bool = True) -> tuple[int, int, float]:
    """(lane, pit, risk) of the greedy action. `kind` "line" (at a lap) or "changer" (on the
    approach of one): a lane move counts at a changer only when the checkpoint decides there;
    pit is forced off without fuel."""
    if not fuel:
        state = {**state, "cu": {**(state.get("cu") or {}), "fuel_mode": False}}
    obs = obs_state.build(state, geometry)
    lane, pit, risk = action_parts(policy.greedy(obs))
    if policy.meta.get("per_changer") and kind == "line":
        lane = 0
    return lane, int(bool(pit) and fuel and bool(obs[19])), risk


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--policy", required=True)
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--slot", type=int, default=0)
    ap.add_argument("--rate", type=float, default=10.0, help="state reads per second")
    ap.add_argument("--ref-lap-ms", type=float, default=None, help="observation normaliser (default: the checkpoint's)")
    ap.add_argument("--no-fuel", action="store_true", help="fuel is not part of this race: never ask for a pit")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    policy = NumpyPolicy.load(args.policy)
    per_changer = bool(policy.meta.get("per_changer"))
    obs_state = ObsState(ref_lap_ms=args.ref_lap_ms or policy.meta.get("ref_lap_ms") or 6000.0)
    obs_state.set_slot(args.slot)
    decided_laps, decided_changer = -1, None
    with SyncClient(args.url, agent="strategist") as client:
        geometry = (client.request("meta") or {}).get("track")
        print(f"strategist sur le slot {args.slot} — Ctrl+C pour sortir"
              + (" (dry-run : rien n'est envoyé)" if args.dry_run else "")
              + (" (décisions à chaque changer)" if per_changer else ""))
        try:
            while True:
                state = client.state
                if not state:
                    time.sleep(1 / args.rate)
                    continue
                car = next((c for c in state.get("cars") or [] if c.get("slot") == args.slot), {})
                laps = int(car.get("laps", 0) or 0)
                obs_state.note(state, time.monotonic())
                kind = None
                if decided_laps == -1 or laps > decided_laps:
                    kind, decided_laps = "line", laps
                elif per_changer:
                    pos = next((c for c in (state.get("positions") or {}).get("cars") or []
                                if c.get("slot") == args.slot), {})
                    ahead = next_changer(state, args.slot, geometry)
                    v = pos.get("v") if isinstance(pos.get("v"), (int, float)) else 0.0
                    if ahead is None or ahead[1] > DECIDE_AHEAD_S * v + DECIDE_BASE_M:
                        decided_changer = None
                    elif ahead[0] != decided_changer and not car.get("pit"):
                        kind, decided_changer = "changer", ahead[0]
                if kind:
                    fuel = bool((state.get("cu") or {}).get("fuel_mode")) and not args.no_fuel
                    lane, pit, risk = choose(policy, obs_state, state, geometry, kind=kind, fuel=fuel)
                    running = (state.get("session") or {}).get("state") in ("running", "finishing")
                    print(f"tour {laps} ({kind}): lane={'CHANGE' if lane else 'stay'} "
                          f"pit={'OUI' if pit else 'non'} risk={risk:.1f}"
                          + ("" if running else " (hors session, rien envoyé)"), flush=True)
                    if running and not args.dry_run:
                        client.request("bot.params", slot=args.slot, params={"risk": risk})
                        if lane:
                            client.request("bot.brain", slot=args.slot, request="lane")
                        if pit:
                            client.request("bot.brain", slot=args.slot, request="pit")
                time.sleep(1 / args.rate)
        except KeyboardInterrupt:
            print("\nbye")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
