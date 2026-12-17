"""python -m imu_fusion [--serial PORT | --ble | --replay FILE] [--racelab URL]   (see README.md)

With RaceLab and none of --serial / --ble / --replay, the IMU lines come from RaceLab, which owns the receiver's
port (its radio network: the Devices panel)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging

from aiohttp import web

from . import params as params_mod
from .hub import Hub
from .link import Connector
from .inputs import ImuSource
from .sources import BleSource, RaceLabSource, ReplaySource, SerialSource
from .web import make_app

log = logging.getLogger("imu_fusion")


async def main(args: argparse.Namespace) -> None:
    hub = Hub(params_mod.load())
    source = (SerialSource(args.serial, record=args.record) if args.serial else BleSource() if args.ble
              else ReplaySource(args.replay, args.speed) if args.replay else None)
    lines = None
    if source is None and args.racelab:
        source = lines = RaceLabSource()
    ui_url = f"http://127.0.0.1:{args.port}/"
    conn = Connector(hub, args.racelab, ui_url, args.token, lines=lines) if args.racelab else None
    runner = web.AppRunner(make_app(hub, conn, source))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", args.port).start()
    log.info("page: %s  (%s)", ui_url, "IMU through RaceLab" if lines else "IMU source" if source
             else "no IMU: crossings + speed model")
    if source:
        hub.add(ImuSource(hub, source))  # starts pumping the receiver's samples into the hub
    tasks = [asyncio.create_task(conn.run())] if conn else []
    try:
        await asyncio.Event().wait()
    finally:
        hub.stop()
        for t in tasks:
            t.cancel()
        await runner.cleanup()


def cli() -> None:
    ap = argparse.ArgumentParser(prog="python -m imu_fusion", description=__doc__)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--serial", metavar="PORT", help="the receiver's USB serial port, e.g. /dev/cu.usbmodem1101")
    src.add_argument("--ble", action="store_true", help="IMU nodes over Bluetooth (racelab-imu-<id>)")
    src.add_argument("--replay", metavar="FILE", help="a file written by --record")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed (0 = as fast as possible)")
    ap.add_argument("--record", metavar="FILE", help="with --serial: also write the lines to FILE")
    ap.add_argument("--racelab", default="http://127.0.0.1:8130", help="RaceLab address ('' = none)")
    ap.add_argument("--token", default=None, help="RaceLab API token, if set")
    ap.add_argument("--port", type=int, default=8140, help="this add-on's page (127.0.0.1 only)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main(args))


if __name__ == "__main__":
    cli()
