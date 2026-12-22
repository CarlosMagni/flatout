"""Train the "net" pilot (racelab_bots/net.py) for one track: a small network learns to drive thousands of simulated cars at once.

    python train_net.py GEOMETRY.json --sheets SHEETS.json --out ../src/racelab_bots/net.json [--iterations 450] [--seed 2]

GEOMETRY: the layout's shape as closed_loop.py takes it. SHEETS: {car: {"motor": {...}}}, the motor part of the calibration sheets.
Needs torch (the pilot itself only needs numpy). About 7 minutes on 3 cores of an M4.

The simulator is closed_loop.py's, in tensors: same motor, same delay, same place that drifts between the turns, same lane told wrong
or not at all, same chances of leaving a turn (LEAVE at its entry, HOLD inside). Each simulated car differs a little from its sheet.
First a lesson (imitate a driver who sees the truth: flat out, then hard on the brake), then practice (PPO): metres made good, less
what an off costs (WAIT_S standing) and a little per move of the trigger. The value network sees the truth, the pilot never does.

Judge a new network with closed_loop.py, which is not what it was trained in, against the MPC on the same seeds, before it drives a
car. It exploits every hole of a simulator: before HOLD it entered turns slowly and went flat out inside them.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import torch
from torch import nn

import closed_loop as C
from racelab_bots.net import AHEAD, KEYS, MID, SOON, TICKS, V_TOP, FREE_GRIP, envelope

DT, REPEAT = C.DT, 2  # an order stands for two ticks
CARS, STEPS, GAMMA, LAMBDA = 2048, 64, 0.985, 0.95
WAIT_S = 8.0  # what an off costs: until somebody puts the car back
WIDTH, NOBS, NTRUE = 128, 5 + 4 + len(AHEAD) + 2 * len(SOON) + len(KEYS) + 1, 8
AHEAD, SOON, MID = (torch.tensor(x, dtype=torch.float32) for x in (AHEAD, SOON, MID))


class Track:
    def __init__(self, geometry: dict) -> None:
        g = C.curvature(geometry)
        self.n, self.ds, self.length, self.finish = g["n"], g["ds"], g["length"], g["finish"]
        centre = torch.tensor(g["kappa"], dtype=torch.float32).abs()
        self.kappa = torch.tensor(g["lanes"], dtype=torch.float32).abs()
        self.curved = centre > 1.0
        starts = self.curved & ~torch.cat([torch.tensor([False]), self.curved[:-1]])
        self.corner = torch.where(self.curved, starts.cumsum(0) - 1, -1)
        self.corners = int(self.corner.max()) + 1
        self.tightest = torch.stack([torch.stack([k[self.corner == c].max() for c in range(self.corners)]) for k in self.kappa])

    def at(self, s: torch.Tensor) -> torch.Tensor:
        return (((s / self.length + self.finish) % 1.0) * self.n).long() % self.n


def leave_chance(a: torch.Tensor) -> torch.Tensor:
    x, y = (torch.tensor(q) for q in zip(*C.LEAVE))
    i = (torch.searchsorted(x, a) - 1).clamp(0, len(x) - 2)
    return y[i] + ((a - x[i]) / (x[i + 1] - x[i])).clamp(0, 1) * (y[i + 1] - y[i])


def features(track: Track, s, v, conf, lane, known, sent, last, car, min_move, limits, brakes) -> torch.Tensor:
    """NetProfile.features (racelab_bots/net.py), for many cars; tests/test_net.py holds the two together. `sent`: the orders of the
    last ticks, `last`: the last decisions, newest first; `limits`, `brakes`: [car, lane 0 / 1 / the slower, place]."""
    told, row = v, torch.arange(len(s))[:, None]
    here = track.at(s)
    ln = torch.where(known, lane, 2)
    kappa = torch.where(known, track.kappa[lane, here], track.kappa[:, here].amax(0))
    k, c, tau_acc, tau_coast, b0, b1, drag = car.T
    for j in range(TICKS - 1, -1, -1):
        u = sent[:, j]
        goal = k * u + c
        a = torch.where(u < min_move, -(b0 + b1 * v), (goal - v) / torch.where(goal > v, tau_acc, tau_coast)) - drag * kappa * v
        v2 = (v + a * DT).clamp(min=0)
        s, v = s + (v + v2) / 2 * DT, v2
    fast = brakes[row, ln[:, None], track.at(s[:, None] + v[:, None] * SOON)]
    look = limits[row, ln[:, None], track.at(s[:, None] + AHEAD)]
    return torch.cat([torch.stack([told / 3, v / 3, conf, (conf < 0.3).float(), known.float()], 1), last / 15, look / 4, fast / 4,
                      (v[:, None] - fast).clamp(-2, 2), car / MID - 1, min_move[:, None] / 5], 1)


class Cars:
    def __init__(self, track: Track, sheets: dict[str, dict], n: int = CARS) -> None:
        self.track, self.n = track, n
        motors = [s["motor"] for s in sheets.values()]
        kind = torch.arange(n) % len(motors)
        each = lambda f: torch.tensor([f(m) for m in motors], dtype=torch.float32)[kind]  # noqa: E731
        self.sheet = each(lambda m: [m[k] for k in KEYS])
        self.car = self.sheet * (1 + 0.1 * torch.randn(n, len(KEYS))).clamp(0.7, 1.3)  # the car as it is today
        self.min_move, self.breakaway = each(lambda m: m["min_move"]), each(lambda m: m["breakaway"])
        self.delay = ((each(lambda m: m["latency_s"]) + C.ORDER_S) / DT).round().long().add(torch.randint(-1, 2, (n,))).clamp(1, 5)
        self.grip, self.share = (1 + 0.05 * torch.randn(n)).clamp(0.85, 1.15), 1 - 0.25 * torch.rand(n) ** 2
        learnt = 7 + 4.5 * torch.rand(n, 2, track.corners + 1)  # m/s², what its bot believes each corner holds in each lane
        learnt[:, :, -1] = FREE_GRIP  # (index -1: no corner)
        lim = torch.sqrt(learnt[:, :, track.corner] / track.kappa.clamp(min=0.3)[None]).clamp(max=V_TOP)
        self.limits = torch.cat([lim, lim.amin(1, keepdim=True)], 1)
        self.brakes = torch.empty_like(self.limits)
        for i in range(n):
            self.brakes[i] = torch.from_numpy(envelope(self.limits[i].numpy(), dict(zip(KEYS, self.sheet[i].tolist())), track.ds))
        self.strict = torch.rand(n) < 0.35  # a car that holds 11.5 and not a bit more, whatever its turn
        zero, no = torch.zeros(n), torch.zeros(n, dtype=torch.bool)
        self.s, self.v, self.lane = torch.rand(n) * track.length, zero.clone(), torch.randint(0, 2, (n,))
        self.told_lane, self.known, self.lost, self.wrong, self.fresh = self.lane.clone(), ~no, no.clone(), no.clone(), ~no
        self.err, self.since, self.drift, self.v_err, self.v_before, self.deep = (zero.clone() for _ in range(6))
        self.sent, self.last = torch.zeros(n, 8), torch.zeros(n, 4)
        self.inside, self.leaves, self.holds = track.corner[track.at(self.s)], zero + 9, zero + 99
        self.offs = 0
        self._told()

    def _told(self) -> None:
        """The place, speed and confidence the fusion publishes (closed_loop.Fusion)."""
        curve, sure = self.track.curved[self.track.at(self.s)], ~(self.lost | self.wrong)
        a, b = sure & curve, sure & ~curve
        self.err, self.since = torch.where(a, 0.7 * self.err, self.err), torch.where(a, 0.0, self.since)
        self.fresh |= a
        self.drift = torch.where(b & self.fresh, 0.6 * 0.12 * torch.randn(self.n), self.drift)
        self.fresh &= ~b
        self.since, self.err = self.since + b * self.v * DT, self.err + b * self.drift * self.v * DT
        conf = ((1.5 - 0.08 - 0.12 * self.since) / 1.48).clamp(0, 1)
        self.conf = torch.where(self.lost, 0.1, torch.where(self.wrong, 0.8, conf))
        e = math.exp(-DT / 0.3)
        self.v_err = e * self.v_err + math.sqrt(1 - e * e) * 0.1 * torch.randn(self.n)
        self.told_s = (self.s + self.err - self.v * DT) % self.track.length
        self.told_v = (self.v_before + self.v_err + 0.08 * torch.randn(self.n)).clamp(min=0)
        self.v_before = self.v.clone()

    def seen(self) -> torch.Tensor:
        return features(self.track, self.told_s, self.told_v, self.conf, torch.where(self.known, self.told_lane, 0), self.known,
                        self.sent, self.last, self.sheet, self.min_move, self.limits, self.brakes)

    def truth(self) -> torch.Tensor:
        next_k = self.track.kappa[self.lane, self.track.at(self.s + 0.5)].clamp(min=0.7)
        return torch.stack([self.v / 3, self.err.clamp(-3, 3), self.lane.float(), self.grip, self.share, self.delay / 3,
                            (self.leaves < 1).float(), torch.sqrt(11 / next_k) / 4], 1)

    def step(self, u: torch.Tensor) -> torch.Tensor:
        """Drive REPEAT ticks at throttle `u` -> metres made good."""
        n, tr = self.n, self.track
        gain = -0.03 * (u != self.last[:, 0]) - 0.05 * ((u == 0) != (self.last[:, 0] == 0))
        self.last = torch.cat([u[:, None], self.last[:, :3]], 1)
        k, c, tau_acc, tau_coast, b0, b1, drag = self.car.T
        for _ in range(REPEAT):
            self.sent = torch.cat([u[:, None], self.sent[:, :-1]], 1)
            now = self.sent.gather(1, self.delay[:, None])[:, 0]
            goal = self.share * (k * now + c)
            a = torch.where(now < self.min_move, -(b0 + b1 * self.v), (goal - self.v) / torch.where(goal > self.v, tau_acc, tau_coast))
            v = (self.v + (a - drag * tr.kappa[self.lane, tr.at(self.s)] * self.v) * DT).clamp(min=0)
            self.v = v = torch.where((self.v <= 0.02) & (now < self.breakaway), 0.0, v)
            self.s, gain = (self.s + v * DT) % tr.length, gain + v * DT
            i = tr.at(self.s)
            corner = tr.corner[i]
            enters, done = (corner >= 0) & (corner != self.inside), (corner < 0) & (self.inside >= 0)
            chance = leave_chance(v * v * tr.tightest[self.lane, corner.clamp(min=0)] / self.grip)
            self.leaves = torch.where(enters, torch.where((torch.rand(n) < chance) & ~self.strict, 0.15, 9.0), self.leaves)
            self.deep = torch.where(enters, 0.0, self.deep + v * DT)
            holds = torch.where(self.strict, 11.5, C.HOLD[0] + C.HOLD[1] * torch.randn(n)) * self.grip
            self.holds = torch.where(enters, holds, self.holds)
            over = (corner >= 0) & (self.leaves > 1) & (self.strict | (self.deep > C.HOLD_AFTER_M)) & (v * v * tr.kappa[self.lane, i] > self.holds)
            self.leaves = torch.where(over, 0.05, self.leaves)
            self.leaves = torch.where(self.leaves < 1, self.leaves - DT, self.leaves)
            x, looking = torch.rand(n), done & (self.lost | self.wrong)  # a turn: the car knows its place again, or a wrong one
            found = looking & ((x < 0.67) | self.wrong)
            fooled = looking & ~found & (x < 0.83)
            self.err = torch.where(found, 0.1 * torch.randn(n), self.err)
            self.lost, self.wrong = torch.where(looking, ~found & ~fooled, self.lost), torch.where(looking, fooled, self.wrong)
            x = torch.rand(n)
            self.known = torch.where(done, x >= 0.25, self.known)
            self.told_lane = torch.where(done, torch.where(x < 0.31, 1 - self.lane, self.lane), self.told_lane)
            out = (self.leaves <= 0) | (torch.rand(n) < DT * 0.3 / 60)  # left the slot, or lost its power
            self.offs += int(out.sum())
            self.inside = torch.where(out, -1, corner)
            gain = gain - out * (WAIT_S + 1) * 1.9
            self.v, self.s = torch.where(out, 0.0, self.v), torch.where(out, (self.s + 0.3) % tr.length, self.s)
            far = torch.where(torch.rand(n) < 0.7, 1.5 * torch.randn(n), torch.rand(n) * 16 - 8)
            self.err, self.since, self.leaves = torch.where(out, far, self.err), torch.where(out, 2.0, self.since), torch.where(out, 9.0, self.leaves)
            self.lost, self.wrong, self.known = self.lost | out, self.wrong & ~out, self.known & ~out
            self.lane = torch.where(out, torch.randint(0, 2, (n,)), self.lane)
            self.share = torch.where(out, 1 - 0.25 * torch.rand(n) ** 2, self.share)
            self.sent, self.last = self.sent * ~out[:, None], self.last * ~out[:, None]
            self._told()
        return gain

    def lesson(self) -> torch.Tensor:
        """What a driver who sees the truth does: the fastest speed from which it can still brake, and no slower."""
        row, ahead = torch.arange(self.n), (self.delay + 1) * DT
        goal = torch.minimum(*(self.brakes[row, self.lane, self.track.at(self.s + self.v * (ahead + d))] for d in (0.0, 0.1)))
        hold = (goal + 0.14 * self.track.kappa[self.lane, self.track.at(self.s)] * goal - self.car[:, 1]) / self.car[:, 0]
        u = torch.where(self.v > goal + 0.12, 0.0, torch.where(self.v < goal - 0.25, 15.0, hold.round()))
        least = torch.maximum(self.min_move, torch.where(self.v < 0.3, self.breakaway.clamp(min=6), 0.0))
        return torch.where((u > 0) | (self.v < 0.3), torch.maximum(u, least), u).clamp(0, 15).round().long()


def train(track: Track, sheets: dict, iterations: int, lessons: int = 250, cars: int = CARS) -> nn.Module:
    net = lambda i, o: nn.Sequential(nn.Linear(i, WIDTH), nn.Tanh(), nn.Linear(WIDTH, WIDTH), nn.Tanh(), nn.Linear(WIDTH, o))  # noqa: E731
    pilot, value, env = net(NOBS, 16), net(NOBS + NTRUE, 1), Cars(track, sheets, cars)
    with torch.no_grad():
        pilot[-1].weight *= 0.01
        pilot[-1].bias[:] = 0
    u = torch.arange(16)[None]
    no = (u > 0) & (u < env.min_move[:, None])  # throttles that do not drive the car
    choice = lambda o, m: torch.distributions.Categorical(logits=pilot(o).masked_fill(m, -1e9))  # noqa: E731
    opt = torch.optim.Adam(pilot.parameters(), 2e-3)
    for it in range(lessons):
        seen, said = [], []
        with torch.no_grad():
            for _ in range(8):
                seen.append(env.seen())
                said.append(env.lesson())
                env.step(torch.where(torch.rand(cars) < 1 - it / 120, said[-1], choice(seen[-1], no).sample()).float())
        loss = -choice(torch.cat(seen), no.repeat(8, 1)).log_prob(torch.cat(said)).mean()
        opt.zero_grad()
        loss.backward()
        opt.step()
    both = [*pilot.parameters(), *value.parameters()]
    opt, t0 = torch.optim.Adam(both, 3e-4), time.time()
    for it in range(iterations):
        left, offs, made = 1 - it / iterations, env.offs, 0.0
        O, P, U, L, R, V = ([] for _ in range(6))
        with torch.no_grad():
            for _ in range(STEPS):
                o = env.seen()
                p = torch.cat([o, env.truth()], 1)
                d = choice(o, no)
                a = d.sample()
                r = env.step(a.float())
                made += float(r.mean())
                for store, x in zip((O, P, U, L, R, V), (o, p, a, d.log_prob(a), r / 10, value(p)[:, 0])):
                    store.append(x)
            after, run, A = value(torch.cat([env.seen(), env.truth()], 1))[:, 0], torch.zeros(cars), [None] * STEPS
            for t in reversed(range(STEPS)):
                run = R[t] + GAMMA * (after if t == STEPS - 1 else V[t + 1]) - V[t] + GAMMA * LAMBDA * run
                A[t] = run
        O, P, U, L, V, A = (torch.cat(x) for x in (O, P, U, L, V, A))
        goal, A, mask = A + V, (A - A.mean()) / A.std(), no.repeat(STEPS, 1)
        for g in opt.param_groups:
            g["lr"] = 3e-4 * max(left, 0.05) * (2 if it < iterations / 2 else 1)
        for _ in range(3):
            for b in torch.randperm(len(O)).split(16384):
                d = choice(O[b], mask[b])
                ratio = (d.log_prob(U[b]) - L[b]).exp()
                loss = (-torch.min(ratio * A[b], ratio.clamp(0.8, 1.2) * A[b]).mean() + 0.5 * (value(P[b])[:, 0] - goal[b]).pow(2).mean()
                        - 0.006 * left * d.entropy().mean())
                opt.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(both, 0.5)
                opt.step()
        if it % 50 == 49 or it == iterations - 1:
            s = STEPS * REPEAT * DT
            print(f"{it + 1:5} {time.time() - t0:5.0f} s: {made / s:.3f} m/s made good, {60 * (env.offs - offs) / cars / s:.2f} offs a minute", flush=True)
    return pilot


def dump(pilot: nn.Module, length_m: float) -> str:
    r = lambda x: [r(y) for y in x] if isinstance(x, list) else round(x, 5)  # noqa: E731
    return json.dumps({"length_m": round(length_m, 4), "layers": [[r(m.weight.tolist()), r(m.bias.tolist())] for m in pilot if isinstance(m, nn.Linear)]},
                      separators=(",", ":"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("geometry", type=Path)
    ap.add_argument("--sheets", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--iterations", type=int, default=450)
    ap.add_argument("--seed", type=int, default=2)
    ap.add_argument("--threads", type=int, default=3)
    args = ap.parse_args()
    torch.set_num_threads(args.threads)
    torch.manual_seed(args.seed)
    road = Track(json.loads(args.geometry.read_text()))
    args.out.write_text(dump(train(road, json.loads(args.sheets.read_text()), args.iterations), road.length))
