"""Update an ESP32 node's firmware over the radio, through the hub, without RaceLab (firmware/esp32/README.md).

    python tools/espnow_ota.py --list                    the nodes the hub hears, with their version
    python tools/espnow_ota.py --node 1 firmware.bin     update node 1
    python tools/espnow_ota.py --node 1 --set-id 3       renumber a car (kept in the car, no reflash)
    python tools/espnow_ota.py --node 1 --tx-power 15    its radio power in dBm (kept in it too)
    python tools/espnow_ota.py --node 1 --restart        restart it (its hello then says rst=S and one boot more)

The protocol is RaceLab's (racelab/src/racelab/radio/ota.py). While RaceLab runs, it holds the hub's port:
use its Devices panel or the ops radio.devices / radio.update / radio.set instead.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "racelab" / "src"))  # a checkout without the venv
from racelab.radio.ota import ESPRESSIF_VID, Hub, OtaError, restart, set_id, set_tx, update  # noqa: E402

RACELAB = "http://127.0.0.1:8130"


def _racelab_holds_hub() -> str | None:
    """The port RaceLab reads the hub on, if it runs and found one."""
    try:
        with urllib.request.urlopen(f"{RACELAB}/api/state", timeout=3) as r:
            hub = (json.load(r).get("radio") or {}).get("hub")
    except (OSError, ValueError):
        return None
    return hub and hub.get("port")


def _default_port() -> str:
    from serial.tools import list_ports

    ports = [p.device for p in list_ports.comports() if p.vid == ESPRESSIF_VID]
    if len(ports) != 1:
        raise SystemExit(f"give --port (Espressif ports found: {ports or 'none'})")
    return ports[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tools/espnow_ota.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("image", nargs="?", help="firmware.bin to send")
    ap.add_argument("--port", help="the hub's serial port (default: the only Espressif one)")
    ap.add_argument("--node", type=int, help="target node: 0 = the CU, 1..8 = the cars")
    ap.add_argument("--list", action="store_true", help="list the nodes the hub hears")
    ap.add_argument("--set-id", type=int, metavar="N", help="renumber the node (1..8)")
    ap.add_argument("--tx-power", type=float, metavar="DBM", help="radio power of the node, 2..21 dBm")
    ap.add_argument("--restart", action="store_true", help="restart the node")
    a = ap.parse_args(argv)
    held = _racelab_holds_hub()
    if held:
        raise SystemExit(f"RaceLab reads the hub ({held}): use its Devices panel (top bar) or the ops "
                         "radio.update / radio.set, or quit RaceLab first")
    hub = Hub(a.port or _default_port())
    try:
        if a.list or (a.node is None):
            time.sleep(2.5)  # one hello period
            for nid, (mac, info) in sorted(hub.nodes().items()):
                seen = int(info.get("seen", 0)) / 1000
                print(f"node {nid}  {mac}  {'online' if seen < 5 else f'last seen {seen:.0f} s ago'}  "
                      f"built {info.get('built', '?')}  elf {info.get('elf', '?')}  {info.get('part', '?')} "
                      f"{info.get('state', '?')}  tx {info.get('tx', '?')} dBm  boot {info.get('rst', '?')}")
            return 0
        if a.restart:
            restart(hub, a.node)
            print(f"node {a.node} restarts")
        if a.tx_power is not None:
            set_tx(hub, a.node, a.tx_power)
            print(f"node {a.node}: radio power {a.tx_power} dBm")
        if a.set_id is not None:
            set_id(hub, a.node, a.set_id)
            print(f"node {a.node} is now node {a.set_id}")
        if a.image:
            image = open(a.image, "rb").read()
            t0 = time.monotonic()

            def progress(done: int, total: int) -> None:
                print(f"\r{done * 100 // total:3d} %  {done}/{total} bytes", end="", flush=True)

            info = update(hub, a.node, image, progress)
            print(f"\nnode {a.node} runs the new firmware ({info.get('elf')}, {info.get('part')}), "
                  f"{time.monotonic() - t0:.0f} s")
    except OtaError as e:
        print(f"\nerror: {e}", file=sys.stderr)
        return 1
    finally:
        hub.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
