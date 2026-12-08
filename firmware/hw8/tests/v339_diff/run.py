#!/usr/bin/env python3
"""Play a scenario on the stock V339 CU firmware in simavr and record what it does.

    python3 firmware/hw8/tests/v339_diff/run.py                  # every scenario -> v339/<name>.jsonl
    python3 firmware/hw8/tests/v339_diff/run.py idle start_sequence [-o DIR]

The emulator is firmware/emu (Docker image built from its Dockerfile, as emu.py does); the C glue
diff_emu.c includes cu_emu.c and adds the raw pin recorders. Time 0 = reset.

Scenario (scenarios/<name>.json), logical names only, so a port runner can play the same file:
    {"what": "...", "until_ms": 2000, "inputs": [
        {"at_ms": 1000, "uart": "\\"0$"},                    host bytes, 19200 8N1, back to back
        {"at_ms": 1000, "every_ms": 100, "until_ms": 1900, "uart": "\\"?$"},   any input can repeat
        {"at_ms": 1000, "key": "START", "hold_ms": 150},    PACE START SPEED BRAKE FUEL CODE
        {"at_ms": 1000, "throttle": [0, 8]},                wired controller 0..3, level 0..15
        {"at_ms": 1000, "lane": [0, true]},                 its lane button held / released
        {"at_ms": 1000, "lap": "A", "car": 1, "pass_ms": 10}]}   car's IR code over lane A or B:
                                                            square wave, period 64 us x (car + 1)
Recording (JSON lines, t = us since reset, exact to 1/8 us), sorted by t:
    {"scenario", "what", "firmware", "sha256", "emulator"}     header
    {"t","in":{...}}                  an input, as the scenario gave it (key: "held" true/false)
    {"t","rx":"c"}                    host byte, when the CU's receiver has it (end of stop bit)
    {"t","tx":"c"}                    CU byte, when the firmware writes it to UDR (start bit)
    {"t","rail":l,"dt":[...]}         rail data pin PD4: an edge to level l at t, then one edge per
                                      dt (us, levels alternate); a new line after 1 ms without edges
    {"t","lamp":"L1".."L5","v":0|1}   start lamps (PA4 PA5 PC7 PC2 PC3); all 0 at reset
    {"t","start_pulse":0|1}           PD5
    {"t","beep_hz":f,"ms":d,"tccr2":"0x7b"}   speaker PD7: one note (frequency measured on the pin)
    {"t","end":true}
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path[:0] = [str(ROOT / "firmware" / "emu"), str(ROOT / "carreralib" / "src")]
import emu  # noqa: E402  (docker_tag, unavailable, adc_mv, IMAGE)

KEYS = {"PACE": 0, "START": 1, "SPEED": 4, "BRAKE": 5, "FUEL": 6, "CODE": 7}   # hal.h BTN_* bits
PINS = {"A4": ("lamp", "L1"), "A5": ("lamp", "L2"), "C7": ("lamp", "L3"), "C2": ("lamp", "L4"),
        "C3": ("lamp", "L5"), "D5": ("start_pulse", None)}
BURST_US = 1000   # a rail line ends after 1 ms without an edge


def expand(scenario):
    """[(t_us, glue command or None, input echo)] in time order."""
    out = []
    for inp in scenario["inputs"]:
        ev = {k: v for k, v in inp.items() if k not in ("at_ms", "every_ms", "until_ms")}
        t, step = inp["at_ms"], inp.get("every_ms")
        while True:
            out.append((t * 1000, ev))
            if not step or t + step > inp.get("until_ms", t):
                break
            t += step
    out.sort(key=lambda e: e[0])
    cmds, keys = [], 0
    for t, ev in out:   # key releases join the timeline, then the held mask is computed in order
        if "key" in ev:
            cmds.append((t, ev["key"], True))
            cmds.append((t + ev.get("hold_ms", 150) * 1000, ev["key"], False))
        else:
            cmds.append((t, ev, None))
    cmds.sort(key=lambda c: c[0])
    res = []
    for t, ev, held in cmds:
        if held is not None:
            keys = keys | 1 << KEYS[ev] if held else keys & ~(1 << KEYS[ev])
            res.append((t, "keys %d" % keys, {"key": ev, "held": held}))
        elif "uart" in ev:
            res.append((t, "send " + ev["uart"].encode("latin-1").hex(), ev))
        elif "throttle" in ev:
            slot, level = ev["throttle"]
            res.append((t, "adc %d %d" % (slot, emu.adc_mv(level)), ev))
        elif "lane" in ev:
            slot, held = ev["lane"]
            res.append((t, "pin B%d %d" % (4 + slot, 0 if held else 1), ev))
        elif "lap" in ev:
            period = 64 * (ev["car"] + 1)
            pin = {"A": "D6", "B": "D3"}[ev["lap"]]
            res.append((t, "lap %s %d %d %d" % (pin, period, period // 2,
                                                ev.get("pass_ms", 10) * 1000 // period), ev))
        else:
            raise ValueError("unknown input %r" % ev)
    return res


def num(x):
    x = round(x, 3)
    return int(x) if x == int(x) else x


class Recorder:
    def __init__(self):
        self.lines, self.burst, self.note, self.spk = [], None, None, []

    def add(self, m):
        t = m["t"]
        if "rail" in m:
            if self.burst and t - self.burst[-1][0] > BURST_US:
                self.flush_rail()
            self.burst = (self.burst or []) + [(t, m["rail"])]
        elif "tx" in m or "rx" in m:
            k = "tx" if "tx" in m else "rx"
            self.lines.append({"t": t, k: chr(m[k])})
        elif "pin" in m:
            kind, name = PINS[m["pin"]]
            self.lines.append({"t": t, "lamp": name, "v": m["v"]} if name else {"t": t, kind: m["v"]})
        elif "spk" in m:
            self.spk.append(t)
        elif "tccr2" in m:
            self.close_note(t)
            if m["tccr2"] & 0x30:
                self.note = (t, m["tccr2"])
        else:
            self.lines.append(m)

    def flush_rail(self):
        b = self.burst
        self.lines.append({"t": b[0][0], "rail": b[0][1],
                           "dt": [num(b[i + 1][0] - b[i][0]) for i in range(len(b) - 1)]})
        self.burst = None

    def close_note(self, t):
        if self.note:
            t0, mode = self.note
            e = [x for x in self.spk if t0 <= x <= t]
            hz = (len(e) - 1) / 2 / (e[-1] - e[0]) * 1e6 if len(e) > 2 else 0
            self.lines.append({"t": t0, "beep_hz": round(hz, 1), "ms": num((t - t0) / 1000),
                               "tccr2": "0x%02x" % mode})
        self.note, self.spk = None, []

    def finish(self, t):
        if self.burst:
            self.flush_rail()
        self.close_note(t)
        self.lines.append({"t": t, "end": True})
        self.lines.sort(key=lambda m: m["t"])
        return self.lines


def record(scenario, name, image=emu.IMAGE):
    reason = emu.unavailable(image)
    if reason:
        raise SystemExit("emulator unavailable: " + reason)
    tag = emu.docker_tag()
    if subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode:
        subprocess.run(["docker", "build", "-q", "-t", tag, str(emu.HERE)], check=True, stdout=subprocess.DEVNULL)
    image = Path(image).resolve()
    build = ("gcc -O2 -w -o /tmp/diff_emu /diff/diff_emu.c -I/emu -I/src/simavr/simavr/sim -I/src/simavr/simavr"
             " /src/simavr/simavr/obj-*/libsimavr.a -lelf -lm && exec /tmp/diff_emu /fw/" + image.name)
    proc = subprocess.Popen(
        ["docker", "run", "--rm", "-i", "-v", "%s:/emu:ro" % emu.HERE, "-v", "%s:/diff:ro" % HERE,
         "-v", "%s:/fw:ro" % image.parent, "--entrypoint", "sh", tag, "-c", build],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    rec, now = Recorder(), 0.0

    def run_to(t_us):
        nonlocal now
        if t_us <= now:
            return
        proc.stdin.write("run %.3f\n" % (t_us - now))
        proc.stdin.flush()
        for line in proc.stdout:
            m = json.loads(line)
            if "sync" in m:
                now = m["sync"]
                return
            if "crash" in m or "error" in m:
                raise RuntimeError("%s at %.0f us" % (m, now))
            rec.add(m)
        raise RuntimeError("diff_emu exited (%s)" % proc.wait())

    for t, cmd, echo in expand(scenario):
        run_to(t)
        rec.lines.append({"t": num(now), "in": echo})
        proc.stdin.write(cmd + "\n")
    run_to(scenario["until_ms"] * 1000)
    proc.stdin.write("quit\n")
    proc.stdin.close()
    proc.wait(30)
    head = {"scenario": name, "what": scenario.get("what", ""), "firmware": image.name,
            "sha256": hashlib.sha256(image.read_bytes()).hexdigest()[:16], "emulator": tag}
    return [head] + rec.finish(num(now))


def main(argv):
    out_dir = HERE / "v339"
    if "-o" in argv:
        i = argv.index("-o")
        out_dir = Path(argv[i + 1])
        del argv[i:i + 2]
    names = argv or sorted(p.stem for p in (HERE / "scenarios").glob("*.json"))
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        scenario = json.loads((HERE / "scenarios" / (name + ".json")).read_text())
        lines = record(scenario, name)
        path = out_dir / (name + ".jsonl")
        path.write_text("".join(json.dumps(m, separators=(",", ":")) + "\n" for m in lines))
        print("%-20s %6d lines  %4d KB  %s" % (name, len(lines), path.stat().st_size // 1024, path))


if __name__ == "__main__":
    main(sys.argv[1:])
