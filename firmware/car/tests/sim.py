#!/usr/bin/env python3
"""The real binary (build/car.ihx) in ucsim_stm8, the simulator that comes with sdcc: python3 tests/sim.py build

`test_car play` gives the rail edges and the orders the car must follow. What ucsim 0.9.9 lacks, and what is done here:
- port interrupts: each edge sets PA2, then raises the update flag of TIM1, which the program does not use; two
  instructions laid over the binary clear it and jump to on_rail. TIM1 itself is switched off for that, so its registers
  are checked, not the light;
- `wfi`: `rim` is laid over it, the loop goes round without a rest;
- its TIM4 counts 7 % fast, so the edges come 7 % closer: the program has less time than on the chip;
- the watchdog: only the writes to it are checked.
"""
import re
import subprocess
import sys
import weakref
from pathlib import Path

B = Path(sys.argv[1])
MHZ = 16
rst = (B / "stm8.rst").read_text() + (B / "car.rst").read_text()
sym = {n: int(a, 16) for a, n in re.findall(r"^ +([0-9A-F]{6}) +\d+ _(\w+)::?$", rst, re.M)}
code = {int(a, 16): c for a, c in re.findall(r"^ +([0-9A-F]{6}) (?:[0-9A-F]{2} )+ *\[ ?\d+\] +\d+ \t(.+)$", rst, re.M)}


def after(start, what):
    return min(a for a, c in code.items() if a >= start and c.startswith(what))


WFI = after(sym["main"], "wfi")
LOOP = after(sym["main"], "call\t_car_step")
RAIL, TICK = sym["on_rail"], sym["on_tick"]
RAIL_END, TICK_END = after(RAIL, "iret"), after(TICK, "iret")


def ihx(at, *data):
    r = bytes([len(data), at >> 8, at & 255, 0, *data])
    return f":{r.hex().upper()}{-sum(r) & 255:02X}\n"


(B / "overlay.ihx").write_text(ihx(0x8034, 0x82, 0, 0x9F, 0)              # vector of TIM1's update
                               + ihx(0x9F00, 0x72, 0x5F, 0x52, 0x55, 0xCC, RAIL >> 8, RAIL & 255)         # clr, jp
                               + ihx(WFI, 0x9A) + ":00000001FF\n")


class Chip:
    def __init__(self, *eeprom):
        writable = ["-w"] if eeprom else []     # to put them there; without it the program has to unlock the EEPROM
        self.p = subprocess.Popen(["ucsim_stm8", "-t", "STM8S003", "-X", f"{MHZ}M", "-b", "-q", *writable, B / "car.ihx",
                                   B / "overlay.ihx"], text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.n = self.now = 0
        weakref.finalize(self, self.p.kill)
        self("expr sp_limit=0x100", "expr SP=0x3ff", "fill rom 0 0x3ff 0xa5", "expr tim11_on=0", "expr pa_pin=0",
             *(f"set memory rom {0x4000 + 4 * i} {v} {v ^ 255} 0 0" for i, v in enumerate(eeprom)))

    def __call__(self, *commands):
        """The values it prints. It echoes its input, now and then in the middle of an answer, so they are printed as
        0x%08x, and the end is a sum it has to make. (2 s after its start it answers ten times a second only.)"""
        self.n += 1
        end = 0x5A000000 + self.n
        self.p.stdin.write("\n".join(commands) + f"\nexpr /0 {end - 1}+1\n")
        self.p.stdin.flush()
        out = ""
        while f"{end:#010x}" not in out:
            line = self.p.stdout.readline()
            assert line, out
            out += line
        return [int(v, 16) for v in re.findall("0x[0-9a-f]{8}", out)[:-1]]

    def get(self, *at):                 # bytes
        return self(*(f"expr /0 rom[{a}]" for a in at))

    def get16(self, *at):
        v = self.get(*(b for a in at for b in (a, a + 1)))
        return [h << 8 | low for h, low in zip(v[::2], v[1::2])]

    def stack(self):
        """Bytes of it used so far: all the RAM was 0xA5 before the start."""
        ram = self.get(*range(0x30, 0x400))
        return len(ram) - next(i for i, v in enumerate(ram) if v != 0xA5)

    def run(self, until, *then):
        """Up to that cycle or a breakpoint, then these commands."""
        ns = max(until - self.now, 0) * 1000 // MHZ + 1
        self.last = self(f"step {ns} ns" if ns < 1e9 else f"step {ns // 1000000} ms", "expr /0 sim_ticks", "expr /0 PC", *then)
        self.now, self.pc = self.last[:2]

    def boot(self):
        """Up to the main loop, then the length of a microsecond of TIM4, in cycles."""
        self.run(2000 * MHZ, "set memory rom 0x5255 0", "set memory rom 0x5254 1", f"break {TICK}")
        ticks = []
        while len(ticks) < 5:
            self.run(self.now + 1000 * MHZ)
            ticks.append(self.now)
        self(f"clear {TICK}")
        self.us = (ticks[4] - ticks[0]) / 4 / 256
        assert .93 < self.us / MHZ < 1.01, "TIM4 does not count microseconds"
        self.t0 = self.now

    def play(self, *run):
        """`test_car play`; yields at each moment when an order must be seen to be followed. One message a word."""
        run = subprocess.run([B / "test_car", "play", *map(str, run)], stdout=subprocess.PIPE, text=True, check=True)
        todo, then = [], 0
        for line in [*run.stdout.splitlines(), "1e9 ="]:
            at, what, *order = line.split()
            at = self.t0 + int(float(at) * self.us)
            if todo and (what == "=" or at - then > 2000 * MHZ):
                self.run(first, *todo, "expr /0 sim_ticks")
                self.now = self.last[-1]
                todo = []
            if what == "=" and order:
                self.run(at)
                yield order
            elif what != "=":
                pin = 4 * int(what)
                if todo:
                    todo.append(f"step {(at - then) * 1000 // MHZ} ns")
                else:
                    first = at
                todo += [f"expr pa_pin={pin}", "expr rom[0x5257]=1"]
                then = at


def watchdog():
    c = Chip(5, 1, 128)
    c("break rom w 0x50e0")
    writes = []
    while len(writes) < 3:
        c.run(c.now + 1000)
        writes.append((*c.get(0x50E0), c.now))
    assert [w[0] for w in writes] == [0xCC, 0x55, 0xAA] and writes[0][1] < 20 and c.get(0x50E1) == [4], writes
    c("delete 1")
    c.run(3000 * MHZ, "break rom w 0x50e0")
    end = c.now + 1000 * MHZ
    c.run(end)
    assert c.now < end, "fed at each tick"
    c("set memory rom 0x5340 0")                # TIM4 stops: an order would never grow old
    c.run(c.now + 1000 * MHZ)                   # the tick that was waiting
    end = c.now + 5000 * MHZ
    c.run(end)
    assert c.now >= end, "fed without a tick"
    print(f"watchdog: on {writes[0][1]} cycles after reset, fed by the clock's ticks only")


def orders():
    """Every car on a slow, an exact and a fast clock: the timers' registers against the contract."""
    seen, worst = set(), 0
    for number in range(5, 9):
        for off in (-5, 0, 5):
            c = Chip(number, 1, 0)
            c.boot()
            for g, ta, period in c.play(number, off, 60):
                motor, brake, blink, half = c.get16(0x5311, 0x5315, 0x5262, 0x5269)
                assert abs(motor - 1024 * int(g) / 15) < 1 and brake == (0 if int(g) else 1024), (number, off, g, motor, brake)
                assert c.get(0x525D) == [1] and half == (blink + 1) // 2
                error = (blink + 1) / MHZ / (1 + off / 100) / float(period) - 1
                assert abs(error) < .002, (number, off, ta, blink)
                worst = max(worst, abs(error))
                seen.add((number, off, ta))
    assert len(seen) == 24
    print(f"orders: 4 cars, 3 clocks, both lights; blink {100 * worst:.2f} % off at worst")


def times():
    """Cycles of each interrupt and of each pass of the loop, and what the passes write to the two big transistors."""
    c = Chip(7, 1, 128)
    c.boot()
    edge, tick, loop, passes = [], [], [], []

    def between(first, last):
        return f"tbreak {first}", "step 1 ms", "expr /0 sim_ticks", f"tbreak {last}", "step 1 ms", "expr /0 sim_ticks"

    run = subprocess.run([B / "test_car", "play", "7", "0", "22"], stdout=subprocess.PIPE, text=True, check=True).stdout
    lines = [(float(at), int(cut)) for at, cut in (line.split() for line in run.splitlines() if "=" not in line)]
    word, words = [], 0
    for (at, cut), (then, _) in zip(lines, lines[1:] + [(1e9, 0)]):
        word += [f"expr pa_pin={4 * cut}", "expr rom[0x5257]=1", *between(RAIL, RAIL_END)]
        first = at if len(word) == 8 else first
        if then - at < 1000:
            word.append(f"step {int((then - at - 11) * c.us) * 1000 // MHZ} ns")    # the interrupt took some 11 us
            continue
        c.run(c.t0 + int(first * c.us), *word)
        clock = [v for i, v in enumerate(c.last[2:]) if i % 4 > 1]      # each edge prints the pin, the flag, two times
        edge += [b - a for a, b in zip(clock[::2], clock[1::2])]
        c.now, word = clock[-1], []
        if then - at < 3000:                    # a listening dip
            continue
        c.run(c.now + 250 * MHZ)                # the word is handed over 0.4 to 0.7 ms after its last bit
        words += 1
        if words % 4 == 0:
            c.run(c.now, *between(TICK, TICK_END) * 3)
            tick += [b - a for a, b in zip(c.last[2::2], c.last[3::2])]
            c.now = c.last[-1]
            continue
        c.run(c.now, *(between(LOOP, WFI) + tuple(f"expr /0 rom[{a}]" for a in (0x5311, 0x5312, 0x5315, 0x5316))) * 60)
        for i in range(2, 362, 6):
            t0, t1, m1, m0, b1, b0 = c.last[i:i + 6]
            loop.append(t1 - t0)
            passes.append((t1, m1 << 8 | m0, b1 << 8 | b0))
        c.now = c.last[-5]
    on = [None, None]                           # when each was last on
    for now, *two in passes:
        assert not (two[0] and two[1])
        for me in (0, 1):
            if two[me]:
                assert on[1 - me] is None or now - on[1 - me] > 500 * c.us, "dead time"
                on[me] = now
    assert all(on)
    print(f"cycles, entry and return included: edge {max(edge) + 20}, tick {max(tick) + 20}; the loop {max(loop)} at worst with "
          f"what interrupts it, {sorted(loop)[len(loop) // 2]} most often; a half bit is {50 * MHZ}")


def numbering():
    """A blank chip is told 'you are car 7': kept in its EEPROM, with the mode and the trim, once it has stood still."""
    c = Chip()
    c.boot()
    for _ in c.play(0, 0, 100):
        pass
    assert c.get(0x4000) == [0]
    c.run(c.now + 3_300_000 * MHZ)
    kept = c.get(*range(0x4000, 0x400C))
    assert kept[0] == 7 and kept[4] == 1 and abs(kept[8] - 128) < 3 and all(kept[i] ^ kept[i + 1] == 255 for i in (0, 4, 8)), kept
    print(f"numbering: number, mode and trim in the EEPROM; stack {c.stack()} bytes")


if __name__ == "__main__":
    for test in (watchdog, times, orders, numbering):
        test()
