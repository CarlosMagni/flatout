"""A bot driving a model of a real car on a real layout, closed loop, with what the real track does to it.

The virtual CU's cars are ideal (first-order motor, exact positions). A real one is not, and the pilots met it
badly. This puts between the pilot and the car what was measured on the track:

- the car (`Car`): a throttle under `min_move` shorts the motor (it brakes hard, b0 + b1 v, to a stop); above, the
  speed goes to k u + c, fast when accelerating (tau_acc), slowly when the throttle is only eased (tau_coast);
  curves drag; a standing car needs `breakaway` to start; it leaves the slot over its grip (lane radius), and
  stalls for good on a switch piece's dead spot when it crawls onto it;
- the position the pilot gets (`Fusion`): exact in the curves, drifting on the stretches without one (the spread
  grows with the distance since the last curve, the confidence falls with it), late by a tick, a noisy speed; a
  car that left or stalled goes silent: its position stands still at speed 0, "off" a second later; a marshal
  puts it back after `marshal_s`, somewhere near: its position is then wrong by metres and not sure, until it has
  recognised a curve or two (now and then the wrong one).

    python closed_loop.py GEOMETRY.json [--laps 30] [--profile '{"kind": "brain", "pilot": "mpc"}'] [--learned FILE]
                          [--car '{"k": 0.21, ...}'] [--physics FILE] [--seed 1]

`--physics`: the car's measured physics, as RaceLab's `garage.physics` returns it (or its `data`): the pilot is seeded
with it as the bot manager does on a real track (grip prior and ceiling, corners.grip_seed). Give the model car the
grip it stands for with `--car '{"grip": ...}'`.

Prints per lap and in all: lap time, throttle moves a second, jumps of 4+ notches, stops, offs, stalls.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (HERE.parent / "src", HERE.parents[2] / "racelab" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from racelab.bots.profiles import Context, curvature, profile_from_dict  # noqa: E402
from racelab_bots.mpc import ORDER_S  # noqa: E402

DT = 0.05  # the manager's tick
LINK_S = 0.075  # the CU takes one order per cycle
SWITCH_HALF_M = 0.12  # the dead spot of a switch piece reaches this far around its point ...
CHANGER_M = 0.6  # ... and a lane changer's this far after it (its point is the sensor, the rails cross behind it)
# chance of leaving the slot in a turn against its entry speed squared over the lane's radius (m/s²). Every turn of 36 sessions,
# 2026-12-21 and 22: 7376 turns driven through, 547 real offs (the car rolled, then nothing for 1.5 s); the bots' own, their entry told
# by the gyro. Under 7: 4 in 1542. (Until that evening the law came from 31 crashes and was three times too hard under 9.)
LEAVE = ((0.0, 0.002), (4.0, 0.003), (7.0, 0.009), (9.0, 0.021), (11.0, 0.050), (13.0, 0.102), (15.0, 0.168), (18.0, 0.238), (22.0, 0.265), (40.0, 0.35))
# ... and once in the turn, the most it holds: drawn at each turn, mean and spread (m/s²). Over the same sessions, by the gyro: 0 offs in
# 1107 moments of 50 ms spent at 13 to 17, 2.2 % of them over 17. Without it a pilot could enter slowly and go flat out inside for
# free: a network trained here did.
HOLD = (19.0, 2.0)
HOLD_AFTER_M = 0.15  # ... from this far into the turn: at its entry the car still brakes, LEAVE speaks


def leave_chance(a: float) -> float:
    for (a0, p0), (a1, p1) in zip(LEAVE, LEAVE[1:]):
        if a <= a1:
            return p0 + (p1 - p0) * (a - a0) / (a1 - a0)
    return 1.0


@dataclass
class Car:
    """A real car, as measured (the defaults: a Carrera 1:24 on its own bot laps, 2026-12-21)."""

    min_move: float = 5.0  # under this throttle the CU shorts the motor: it brakes
    breakaway: float = 7.0  # a standing car starts at this throttle, not under
    k: float = 0.21  # m/s per notch ...
    c: float = 0.8  # ... plus this: the speed it settles at on a straight
    tau_acc: float = 0.45  # s, towards a higher speed
    tau_coast: float = 1.1  # s, towards a lower one with the motor still driven
    b0: float = 3.3  # m/s², braking on a lift at standstill speed ...
    b1: float = 1.0  # ... plus this per m/s
    curve_drag: float = 0.35  # m/s² per (1/m of curvature x m/s): the guide and the tyres scrub in a curve
    grip: float = 11.0  # m/s², lateral acceleration it holds (humans hold 1.6 m/s on the tight lane of an R1)
    stall_v: float = 0.35  # m/s: slower than this on a dead spot, it stays there
    latency_s: float = 0.1  # from the pilot's decision to the rails
    # as measured on recorded sessions (tools/compare_real.py):
    shares: tuple = ()  # the share of its drive the car gets after each put-back (how its braids sit): one drawn each time
    leave: bool = False  # it leaves the slot by chance (LEAVE), not over a sharp `grip`
    share: float = 1.0  # ... the one in use

    @classmethod
    def of_sheet(cls, motor: dict, **kw) -> "Car":
        """The car of a calibration sheet's `motor` part (docs/calibration.md)."""
        names = {"drag": "curve_drag"}
        return cls(**{names.get(k, k): motor[k] for k in ("k", "c", "tau_acc", "tau_coast", "b0", "b1", "drag", "min_move",
                                                          "breakaway")}, latency_s=motor["latency_s"] + ORDER_S, **kw)

    def step(self, v: float, u: float, kappa: float, dt: float) -> float:
        if v <= 0.02 and u < self.breakaway:
            return 0.0
        if u < self.min_move:
            a = -(self.b0 + self.b1 * v)
        else:
            target = self.share * (self.k * u + self.c)
            a = (target - v) / (self.tau_acc if target > v else self.tau_coast)
        a -= self.curve_drag * abs(kappa) * v
        return max(0.0, v + a * dt)


@dataclass
class Fusion:
    """What the IMU fusion publishes of the car: see the module docstring."""

    sigma0: float = 0.08  # m, in a curve
    grow: float = 0.12  # m of spread per metre driven since the last curve (measured: 0.1 m -> 0.5 m over 4 m)
    conf_hi: float = 0.02
    conf_lo: float = 1.5  # the fusion's conf_sigma_lo_m
    v_noise: float = 0.08
    off_after_s: float = 1.0
    dropout_per_min: float = 0.0  # node power cuts while driving (worn braids): each a 0.3 s hole
    err_share: float = 0.6  # the real error as a share of the spread the fusion gives (it is a cautious one)
    # a car put back (292 of them, 2026-12-21): found again after one curve 2 times in 3, sure of a wrong place 1 in 6
    lost: bool = True
    found_1: float = 0.67  # ... at each curve
    sure_wrong: float = 0.16
    err: float = 0.0
    since_curve: float = 0.0
    drift: float | None = None
    # as measured on a recorded session: the speed's error lasts (0.3 s), the lane told after a turn may be the wrong one
    # or not known, the car loses its power for good now and then (`cut_per_min`; it stands until somebody touches it)
    late: float = 0.0  # m per metre since the turn: the place told falls behind (negative) or runs ahead
    v_err: float = 0.0  # m/s, standard deviation of that lasting error
    lane_wrong: float = 0.0
    lane_unknown: float = 0.0
    cut_per_min: float = 0.0
    find_turns: tuple = ()  # turns driven before it knows its place again, one figure drawn per put-back (else `found_1`) ...
    lost_per_min: float = 0.0  # ... and spells of not knowing it without having been put back
    turns_left: int = 0
    state: str = ""  # "lost" / "wrong" (sure of a wrong place) since the car was put back; "": it knows

    def put_back(self, rng: random.Random) -> None:
        self.err, self.since_curve = rng.gauss(0, 0.3), 2.0
        if self.lost:
            self.err, self.state = rng.gauss(0, 1.5) if rng.random() < 0.7 else rng.uniform(-8, 8), "lost"

    def lose(self, luck: random.Random) -> None:
        self.state, self.turns_left = "lost", luck.choice(self.find_turns)

    def curve_done(self, rng: random.Random) -> None:
        if self.state and self.find_turns:
            self.turns_left -= 1
            if self.turns_left <= 0:
                self.state, self.err = "", rng.gauss(0, 0.1)
            return
        if self.state:
            x = rng.random()
            self.state = "" if x < self.found_1 or self.state == "wrong" else "wrong" if x < self.found_1 + self.sure_wrong else "lost"
            if not self.state:
                self.err = rng.gauss(0, 0.1)

    def conf(self) -> float:
        if self.state:
            return 0.1 if self.state == "lost" else 0.8
        sigma = self.sigma0 + self.grow * self.since_curve
        return max(0.0, min(1.0, (self.conf_lo - sigma) / (self.conf_lo - self.conf_hi)))


@dataclass
class Result:
    laps: list[float] = field(default_factory=list)
    sent: list[int] = field(default_factory=list)
    stops: int = 0
    offs: int = 0
    stalls: int = 0
    off_at: list[float] = field(default_factory=list)
    stop_at: list[float] = field(default_factory=list)
    seconds: float = 0.0
    # per corner, per clean pass: where the pilot lifted for it (m before its entry) and the lowest speed in it
    entries: list[float] = field(default_factory=list)  # speed at the entry of each turn
    cuts: int = 0
    driven_s: float = 0.0  # on the track and told so
    zero_s: float = 0.0  # ... of which at throttle 0
    lost_s: float = 0.0  # ... not knowing its place (confidence under 0.3)
    clean: list[float] = field(default_factory=list)  # laps without an off
    flips: int = 0  # ... changes between 0 and a driving throttle
    lifts: dict[int, list[float]] = field(default_factory=dict)
    vmins: dict[int, list[float]] = field(default_factory=dict)

    def summary(self) -> dict:
        moves = [abs(b - a) for a, b in zip(self.sent, self.sent[1:])]
        n, T = max(1, len(self.laps)), max(1e-9, self.seconds)
        tail = sorted(self.laps[-max(1, len(self.laps) // 3):])
        def spread(d: dict[int, list[float]]) -> float | None:
            """Lap to lap, over the last two thirds of the passes: the median over the corners of the std dev."""
            sds = []
            for xs in d.values():
                xs = xs[len(xs) // 3:]
                if len(xs) >= 4:
                    m = sum(xs) / len(xs)
                    sds.append(math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)))
            return round(sorted(sds)[len(sds) // 2], 3) if sds else None

        return {"laps": len(self.laps), "best_s": round(min(self.laps), 2) if self.laps else None,
                "brake_point_sd_m": spread(self.lifts), "corner_vmin_sd": spread(self.vmins),
                "late_median_s": round(tail[len(tail) // 2], 2) if tail else None,
                "moves_per_s": round(sum(m > 0 for m in moves) / T, 2), "jumps_per_s": round(sum(m >= 4 for m in moves) / T, 2),
                "stops_per_lap": round(self.stops / n, 2), "offs_per_lap": round(self.offs / n, 2),
                "stalls_per_lap": round(self.stalls / n, 2)}


def run(geometry: dict, profile, *, car: Car | None = None, fusion: Fusion | None = None, laps: int = 30, lane: int = 1,
        seed: int = 1, marshal_s: float | list = 4.0, max_s: float = 1500.0, slot: int = 0, on_tick=None,
        settings: dict | None = None, changes: dict | None = None) -> Result:
    """Drive `profile` (anything with output(ctx) / on_lap) for `laps` laps. -> Result.
    `settings`: the car's CU settings as RaceLab knows them (None: not known). `changes`: {lap: (car attributes to
    set, new settings or None)}: the car is reprogrammed in the Garage after that lap (a new brake level...)."""
    car, fus, rng = car or Car(), fusion or Fusion(), random.Random(seed)
    luck = random.Random(1000 + seed)  # of what was measured on the track: apart, so that without it nothing changes
    v_off, v_old, told, known, prev_u = 0.0, 0.0, lane, True, 0
    wait = marshal_s if not isinstance(marshal_s, list) else luck.choice(marshal_s)
    if car.shares:
        car.share = luck.choice(car.shares)
    geo = curvature(geometry)
    n, ds, L, fin = geo["n"], geo["ds"], geo["length"], geo["finish"]
    kc = geo["kappa"]
    kl = [abs(k) for k in geo["lanes"][lane]]
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    pts = [c for c in geometry.get("changers") or [] if num(c)]
    pts += [m["at"] for m in geometry.get("merges") or [] if isinstance(m, dict) and num(m.get("at"))]
    pts += [c for c in geometry.get("pit") or [] if num(c)]
    switch = [False] * n
    for u in pts:
        for d in range(-round(SWITCH_HALF_M / ds), round((CHANGER_M if u in (geometry.get("changers") or []) else SWITCH_HALF_M) / ds) + 1):
            switch[(int((u % 1.0) * n) + d) % n] = True
    idx = lambda s: int(((s / L + fin) % 1.0) * n) % n  # noqa: E731  s: metres from the finish line
    res = Result()
    corner, cid = [-1] * n, -1  # per sample: its corner
    for j in range(n):
        if abs(kc[j]) > 1.0:
            cid += 0 if j and abs(kc[j - 1]) > 1.0 else 1
            corner[j] = cid
    lift_s: float | None = None  # where the throttle last went to 0 on this straight
    in_c, vmin_c, clean_c = -1, 0.0, True
    hold, s_in = math.inf, 0.0  # what this turn holds, and where it began
    s, v, t, lap_t0, laps_done = 0.0, 0.0, 0.0, None, 0
    queue = [0] * max(1, round(car.latency_s / DT))
    silent_since: float | None = None  # the node is silent since (left the slot, or stalled on a dead spot)
    hole_until, frozen, coast = 0.0, (0.0, 0.0), 0.0
    off_n, standing, leaves = 0, 0.0, None  # leaves: when the car will be out of the slot, once a turn's speed decided it
    while len(res.laps) < laps and t < max_s:
        i = idx(s)
        # ---- what the pilot sees
        if silent_since is None and t >= hole_until and fus.dropout_per_min and rng.random() < fus.dropout_per_min / 60 * DT:
            hole_until = t + 0.3
        if silent_since is not None or t < hole_until:
            since = t - (silent_since if silent_since is not None else hole_until - 0.3)
            coast = max(0.0, coast - 4.0 * DT)  # the fusion lets a silent car roll on, slowing, until it is "off"
            frozen = ((frozen[0] + coast * DT / L) % 1.0, frozen[1])
            pos = {"s": frozen[0], "v": round(coast, 2), "lane": told, "lane_known": known, "off": since >= fus.off_after_s,
                   "conf": round(frozen[1], 3), "age_ms": 1000 * DT}
        else:
            if abs(kc[i]) > 1.0 and not fus.state:
                fus.since_curve, fus.err, fus.drift = 0.0, 0.7 * fus.err, None  # the curve tells where the car is
            elif not fus.state:
                if fus.drift is None:  # on a straight the speed is what is not known: one error per stretch,
                    fus.drift = fus.late + fus.err_share * fus.grow * rng.gauss(0, 1.0)  # growing with the distance like the spread
                fus.since_curve += v * DT
                fus.err += fus.drift * v * DT
            conf = fus.conf()
            s_est = (s + fus.err - v * DT) % L  # one tick late
            if fus.v_err:
                e = math.exp(-DT / 0.3)
                v_off = e * v_off + math.sqrt(1 - e * e) * luck.gauss(0, fus.v_err)
            pos = {"s": s_est / L, "v": max(0.0, v_old + v_off + rng.gauss(0, fus.v_noise)), "lane": told, "lane_known": known, "off": False,
                   "conf": round(conf, 3), "age_ms": 1000 * DT}  # (the speed is as old as the place)
            frozen, coast = (s_est / L, conf), v
        v_old = v
        ctx = Context(now=t, since_cross_s=None if lap_t0 is None else t - lap_t0, laps=laps_done, pos=pos,
                      geometry=geometry, slot=slot, settings=settings)
        u = int(profile.output(ctx))
        res.sent.append(u)
        if not pos["off"]:
            res.driven_s += DT
            res.zero_s += DT * (u == 0)
            if int(t / LINK_S) != int((t - DT) / LINK_S):  # (counted on what the radio link sends: one order per CU cycle)
                res.flips += (u == 0) != (prev_u == 0)
                prev_u = u
            res.lost_s += DT * (pos["conf"] < 0.3)
        if on_tick:
            on_tick(t, s, v, u, pos)
        queue.append(u)
        applied = queue.pop(0)
        c_now = corner[i]  # predictability: the braking point and the lowest speed of each corner, pass after pass
        if silent_since is not None:
            clean_c, lift_s = False, None
        elif c_now < 0:
            if in_c >= 0:
                fus.curve_done(rng)
                if fus.lane_wrong or fus.lane_unknown:
                    x = luck.random()
                    known, told = x >= fus.lane_unknown, 1 - lane if fus.lane_unknown <= x < fus.lane_unknown + fus.lane_wrong else lane
                    told = told if known else 0  # (an unknown lane is published as 0)
            if in_c >= 0 and clean_c:
                res.vmins.setdefault(in_c, []).append(vmin_c)
            in_c, clean_c = -1, True
            if u == 0 and len(res.sent) > 1 and res.sent[-2] > 0:
                lift_s = s
        else:
            if in_c != c_now:
                res.entries.append(v)
                if car.leave:
                    leaves = t + 0.15 if luck.random() < leave_chance(v * v * max(k for k, c in zip(kl, corner) if c == c_now)) else None
                    hold, s_in = luck.gauss(*HOLD), s
                if lift_s is not None and clean_c:
                    res.lifts.setdefault(c_now, []).append((s - lift_s) % L)
                in_c, vmin_c, lift_s = c_now, v, None
            vmin_c = min(vmin_c, v)
            if car.leave and leaves is None and (s - s_in) % L > HOLD_AFTER_M and v * v * kl[i] > hold:
                leaves = t + 0.05
        # ---- the car
        if silent_since is not None:
            if t - silent_since >= wait:  # put back / pushed: on the rails, standing, just past the place
                silent_since, v = None, 0.0
                s = (s + 0.3) % L
                fus.put_back(rng)
                if fus.find_turns:
                    fus.lose(luck)
                    if not fus.turns_left:  # found at once
                        fus.state, fus.err = "", rng.gauss(0, 0.1)
                in_c, leaves = -1, None
                if isinstance(marshal_s, list):
                    wait = luck.choice(marshal_s)
                if car.shares:
                    car.share = luck.choice(car.shares)
        else:
            if fus.lost_per_min and not fus.state and luck.random() < fus.lost_per_min / 60 * DT:
                fus.lose(luck)
                fus.turns_left = max(1, fus.turns_left)
            v = car.step(v, applied, kl[i], DT)
            s_new = s + v * DT
            if fus.cut_per_min and v > 0.1 and luck.random() < fus.cut_per_min / 60 * DT:  # no power any more
                res.cuts += 1
                res.off_at.append(round(s, 2))
                silent_since, v = t, 0.0
            elif (leaves is not None and t >= leaves) if car.leave else v * v * kl[i] > car.grip:  # out of the slot
                res.offs += 1
                res.off_at.append(round(s, 2))
                silent_since, v = t, 0.0
            elif switch[i] and v < car.stall_v and applied < car.breakaway and v > 0.0 or (switch[i] and v == 0.0 and standing > 0.2):
                res.stalls += 1
                res.off_at.append(round(s, 2))
                silent_since, v = t, 0.0
            if s_new >= L:
                s_new -= L
                if lap_t0 is not None:
                    res.laps.append(t - lap_t0)
                    if len(res.off_at) == off_n:
                        res.clean.append(t - lap_t0)
                    laps_done += 1
                    profile.on_lap(laps_done, round((t - lap_t0) * 1000), False)
                    if changes and laps_done in changes:
                        attrs, new = changes[laps_done]
                        for name, value in attrs.items():
                            setattr(car, name, value)
                        settings = new if new is not None else settings
                lap_t0, off_n = t, len(res.off_at)
            s = s_new
            if v < 0.05 and silent_since is None:
                standing += DT
                if abs(standing - 1.0) < DT / 2:
                    res.stops += 1
                    res.stop_at.append(round(s, 2))
            else:
                standing = 0.0
        t += DT
    res.seconds = t
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("geometry")
    ap.add_argument("--laps", type=int, default=30)
    ap.add_argument("--profile", default='{"kind": "brain", "pilot": "mpc"}')
    ap.add_argument("--learned", help="a learned file of the bots (its `profile` is imported)")
    ap.add_argument("--car", default="{}")
    ap.add_argument("--fusion", default="{}")
    ap.add_argument("--physics", help="the car's garage.physics (JSON)")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    geometry = json.loads(Path(a.geometry).read_text())
    profile = profile_from_dict(json.loads(a.profile))
    if a.learned:
        profile.import_learned(json.loads(Path(a.learned).read_text())["profile"])
    if a.physics:
        doc = json.loads(Path(a.physics).read_text())
        profile.car_sections({"physics": {"data": doc.get("data", doc)}})
    res = run(geometry, profile, car=Car(**json.loads(a.car)), fusion=Fusion(**json.loads(a.fusion)), laps=a.laps, seed=a.seed)
    print("laps (s):", " ".join(f"{x:.1f}" for x in res.laps))
    print(json.dumps(res.summary()))
    print("left / stalled at (m):", res.off_at, " stopped at (m):", res.stop_at)


if __name__ == "__main__":
    main()
