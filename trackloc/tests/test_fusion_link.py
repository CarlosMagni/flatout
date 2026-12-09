import time
"""--fusion-url: the camera's positions go to the fusion add-on, not to RaceLab."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from trackloc.link_racelab import RaceLabLink


class _Client:
    def __init__(self):
        self.sent = []

    def set_track(self, g):
        self.sent.append(("track", g))

    def send_positions(self, cars):
        self.sent.append(("positions", cars))


def test_positions_go_to_the_fusion_add_on():
    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        link = RaceLabLink(fusion_url=f"http://127.0.0.1:{srv.server_port}/camera")
        link.client = _Client()
        link.set_track({"points": []})
        t_frame = time.monotonic() - 0.08  # a frame captured 80 ms ago
        link.publish(0.0, [{"slot": 0, "s": 0.5, "lane": 1, "t": t_frame, "cu_ts": 7000}])
        # the frame time travels with every position (host monotonic seconds, and the CU clock when synchronised),
        # and its age when sent, which the fusion add-on uses to place the fix in time
        assert got[0]["cars"] == [{"slot": 0, "s": 0.5, "lane": 1, "t": t_frame, "cu_ts": 7000}] and got[0]["t"] == t_frame
        assert 80 <= got[0]["age_ms"] < 1000
        assert link.client.sent == []  # RaceLab keeps its own map and gets the fused positions only
        plain = RaceLabLink()
        plain.client = _Client()
        plain.publish(0.0, [{"slot": 0, "s": 0.1, "lane": 0, "t": 3.0}])
        assert plain.client.sent == [("positions", [{"slot": 0, "s": 0.1, "lane": 0}])]  # RaceLab only knows its own fields
    finally:
        srv.shutdown()
