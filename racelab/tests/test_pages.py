"""What the pages do when nobody knows what the Control Unit has heard, run by node: elements that only keep what they are
given, a fake server, and the real one's `meta` and `state`. The guide that gives a car its number (views/car.js) must never
send a second CODE while the CU may still wait: that makes a car that drives by itself. Nor an ESC too many: it sends the
pace car out. And a page that is connected again (driving.js) holds no car for a pad that is gone."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import racelab

from .test_api import make_config, run, started, stopped

JS = Path(racelab.__file__).parent / "web" / "js"

SCRIPT = r"""
import test from "node:test";
import assert from "node:assert/strict";

const { meta, state } = JSON.parse(process.env.SERVER), kept = {}, sent = [];
const define = (k, value) => Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });
class Node {
  constructor(own = "") { Object.assign(this, { own, kids: [], on: {}, dataset: {}, style: { setProperty() {} }, className: "", isConnected: true, classList: { contains: () => false, toggle() {} } }); }
  get children() { return this.kids; }
  get firstChild() { return this.kids[0]; }
  get textContent() { return this.own + this.kids.map((k) => k.textContent).join(" "); }
  set textContent(v) { Object.assign(this, { own: String(v), kids: [] }); }
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = kids; }
  addEventListener(name, fn) { this.on[name] = fn; }
  querySelector() { return null; }
  setAttribute() {}
  remove() {}
}
const box = new Node(), pads = [];
define("Node", Node);
define("document", { hidden: false, hasFocus: () => true, documentElement: {}, body: box, addEventListener() {}, getElementById: () => box, querySelector: () => null,
  createElement: () => new Node(), createElementNS: () => new Node(), createTextNode: (s) => new Node(s) });
define("navigator", { language: "en", getGamepads: () => pads });
define("localStorage", { getItem: (k) => kept[k] ?? null, setItem: (k, v) => { kept[k] = v; }, removeItem: (k) => { delete kept[k]; } });
define("location", { protocol: "http:", host: "x", search: "", hash: "#/race" });
define("requestAnimationFrame", () => {});
define("addEventListener", () => {});
const later = setTimeout;
define("setTimeout", (fn, ms) => later(fn, ms).unref()); // a toast's end is not waited for

// the server: `answer` says what becomes of a button of the CU, null: nothing yet (then one of `held` says it)
let ws, answer, held = [];
const YES = { ok: true, result: null }, LOST = { ok: false, code: "no_answer", error: "no response from the CU" }, REFUSED = { ok: false, code: "link", error: "the connection to the CU is lost" };
define("WebSocket", class {
  static OPEN = 1;
  readyState = 1;
  constructor() { ws = this; }
  send(text) {
    const m = JSON.parse(text), press = m.op === "cu.press", r = press ? answer(m.button) : { ok: true, result: { t: 1e9 } };
    sent.push(press ? m.button : m);
    const reply = (how) => this.onmessage({ data: JSON.stringify({ type: "reply", id: m.id, ...how }) });
    if (r) queueMicrotask(() => reply(r)); else held.push(reply);
  }
});
const { connect, store } = await import(`${process.env.JS}/store.js`);
const tell = (message) => ws.onmessage({ data: JSON.stringify(message) });
const link = (up) => { state.link.state = up ? "connected" : "lost"; tell({ type: "state", data: state }); };
const hello = (client) => tell({ type: "hello", client, meta, state, log: [] });
const tick = () => new Promise((r) => setImmediate(r));
connect();
hello("ui-a-1");

let pages = 0;
// car 3's sheet with the guide on it, in a page just loaded (or the same `page`)
async function open(page = null) {
  const { Guide } = page ?? await import(`${process.env.JS}/views/car.js?${++pages}`);
  const sheet = { slot: 2, guide: null, pages: new Node(), turn() { this.guide.end(); this.guide = null; } };
  sheet.guide = new Guide(sheet);
  sheet.guide.paint(store.state);
  const buttons = (n = sheet.pages) => [...(n.on.click ? [n] : []), ...n.kids.flatMap((k) => buttons(k))];
  const x = { Guide, sheet, text: () => sheet.pages.textContent, paint: () => sheet.guide.paint(store.state), buttons: () => buttons().map((b) => b.textContent),
    async press(label) { const b = buttons().find((e) => e.textContent.includes(label)); assert.ok(b, `no "${label}" in: ${x.text()}`); b.on.click({ currentTarget: b }); await tick(); } };
  return x;
}
const LOOK = "Look at the Control Unit";
const fresh = () => { for (const k of Object.keys(kept)) delete kept[k]; sent.length = 0; held = []; answer = () => YES; link(true); };
const toCode = async (x) => { await x.press("Done"); await x.press("Start coding"); };

test("CODE once, then ESC once if it is given up before the lane button, and nothing after it", async () => {
  fresh();
  let x = await open();
  await toCode(x);
  await x.press("Cancel");
  assert.deepEqual(sent, ["code", "pace"]);
  x = await open(x);
  assert.ok(!x.text().includes(LOOK));             // ESC arrived: nothing to look at
  await toCode(x);
  await x.press("I pressed it");
  x.sheet.turn();                                  // closed there: the CU waits no more
  assert.deepEqual(sent, ["code", "pace", "code"]);
  assert.ok(!(await open(x)).text().includes(LOOK));
});

test("an ESC that the CU did not hear: no second CODE before somebody has looked at it, in this page or a new one", async () => {
  for (const lost of [LOST, REFUSED]) {
    fresh();
    const x = await open();
    answer = (button) => (button === "pace" ? lost : YES);
    await toCode(x);
    await x.press("Cancel");
    for (const page of [x, null]) assert.ok((await open(page)).text().includes(LOOK));
    const y = await open(x);
    await y.press("Done");                         // looked at
    y.sheet.turn();
    assert.ok(!(await open(x)).text().includes(LOOK));
    assert.deepEqual(sent, ["code", "pace"]);
  }
});

test("a CODE whose answer is lost: the CU has it or not, so no ESC by itself; one that was refused never went out", async () => {
  fresh();
  let x = await open();
  answer = () => LOST;
  await toCode(x);
  assert.ok(x.text().includes(LOOK));
  await x.press("Cancel");
  assert.ok((await open(null)).text().includes(LOOK));
  fresh();
  x = await open();
  answer = () => REFUSED;
  await toCode(x);
  assert.ok(!x.text().includes(LOOK));
  await x.press("Cancel");
  assert.deepEqual(sent, ["code"]);                // refused, and no ESC for it
});

test("the cut that the CU makes after the lane button: waited for, and doubted only if nobody saw the car drive", async () => {
  for (const seen of [true, false]) {
    fresh();
    const x = await open();
    await toCode(x);
    await x.press("I pressed it");
    link(false);
    x.paint();
    assert.ok(x.text().includes("Wait until it is back"));
    assert.deepEqual(x.buttons(), []);             // nothing to press that could not go out
    if (seen) {
      link(true);
      x.paint();
      await x.press("Yes");
    } else x.sheet.turn();
    link(true);
    assert.equal((await open(null)).text().includes(LOOK), !seen);
    assert.deepEqual(sent, ["code"]);
  }
});

test("closed before the CU answered: ESC follows a CODE that it has, not one that was lost, and no guide comes back", async () => {
  for (const how of [YES, LOST, REFUSED]) {
    fresh();
    const x = await open();
    await x.press("Done");
    answer = (button) => (button === "code" ? null : YES);
    await x.press("Start coding");
    const before = x.text();
    await x.press("Cancel");
    assert.deepEqual(sent, ["code"]);              // not on a guess
    held.forEach((reply) => reply(how));
    await tick();
    assert.deepEqual([sent, x.text()], [how === YES ? ["code", "pace"] : ["code"], before]);
    assert.equal((await open(x)).text().includes(LOOK), how === LOST);
  }
});

test("connected again: the car is still its player's, not that of a pad that is gone", async () => {
  fresh();
  const SONY = "DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)";
  const pad = (index) => ({ id: SONY, index, mapping: "standard", connected: true, axes: [0, 0, 0, 0], buttons: Array.from({ length: 17 }, () => ({ value: 0, pressed: false })) });
  const { hub } = await import(`${process.env.JS}/input.js`), { startHands } = await import(`${process.env.JS}/driving.js`);
  startHands(() => {});
  pads.push(pad(0), pad(1));
  let now = 1000;
  const run = (ms) => { for (const end = now + ms; now < end;) hub._frame(now += 16); };
  run(100);
  for (const slot of [0, 1]) {
    state.bots[slot] = { ...state.bots[slot], driver: "manual", manual_by: "ui-a-1" };
    hub.give(SONY, slot, slot, 0);
  }
  run(100);
  pads[0] = null;                                  // its battery is dead
  run(100);
  sent.length = 0;
  hello("ui-a-2");                                 // the Wi-Fi was away for a moment
  await tick();
  assert.deepEqual(sent.map((m) => [m.op, m.slot, m.who ?? m.hold]), [["car.drive", 0, "hand"], ["car.drive", 1, "hand"], ["bot.throttle", 0, false]]);
});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_pages_when_the_cu_does_not_answer(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            return json.dumps({"meta": app.meta(), "state": app.snapshot()})
        finally:
            await stopped(app, client)

    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-"], input=SCRIPT, capture_output=True, text=True,
                       timeout=60, env={"PATH": str(Path(shutil.which("node")).parent), "JS": JS.as_uri(), "SERVER": run(main())})
    assert r.returncode == 0, r.stdout + r.stderr
