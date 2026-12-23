"""Does the radio measure the channel (CSI) of our packets at the cars' rate, and what would 6 Mbit/s cost? Five minutes, no car touched.

The spare board runs the bench image (`pio run -e node_bench`: a car's packets, 5 s at 1 Mbit/s as node 7, 5 s at 6 Mbit/s as node 8,
and so on: same place, same power, seconds apart). A receiver listens on USB, RaceLab closed:

    python bench_rates.py /dev/cu.usbmodemXXX [minutes, 5]
    python bench_rates.py lines.txt        lines kept from a run (it writes them to bench_rates.txt)
    python bench_rates.py --check          its own arithmetic
"""

import statistics
import sys
import time
from pathlib import Path

RATES = {7: ("1 Mbit/s", 0), 8: ("6 Mbit/s", 11)}  # node -> its name, the radio's code


class Tally:
    def __init__(self):
        self.q = {n: [] for n in RATES}  # per second: (packets heard, packets missed)
        self.dbm = {n: [] for n in RATES}
        self.codes = {n: [] for n in RATES}  # the rate of each packet, as the receiver saw it
        self.csi = {n: 0 for n in RATES}
        self.asked = None  # what the receiver answered to P,1

    def line(self, text):
        f = text.strip().split(",")
        try:
            if text.startswith("#channel measure"):
                self.asked = text.strip()[1:]
            elif f[0] == "Q" and int(f[1]) in RATES:  # a sample brought by a later packet is a packet missed too
                self.q[int(f[1])].append((int(f[2]), int(f[3]) + int(f[4])))
            elif f[0] == "R" and int(f[1]) in RATES:
                self.dbm[int(f[1])].append(int(f[3]))
                if len(f) > 4:
                    self.codes[int(f[1])].append(int(f[4]))
            elif f[0] == "P":  # one board, two numbers: the rate tells which
                for n, (_, code) in RATES.items():
                    self.csi[n] += int(f[4]) == code and any(bytes.fromhex(f[5]))
        except (ValueError, IndexError):
            pass  # a line cut at the start

    def loss(self, n):
        """(% missed, its margin at 95 %), from one second to the next."""
        heard, missed = (sum(x) for x in zip(*self.q[n])) if self.q[n] else (0, 0)
        if heard + missed == 0:
            return None
        p = missed / (heard + missed)
        k = len(self.q[n])
        spread = sum((m - p * (h + m)) ** 2 for h, m in self.q[n]) ** 0.5 / (heard + missed) * (k / max(k - 1, 1)) ** 0.5
        return 100 * p, 196 * spread

    def report(self):
        out = [f"receiver: {self.asked or 'no answer to P,1 (is it the new firmware?)'}"]
        for n, (name, code) in RATES.items():
            loss = self.loss(n)
            if loss is None:
                out.append(f"{name}: nothing heard")
                continue
            other = [c for c in self.codes[n] if c != code]  # (a packet still waiting when the rate changes: one now and then)
            sent_so = f" (WRONG RATE on the air: codes {sorted(set(other))})" if len(other) > 0.05 * len(self.codes[n]) else ""
            dbm = f"{statistics.median(self.dbm[n]):.0f} dBm" if self.dbm[n] else "signal not known"
            out.append(f"{name}: {sum(h for h, _ in self.q[n])} packets heard, {loss[0]:.2f} % missed (+-{loss[1]:.2f}), {dbm}, "
                       f"channel measured {self.csi[n]} times{sent_so}")
        a, b = self.loss(7), self.loss(8)
        if a and b:
            yes = {n: "YES" if self.csi[n] > 20 else "NO" for n in RATES}
            out.append(f"-> channel at the cars' rate: {yes[7]}; at 6 Mbit/s: {yes[8]}; 6 Mbit/s misses {b[0] - a[0]:+.2f} % of the packets "
                       f"(+-{(a[1] ** 2 + b[1] ** 2) ** 0.5:.2f})")
        return "\n".join(out)


def check():
    t = Tally()
    for x in ["#channel measure on", "Q,7,90,8,2,-60", "Q,7,100,0,0,-60", "Q,8,95,5,0,-61", "Q,8,100,0,0,-61", "Q,1,50,50,0,-61", "cut,"]:
        t.line(x)
    for i in range(30):
        t.line(f"R,7,{i},-60,0")
        t.line(f"R,8,{i},-62,11")
        t.line(f"P,7,{i},-62,11,00000000{'0a' * 124}")
    assert t.loss(7)[0] == 5 and t.loss(8)[0] == 2.5 and t.csi == {7: 0, 8: 30}
    assert "cars' rate: NO; at 6 Mbit/s: YES; 6 Mbit/s misses -2.50 %" in t.report() and "WRONG" not in t.report()
    t.line("R,8,31,-62,0")
    assert "WRONG" not in t.report()
    for i in range(10):
        t.line("R,8,31,-62,0")
    assert "WRONG RATE on the air: codes [0]" in t.report() and "nothing heard" in Tally().report()
    print("ok")


def main():
    if sys.argv[1:] == ["--check"]:
        return check()
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    t = Tally()
    if Path(sys.argv[1]).is_file():
        for x in Path(sys.argv[1]).read_text().splitlines():
            t.line(x)
        return print(t.report())
    import serial  # RaceLab's own Python has it

    minutes = float(sys.argv[2]) if len(sys.argv) > 2 else 5
    with serial.Serial(sys.argv[1], 921600, timeout=0.1, exclusive=True) as port, open("bench_rates.txt", "w") as kept:
        port.write(b"P,1\n")
        end, told, buf = time.monotonic() + 60 * minutes, time.monotonic(), b""
        try:
            while time.monotonic() < end:
                *lines, buf = (buf + port.read(port.in_waiting or 1)).split(b"\n")
                for raw in lines:
                    text = raw.decode(errors="replace")
                    t.line(text)
                    kept.write(text + "\n")
                if time.monotonic() - told > 20:
                    told = time.monotonic()
                    print(t.report(), f"\n({end - told:.0f} s to go)\n", flush=True)
        except KeyboardInterrupt:
            pass
        port.write(b"P,0\n")
    print(t.report())


if __name__ == "__main__":
    main()
