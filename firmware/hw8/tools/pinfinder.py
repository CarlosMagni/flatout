#!/usr/bin/env python3
"""pinfinder.py - affiche en direct ce que voit le firmware pin finder (pinfinder/README.md).

Lance OpenOCD (ST-Link ou Pico), lit par SWD la structure en RAM à 0x20000000 pendant que la CU
tourne, et imprime chaque changement de broche ("PB4 -> 0 (12.345 s)") et chaque valeur ADC qui
bouge ("ADC PA4 = 1234"). Lecture seule : les seules commandes envoyées sont read_memory, et
"reset run" avec --reset. Le gestionnaire examine-end de target/stm32g0x.cfg (deux écritures dans
les registres de debug DBGMCU) est remplacé par un no-op. Refuse de continuer si le magic du pin
finder n'est pas là.

    python3 tools/pinfinder.py                 ST-Link
    python3 tools/pinfinder.py --probe pico    Pico debugprobe (CMSIS-DAP)
    python3 tools/pinfinder.py --selftest      sans carte
"""
import argparse
import socket
import subprocess
import sys
import tempfile
import time

BASE = 0x20000000
MAGIC, VERSION = 0x50494E46, 1
# word offsets, checked by _Static_assert in pinfinder/pinfinder.h
MAGIC_W, VERSION_W, SIZE_W, RING_LEN_W, HEARTBEAT_W, MS_W, WRITE_W, FLAGS_W = range(8)
MON_W, PULLUP_W, IDR_W, ADC_COUNT_W, ADC_W, RING_W = 8, 13, 18, 23, 24, 40
ADC_MAX, ADC_NONE = 16, 0xFFFF
PORTS = "ABCDF"
VREF = 3.3                                   # VDDA = VREF+ = 3.3 V (IC2)


def pin_name(letter_code, n):
    return f"P{chr(letter_code)}{n}"


def mask_names(masks):
    return [f"P{PORTS[p]}{n}" for p in range(len(PORTS)) for n in range(16) if masks[p] >> n & 1]


class Watcher:
    """Successive reads of the structure -> lines of text. read(addr, n) returns n 32-bit words."""

    def __init__(self, read, out=print, adc_step=50, burst=20, ignore=()):
        self.read, self.out, self.adc_step, self.burst = read, out, adc_step, burst
        self.ignore = {name.upper() for name in ignore}
        self.adc_last, self.counts, self.sec = {}, {}, None
        self.hb = self.hb_time = None
        self.stalled = self.gone = False

    def start(self):
        w = self.read(BASE, RING_W)
        if w[MAGIC_W] != MAGIC or w[VERSION_W] != VERSION:
            raise SystemExit(f"La carte ne fait pas tourner le pin finder v{VERSION} (magic {w[MAGIC_W]:#010x}, "
                             f"version {w[VERSION_W]}). Arrêt, rien n'a été écrit.")
        self.ring_len = w[RING_LEN_W]
        self.words = RING_W + 2 * self.ring_len
        if not 0 < self.ring_len <= 1024 or w[SIZE_W] != 4 * self.words:
            raise SystemExit(f"Structure de taille inattendue ({w[SIZE_W]} octets) : firmware et script pas "
                             "de la même version. Arrêt.")
        self.next = w[WRITE_W]
        mon, idr = w[MON_W:MON_W + 5], w[IDR_W:IDR_W + 5]
        adc = [pin_name(v >> 16 & 0xFF, v >> 24) for v in w[ADC_W:ADC_W + min(w[ADC_COUNT_W], ADC_MAX)]]
        high = [mon[p] & idr[p] for p in range(5)]
        low = [mon[p] & ~idr[p] for p in range(5)]
        o = self.out
        o(f"Pin finder v{VERSION} en marche depuis {w[MS_W] / 1000:.1f} s (battement {w[HEARTBEAT_W]}).")
        o(f"Entrées numériques : {len(mask_names(mon))} ; tirages internes : "
          f"{' '.join(mask_names(w[PULLUP_W:PULLUP_W + 5])) or 'aucun'}")
        o(f"ADC ({len(adc)}) : {' '.join(adc) or 'aucun'}   UART PA2 : {'oui' if w[FLAGS_W] & 1 else 'non'}")
        o(f"Au repos à 1 : {' '.join(mask_names(high)) or '-'}")
        o(f"Au repos à 0 : {' '.join(mask_names(low)) or '-'}")
        o("Appuie, bouge, branche : chaque changement s'affiche. Ctrl-C pour arrêter.")

    def poll(self, now):
        w = self.read(BASE, self.words)
        if w[MAGIC_W] != MAGIC:
            if not self.gone:
                self.out("!! structure absente : la carte redémarre, est coupée, ou un autre firmware tourne")
            self.gone = True
            return
        L, wi = self.ring_len, w[WRITE_W]
        if self.gone:                        # only main() clears the magic: a restart, ring from 0
            self.gone = False
            self.next = 0
            self.out("-- la carte a redémarré --")
        if wi < self.next:
            self.out("-- la carte a redémarré --")
            self.next = 0
        lost = max(0, wi - self.next - L)
        first = self.next + lost
        entries = [(i, w[RING_W + 2 * (i % L)], w[RING_W + 2 * (i % L) + 1]) for i in range(first, wi)]
        if entries:
            wi2 = self.read(BASE + 4 * WRITE_W, 1)[0]   # entries overwritten during the read: drop them
            kept = [e for e in entries if e[0] >= wi2 - L]
            lost += len(entries) - len(kept)
            entries = kept
        if lost:
            self.out(f"!! {lost} changements perdus (trop nombreux entre deux lectures)")
        for _, ms, what in entries:
            self._event(ms, what)
        self.next = wi
        for v in w[ADC_W:ADC_W + min(w[ADC_COUNT_W], ADC_MAX)]:
            value, name = v & 0xFFFF, pin_name(v >> 16 & 0xFF, v >> 24)
            if value == ADC_NONE or name in self.ignore:
                continue
            last = self.adc_last.get(name)
            if last is None or abs(value - last) > self.adc_step:
                self.adc_last[name] = value
                self.out(f"ADC {name} = {value} (~{value * VREF / 4095:.2f} V)")
        self._window(w[MS_W])
        if w[HEARTBEAT_W] != self.hb:
            if self.stalled:
                self.out("-- battement reparti --")
            self.hb, self.hb_time, self.stalled = w[HEARTBEAT_W], now, False
        elif now - self.hb_time > 1 and not self.stalled:
            self.stalled = True
            self.out("!! battement figé depuis 1 s : le firmware ne tourne plus ?")

    def _event(self, ms, what):
        name, level = pin_name(what & 0xFF, what >> 8 & 0xFF), what >> 16 & 1
        if name in self.ignore:
            return
        self._window(ms)
        n = self.counts[name] = self.counts.get(name, 0) + 1
        if n <= self.burst:
            self.out(f"{name} -> {level} ({ms / 1000:.3f} s)")

    def _window(self, ms):                   # at most `burst` lines per pin and per second
        if ms // 1000 == self.sec:
            return
        for name, n in sorted(self.counts.items()):
            if n > self.burst:
                self.out(f"{name} : encore {n - self.burst} changements dans la même seconde "
                         "(signal rapide ou broche en l'air)")
        self.counts, self.sec = {}, ms // 1000


def check_command(line):
    """The only commands that reach the chip: 32-bit memory reads, and 'reset run' on request."""
    words = line.split()
    if line == "reset run":
        return line
    if len(words) == 4 and words[0] == "read_memory" and words[2] == "32":
        int(words[1], 0), int(words[3], 0)   # numbers only: nothing for Tcl to substitute
        return line
    raise ValueError(f"commande refusée (lecture seule) : {line}")


class Ocd:
    """OpenOCD as a subprocess, driven over its Tcl RPC port (commands and replies end with 0x1a)."""

    def __init__(self, probe, speed, port):
        iface = "interface/cmsis-dap.cfg" if probe == "pico" else "interface/stlink.cfg"
        try:                                 # a server already there would answer in our place
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            raise SystemExit(f"Le port {port} est déjà pris (un autre OpenOCD ?). Ferme-le ou utilise --port.")
        except OSError:
            pass
        self.log = tempfile.NamedTemporaryFile(prefix="pinfinder-openocd-", suffix=".log", delete=False)
        self.sock = None
        self.proc = subprocess.Popen(
            ["openocd", "-f", iface, "-f", "target/stm32g0x.cfg", "-c", f"adapter speed {speed}",
             "-c", "stm32g0x.cpu configure -event examine-end {echo pinfinder-no-write}",
             "-c", "gdb_port disabled", "-c", "telnet_port disabled", "-c", f"tcl_port {port}", "-c", "init"],
            stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 15
        while self.sock is None:
            if self.proc.poll() is not None:
                self.fail("OpenOCD s'est arrêté.")
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
            except OSError:
                if time.monotonic() > deadline:
                    self.fail("OpenOCD ne répond pas.")
                time.sleep(0.2)

    def fail(self, msg):
        self.close()
        text = open(self.log.name, errors="replace").read()
        print(msg, "Fin du journal OpenOCD :", *text.splitlines()[-12:], sep="\n", file=sys.stderr)
        if "open failed" in text:
            hint = "sonde introuvable : câble USB, ou --probe pico."
        elif "Target voltage: 0." in text or "target voltage may be too low" in text:
            hint = "tension cible basse : VTref du ST-Link sur le 3,3 V de la carte, ou --probe pico."
        else:
            hint = "câblage JP1 (haut SWDIO, milieu GND, bas SWCLK) et alimentation de la CU."
        raise SystemExit(f"Piste : {hint} Journal complet : {self.log.name}")

    def cmd(self, line):
        self.sock.sendall(check_command(line).encode() + b"\x1a")
        data = b""
        while not data.endswith(b"\x1a"):
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("OpenOCD a fermé la connexion")
            data += chunk
        return data[:-1].decode(errors="replace")

    def read(self, addr, n):
        text = self.cmd(f"read_memory {addr:#x} 32 {n}")
        try:
            words = [int(t, 0) for t in text.split()]
        except ValueError:
            words = []
        if len(words) != n:
            raise OSError(f"lecture refusée : {text.strip()[:200]}")
        return words

    def close(self):
        if self.sock:
            self.sock.close()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def selftest():
    mem, pending, lines = {}, [], []

    def read(addr, n):
        if n == 1 and pending:               # the firmware moves on between the two reads of a poll
            pending.pop()()
        return [mem.get(addr + 4 * i, 0) for i in range(n)]

    def put(word, value):
        mem[BASE + 4 * word] = value

    count = [0]
    L = 8

    def event(ms, letter, pin, level):
        i = count[0]
        put(RING_W + 2 * (i % L), ms)
        put(RING_W + 2 * (i % L) + 1, ord(letter) | pin << 8 | level << 16)
        count[0] = i + 1
        put(WRITE_W, count[0])
        put(MS_W, ms)

    def adc(value):
        put(ADC_W, value | ord("A") << 16 | 4 << 24)

    w = Watcher(read, out=lines.append, burst=5)
    try:
        w.start()
        raise AssertionError("no magic accepted")
    except SystemExit as e:
        assert "pin finder" in str(e)
    for word, value in ((MAGIC_W, MAGIC), (VERSION_W, VERSION), (RING_LEN_W, L), (SIZE_W, 4 * (RING_W + 2 * L)),
                        (MON_W + 1, 0x0030), (IDR_W + 1, 0x0010), (PULLUP_W + 3, 0x0003), (ADC_COUNT_W, 1),
                        (HEARTBEAT_W, 5), (MS_W, 10)):
        put(word, value)
    adc(ADC_NONE)
    w.start()
    assert "Au repos à 1 : PB4" in lines and "Au repos à 0 : PB5" in lines, lines
    assert any("tirages internes : PD0 PD1" in s for s in lines) and any("ADC (1) : PA4" in s for s in lines), lines

    lines.clear()
    event(12345, "B", 4, 0)
    adc(1234)
    w.poll(0.0)
    assert lines == ["PB4 -> 0 (12.345 s)", "ADC PA4 = 1234 (~0.99 V)"], lines

    lines.clear()
    adc(1260)                                # within the step: quiet
    w.poll(0.1)
    assert lines == [], lines

    for i in range(3 * L):                   # more than the ring between two reads
        event(13000 + i, "B", 4 + (i & 1), i >> 1 & 1)
    lines.clear()
    w.poll(0.2)
    assert lines[0].startswith(f"!! {2 * L} changements perdus") and len(lines) == 1 + L, lines

    for i in range(L):                       # 4 more written while the poll reads: 4 dropped
        event(14100 + i, "B", 5, i & 1)
    pending.append(lambda: [event(15200 + i, "B", 5, 0) for i in range(4)])
    lines.clear()
    w.poll(0.3)
    assert lines[0].startswith("!! 4 changements perdus") and lines[1:] == [
        f"PB5 -> {i & 1} (14.{100 + i} s)" for i in range(4, L)], lines
    lines.clear()
    w.poll(0.4)
    assert lines == [f"PB5 -> 0 (15.20{i} s)" for i in range(4)], lines

    for i in range(7):                       # burst: 5 lines, then one summary when the second ends
        event(20000 + i, "B", 4, i & 1)
    lines.clear()
    w.poll(0.5)
    assert len(lines) == 5, lines
    put(MS_W, 21000)
    lines.clear()
    w.poll(0.6)
    assert lines == ["PB4 : encore 2 changements dans la même seconde (signal rapide ou broche en l'air)"], lines

    lines.clear()
    w.poll(5.0)                              # heartbeat 5 since 0.0 s
    w.poll(6.0)
    put(HEARTBEAT_W, 6)
    w.poll(6.1)
    assert lines == ["!! battement figé depuis 1 s : le firmware ne tourne plus ?", "-- battement reparti --"], lines

    lines.clear()                            # reset: magic cleared, then a fresh structure
    put(MAGIC_W, 0)
    w.poll(7.0)
    w.poll(7.1)
    put(MAGIC_W, MAGIC)
    count[0] = 0
    put(WRITE_W, 0)
    event(5, "D", 0, 1)
    w.poll(7.2)
    assert lines[:3] == ["!! structure absente : la carte redémarre, est coupée, ou un autre firmware tourne",
                         "-- la carte a redémarré --", "PD0 -> 1 (0.005 s)"], lines

    for bad in ("mww 0x20000000 0", "read_memory 0x20000000 32 [mww 0 0]", "flash erase_sector 0 0 0", "reset init"):
        try:
            check_command(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert check_command("read_memory 0x20000000 32 296") and check_command("reset run")
    print("pinfinder.py self-test OK")


def main():
    ap = argparse.ArgumentParser(description="Pin finder CU hw8 : lecture seule par SWD (pinfinder/README.md).")
    ap.add_argument("--probe", choices=("stlink", "pico"), default="stlink", help="sonde (défaut stlink)")
    ap.add_argument("--speed", type=int, default=1000, help="vitesse SWD en kHz (défaut 1000)")
    ap.add_argument("--port", type=int, default=6666, help="port Tcl d'OpenOCD (défaut 6666)")
    ap.add_argument("--period", type=float, default=0.05, help="secondes entre deux lectures (défaut 0.05)")
    ap.add_argument("--adc-step", type=int, default=50, help="écart ADC à partir duquel on affiche (défaut 50)")
    ap.add_argument("--burst", type=int, default=20, help="lignes max par broche et par seconde (défaut 20)")
    ap.add_argument("--ignore", default="", help="broches à taire, ex. PB15,PA11")
    ap.add_argument("--reset", action="store_true", help="redémarre la carte une fois au début (reset run)")
    ap.add_argument("--selftest", action="store_true", help="teste le script sans carte")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    ocd = Ocd(a.probe, a.speed, a.port)
    try:
        if a.reset:
            ocd.cmd("reset run")
            time.sleep(1.5)                  # boot beep and lamps before the structure appears
        w = Watcher(ocd.read, out=lambda s: print(s, flush=True), adc_step=a.adc_step, burst=a.burst,
                    ignore=[s for s in a.ignore.split(",") if s])
        w.start()
        while True:
            time.sleep(a.period)
            w.poll(time.monotonic())
    except KeyboardInterrupt:
        print("\nArrêt. Rien n'a été écrit dans la carte.")
    except OSError as e:
        print(f"Erreur : {e}. Journal OpenOCD : {ocd.log.name}", file=sys.stderr)
        sys.exit(1)
    finally:
        ocd.close()


if __name__ == "__main__":
    main()
