// Track assembler: build the circuit from Carrera Digital 124/132 pieces, drawn to scale (the
// geometry is computed by the server, assembler.py), with a photo of the real track underneath.
// Saved as a layout: its name is the one records are kept by, and once the loop closes its
// shape, lane lengths and lane changers feed the race map, the race AI and the virtual CU.
import { h, s, setText, toggle } from "../dom.js";
import { lang, locale, t } from "../i18n.js";
import { onEvent, refreshMeta, request, store } from "../store.js";
import { Segmented, confirmModal, run, toast } from "../ui/components.js";
import { NUDGE_MM as MOVE_MM, ROT_STEP, draggable, grid, relative, snap } from "./track-edit.js";

const GROUPS = [
  ["straight", ["straight"]], ["curve", ["curve"]], ["changer", ["changer"]],
  ["pit", ["pit_entry", "pit_exit"]], ["special", ["sensor", "crossing", "other"]],
];
const UNDO_MAX = 100;
const PHOTO_PX = 1600; // longest side of the stored photo
const PHOTO_CHARS = 880_000; // data URL limit (the server takes 900 kB)
const NUDGE_MM = 50;
const FILE_FORMAT = "racelab-layout";

// a piece that can go in the circuit: known geometry, both lanes (single-lane pieces are for the pit lane)
const usable = (p) => (p.length_mm > 0 || (p.radius_mm > 0 && p.angle_deg > 0)) && p.lanes !== 1;
const metres = (mm) => `${(mm / 1000).toLocaleString(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} m`;
const cm = (mm) => `${Math.round(mm / 10).toLocaleString(locale)} cm`;
const pt = ([x, y]) => `${x},${-y}`; // plan: y up; SVG: y down
const line = (pts) => `M${pts.map(pt).join("L")}`;
const poseAt = ([x, y, rot]) => ({ x, y, rot }); // a drawn pose as a piece's `at`
const lerp = (a, b, u) => [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];

// the point at fraction f of a polyline's length
function along(pts, f) {
  const seg = pts.slice(1).map((q, i) => Math.hypot(q[0] - pts[i][0], q[1] - pts[i][1]));
  let left = seg.reduce((a, b) => a + b, 0) * Math.min(1, Math.max(0, f));
  for (let i = 0; i < seg.length; i++) {
    if (left <= seg[i] || i === seg.length - 1) return lerp(pts[i], pts[i + 1], seg[i] ? Math.min(1, left / seg[i]) : 0);
    left -= seg[i];
  }
  return pts[0];
}

// Carrera's track surface: near-black asphalt with a fine light grain (a fixed tile, same on every draw)
function asphalt() {
  let seed = 7;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  const specks = Array.from({ length: 90 }, () => s("circle", {
    cx: (rnd() * 40).toFixed(1), cy: (rnd() * 40).toFixed(1), r: (0.35 + rnd() * 0.6).toFixed(2),
    fill: rnd() < 0.55 ? "rgba(255,255,255,.10)" : "rgba(0,0,0,.35)",
  }));
  return s("defs", {}, s("pattern", { id: "tp-asphalt", patternUnits: "userSpaceOnUse", width: 40, height: 40 },
    s("rect", { width: 40, height: 40, fill: "#26272a" }), ...specks));
}

const ease = (u) => u * u * (3 - 2 * u);

// the sub-polyline between fractions f0 and f1 of a polyline's length
function part(pts, f0, f1, n = 24) {
  return Array.from({ length: n + 1 }, (_, i) => along(pts, f0 + ((f1 - f0) * i) / n));
}

// an S from lane `from` to lane `to` between fractions a and b of their length: the slot of a lane change
function swerve(from, to, a, b, n = 24) {
  return Array.from({ length: n + 1 }, (_, i) => {
    const f = a + ((b - a) * i) / n;
    return lerp(along(from, f), along(to, f), ease(i / n));
  });
}

// a small top view of the piece for the palette, in the plan's style (not to scale; 40 x 40 units)
function pieceIcon(p) {
  const C = { rail: "#d3d7db", groove: "#0b0b0c", road: "#2b2d31", edge: "#676c73", white: "#f2f2f2" };
  const f = (v) => v.toFixed(1);
  const stroke = (d, color, w, extra) => s("path", { d, fill: "none", stroke: color, "stroke-width": w, ...extra });
  const slots = (...ds) => [...ds.map((d) => stroke(d, C.rail, 3.2)), ...ds.map((d) => stroke(d, C.groove, 1.2))];
  const dashes = (d) => stroke(d, C.white, 0.9, { "stroke-dasharray": "2.6 2" });
  const road = (x0, x1, y0, y1) => s("rect", { x: x0, y: y0, width: x1 - x0, height: y1 - y0, rx: 1, fill: C.road, stroke: C.edge, "stroke-width": 0.8 });
  const poly = (pts, fill) => s("polygon", { points: pts.map(([x, y]) => `${f(x)},${f(y)}`).join(" "), fill });
  const diamond = (x, y, k = 1) => poly([[x - 5.5 * k, y], [x, y - 2.8 * k], [x + 5.5 * k, y], [x, y + 2.8 * k]], C.groove);
  const swd = (x0, y0, x1, y1) => `M${Array.from({ length: 13 }, (_, i) => `${f(x0 + ((x1 - x0) * i) / 12)},${f(y0 + (y1 - y0) * ease(i / 12))}`).join("L")}`;
  const svg = (...c) => s("svg", { viewBox: "-20 -20 40 40", class: "tp-icon", "aria-hidden": "true" }, ...c);
  const ch = p.changer || {};
  const to = ch.to_lane;

  if (p.radius_mm && p.angle_deg) {
    // an arc band, drawn as a left turn; the angle is exaggerated so a 15 degree piece still reads as a curve
    const A = (p.angle_deg <= 15 ? 42 : p.angle_deg <= 30 ? 62 : 90) * (Math.PI / 180);
    const R = 11 + (p.radius_mm / 891) * 9;
    const xs = [], ys = [];
    for (let k = 0; k <= 12; k++) for (const r of [R - 9, R + 9]) { xs.push(r * Math.cos((A * k) / 12)); ys.push(-r * Math.sin((A * k) / 12)); }
    const ox = -(Math.min(...xs) + Math.max(...xs)) / 2, oy = -(Math.min(...ys) + Math.max(...ys)) / 2;
    const arc = (a0, a1, off = () => 0) => `M${Array.from({ length: 15 }, (_, k) => {
      const u = k / 14, th = A * (a0 + (a1 - a0) * u), r = R + off(u);
      return `${f(ox + r * Math.cos(th))},${f(oy - r * Math.sin(th))}`;
    }).join("L")}`;
    const out = [stroke(arc(0, 1), C.edge, 19), stroke(arc(0, 1), C.road, 17.4)];
    const lanes = [arc(0, 1, () => -4.5), arc(0, 1, () => 4.5)];
    if (p.kind === "changer" && to) {
      const dir = to === "left" ? 1 : -1; // lane 0 is the inner one in this left turn
      lanes.push(arc(0.12, 0.72, (u) => dir * 4.5 * (1 - 2 * ease(u))));
    }
    out.push(dashes(arc(0, 1)), ...slots(...lanes));
    return svg(...out);
  }

  const hl = 11 + 7 * Math.min(1, (p.length_mm || 345) / 345) ** 0.5; // half length: shorter pieces look shorter
  const lane0 = `M${-hl},-4.5H${hl}`, lane1 = `M${-hl},4.5H${hl}`;

  if (p.kind === "pit_entry" || p.kind === "pit_exit") {
    // the main road on top, the pit lane branching off it into its own strip below
    const entry = p.kind === "pit_entry";
    const branch = entry ? `${swd(-8, -1.5, 5, 8.5)}H18` : `M-18,8.5H-5${swd(-5, 8.5, 8, -1.5).slice(1).replace(/^/, "L")}`;
    return svg(road(-18, 18, -12, 2), s("rect", { x: entry ? -3 : -18, y: 2, width: 21, height: 10, fill: C.road, stroke: C.edge, "stroke-width": 0.8 }),
      dashes("M-18,-5H18"), ...slots("M-18,-8.5H18", "M-18,-1.5H18", branch));
  }
  const body = [road(-hl, hl, -9, 9)];
  if (p.kind === "crossing" || p.swaps_lanes) {
    return svg(...body, dashes(`M${-hl},0H${-3}M3,0H${hl}`), ...slots(swd(-hl, -4.5, hl, 4.5), swd(-hl, 4.5, hl, -4.5)), diamond(0, 0));
  }
  if (p.kind === "changer") {
    const ds = [];
    if (to !== "right") ds.push(swd(-12, 4.5, 12, -4.5));
    if (to !== "left") ds.push(swd(-12, -4.5, 12, 4.5));
    return svg(...body, dashes(`M${-hl},0H-6M6,0H${hl}`), ...slots(lane0, lane1, ...ds), to ? null : diamond(0, 0, 0.8));
  }
  if (p.kind === "sensor" && p.role === "sector") {
    // Check Lane: a darker patch with its diagonal bars and edge arrows
    const bar = (x) => stroke(`M${x - 1.6},3.2L${x + 1.6},-3.2`, C.white, 1.5);
    return svg(...body, s("rect", { x: -9, y: -9, width: 18, height: 18, fill: "rgba(0,0,0,.55)" }),
      dashes(`M${-hl},0H-9M9,0H${hl}`), ...slots(lane0, lane1), bar(-1), bar(3), bar(7),
      poly([[-6, -8.6], [-1.5, -7.4], [-6, -6.2]], C.white), poly([[-6, 8.6], [-1.5, 7.4], [-6, 6.2]], C.white));
  }
  if (p.kind === "sensor") {
    // start/finish section: chequers on the margins, the plate between the lanes
    const sq = (x, y, k) => s("rect", { x, y, width: 2.4, height: 2.4, fill: k ? "#111" : C.white });
    const cheq = [];
    for (let k = 0; k < 3; k++) cheq.push(sq(-9 + k * 2.4, -8.8, k % 2), sq(-9 + k * 2.4, 6.4, (k + 1) % 2));
    return svg(...body, dashes(`M${-hl},0H${hl}`), ...slots(lane0, lane1), ...cheq,
      s("rect", { x: -1.5, y: -3.2, width: 6, height: 6.4, rx: 0.6, fill: C.white }));
  }
  return svg(...body, dashes(`M${-hl},0H${hl}`), ...slots(lane0, lane1));
}

export class TrackView {
  constructor(root) {
    this.root = root;
    this.cat = null;
    this.byId = new Map();
    this.pieces = [];
    this.sel = -1; // selected piece: new pieces go right after it
    this.turn = "left"; // direction of the next curve
    this.photo = null; // {src, x, y, width, rot, opacity} + ratio (height / width, not saved)
    this.name = "";
    this.savedAs = null; // what was last saved / loaded, to tell unsaved changes
    this.undo = [];
    this.redo = [];
    this.result = null;
    this.seq = 0;
    this.layouts = [];
    this.wrap = h("div.screen.track-page");
    root.append(this.wrap);
    this.onKey = (ev) => this.key(ev);
    document.addEventListener("keydown", this.onKey);
    this.start();
  }

  destroy() {
    document.removeEventListener("keydown", this.onKey);
  }

  async start() {
    this.wrap.replaceChildren(h("div.empty", { role: "status" }, h("p", { text: t("track.loading") })));
    if (!store.online) await new Promise((ok) => { const off = onEvent("hello", () => { off(); ok(); }); });
    try {
      [this.cat, { layouts: this.layouts }] = await Promise.all([request("assembler.catalog"), request("assembler.list")]);
    } catch (e) {
      this.wrap.replaceChildren(h("div.empty", { role: "alert" }, h("h3", { text: t("track.err_catalog") }), h("p", { text: e.message })));
      return;
    }
    this.byId = new Map(this.cat.pieces.map((p) => [p.id, p]));
    this.layout();
    const current = store.meta?.layout;
    if (current && this.layouts.some((l) => l.name.toLowerCase() === current.toLowerCase())) await this.open(current);
    else this.render();
  }

  // ------------------------------------------------------------ page

  layout() {
    this.picker = h("select.input.tp-picker", { "aria-label": t("track.saved_layouts") });
    this.picker.addEventListener("change", () => this.pick(this.picker.value));
    this.nameInput = h("input.input.tp-name", {
      type: "text", maxlength: 40, autocomplete: "off", spellcheck: "false",
      placeholder: t("track.name_placeholder"), "aria-label": t("track.name"),
    });
    this.nameInput.addEventListener("input", () => { this.name = this.nameInput.value; this.status(); });
    this.saveBtn = h("button.btn.primary", { type: "button", text: t("track.save"), onclick: () => this.save() });
    this.useBtn = h("button.btn", { type: "button", text: t("track.use"), title: t("track.use_title"), onclick: () => this.use() });
    this.undoBtn = h("button.btn.ghost", { type: "button", text: t("track.undo"), "aria-keyshortcuts": "Control+Z Meta+Z", onclick: () => this.back() });
    this.redoBtn = h("button.btn.ghost", { type: "button", text: t("track.redo"), "aria-keyshortcuts": "Control+Shift+Z Meta+Shift+Z", onclick: () => this.forward() });
    this.importInput = h("input", { type: "file", accept: ".json,application/json", class: "hidden" });
    this.importInput.addEventListener("change", () => this.importFile(this.importInput.files?.[0]));
    this.savedNote = h("span.tp-saved.dim.small", { role: "status" });
    this.deleteBtn = h("button.btn.ghost.danger", { type: "button", text: t("track.delete"), onclick: () => this.drop(this.savedName()) });

    const bar = h("div.tp-bar", {},
      h("div.tp-bar-left", {}, this.picker, this.nameInput, this.savedNote, this.deleteBtn),
      h("div.tp-bar-right", {}, this.undoBtn, this.redoBtn,
        h("button.btn.ghost", { type: "button", text: t("track.export"), onclick: () => this.exportFile() }),
        h("button.btn.ghost", { type: "button", text: t("track.import"), onclick: () => this.importInput.click() }),
        this.importInput, this.useBtn, this.saveBtn));

    this.svg = s("svg", { class: "tp-svg", role: "img", "aria-label": t("track.plan") });
    draggable(this.svg, { onClick: (i) => this.select(i), onDrop: (i, dx, dy) => this.moveBy(i, dx, dy, true) });
    this.planBox = h("div.tp-plan", {}, this.svg);
    this.closure = h("div.tp-closure", { role: "status", "aria-live": "polite" });
    this.seqList = h("ol.tp-seq", { "aria-label": t("track.sequence") });

    // palette: one group per kind of piece
    this.turnSeg = Segmented([{ value: "left", label: t("track.turn_left") }, { value: "right", label: t("track.turn_right") }],
      this.turn, (v) => { this.turn = v; this.turnSeg.set(v); }, t("track.turn_label"));
    const groups = GROUPS.map(([key, kinds]) => {
      const list = this.cat.pieces.filter((p) => kinds.includes(p.kind) && usable(p));
      if (!list.length) return null;
      return h("section.tp-group", {},
        h("h3", { text: t(`track.group.${key}`) }),
        key === "curve" ? this.turnSeg.el : null,
        h("div.tp-pieces", {}, list.map((p) => h("button.tp-piece-btn", {
          type: "button", title: this.refs(p), onclick: () => this.add(p.id),
          // the words people use too: a lane changer is an overtaking piece ("dépassement")
          dataset: { find: `${this.label(p)} ${(p.parts || []).join(" ")} ${this.dims(p)} ${p.name?.en || ""}${p.kind === "changer" ? " dépassement depassement overtake aiguillage" : ""}`.toLowerCase() },
        }, pieceIcon(p), h("span.tp-piece-name", { text: this.label(p) }), h("span.tp-piece-dim.dim", { text: this.dims(p) })))));
    });
    this.search = h("input.input.tp-search", { type: "search", placeholder: t("track.search"), "aria-label": t("track.search") });
    this.searchNone = h("p.dim.small.hidden", { text: t("track.search_none") });
    this.search.addEventListener("input", () => this.filter());

    this.selBox = h("div.tp-selected");
    this.stats = h("div.tp-stats");
    this.photoBox = h("div.tp-photo");
    this.wrap.replaceChildren(
      bar,
      h("div.tp-main", {},
        h("div.tp-left", {}, this.planBox, this.closure, this.seqList),
        h("aside.tp-side", {},
          h("section.panel.tp-panel.tp-palette", {}, h("h2", { text: t("track.pieces") }),
            h("p.dim.small", { text: t("track.pieces_hint") }), this.search, this.searchNone,
            h("div.tp-palette-scroll", {}, ...groups.filter(Boolean))),
          h("section.panel.tp-panel", {}, h("h2", { text: t("track.selected") }), this.selBox),
          h("section.panel.tp-panel", {}, h("h2", { text: t("track.summary") }), this.stats),
          h("section.panel.tp-panel", {}, h("h2", { text: t("track.photo") }), this.photoBox))));
  }

  filter() {
    const words = this.search.value.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    for (const group of this.wrap.querySelectorAll(".tp-group")) {
      let any = false;
      for (const b of group.querySelectorAll(".tp-piece-btn")) {
        const hit = words.every((w) => b.dataset.find.includes(w));
        b.classList.toggle("hidden", !hit);
        any ||= hit;
      }
      group.classList.toggle("hidden", !any);
      shown += any;
    }
    this.searchNone.classList.toggle("hidden", shown > 0);
  }

  label(p) { return p.name?.[lang] || p.name?.en || p.id; }
  refs(p) { return p.parts?.length ? `${t("track.refs")} ${p.parts.join(", ")}` : ""; }
  dims(p) {
    const arc = p.radius_mm && p.angle_deg ? `R ${cm(p.radius_mm)} · ${p.angle_deg}°` : "";
    if (arc && p.length_mm) return `${cm(p.length_mm)} + ${arc}`;
    return arc || cm(p.length_mm);
  }

  // ------------------------------------------------------------ editing

  snapshot() { return JSON.stringify({ pieces: this.pieces, sel: this.sel }); }

  change(fn) {
    this.undo.push(this.snapshot());
    if (this.undo.length > UNDO_MAX) this.undo.shift();
    this.redo = [];
    fn();
    this.render();
  }

  restore(from, to) {
    const snap = from.pop();
    if (!snap) return;
    to.push(this.snapshot());
    ({ pieces: this.pieces, sel: this.sel } = JSON.parse(snap));
    this.render();
  }
  back() { this.restore(this.undo, this.redo); }
  forward() { this.restore(this.redo, this.undo); }

  add(id) {
    const p = this.byId.get(id);
    // a curve takes the chosen direction; a lane change curve turns its own way only
    const item = p.radius_mm && p.angle_deg && !p.turn ? { piece: id, turn: this.turn } : { piece: id };
    this.change(() => {
      const at = this.sel < 0 ? this.pieces.length : this.sel + 1;
      this.pieces.splice(at, 0, item);
      this.sel = at;
    });
  }

  remove() {
    if (this.sel < 0) return;
    this.change(() => {
      this.pieces.splice(this.sel, 1);
      this.sel = Math.min(this.sel, this.pieces.length) - 1;
      if (this.sel < 0 && this.pieces.length) this.sel = 0;
    });
  }

  flip() {
    const it = this.pieces[this.sel];
    if (!it?.turn) return;
    this.change(() => { it.turn = it.turn === "left" ? "right" : "left"; });
  }

  // ---- free placement (track-edit.js): a moved piece is placed by hand (`at`); the piece after it,
  // if it followed, is pinned where it is, so only the moved piece moves
  place(i, pose) {
    const r = this.result;
    this.change(() => {
      const next = this.pieces[i + 1];
      if (next && !next.at && r?.pieces[i + 1]) next.at = poseAt(r.pieces[i + 1].pose);
      this.pieces[i].at = poseAt(pose);
      this.sel = i;
    });
  }

  moveBy(i, dx, dy, magnet) {
    const p = this.result?.pieces[i];
    if (!p) return;
    let pose = [p.pose[0] + dx, p.pose[1] + dy, p.pose[2]];
    if (magnet) pose = snap(pose, relative(p.pose, p.end), this.result.pieces, i, this.cat.track_width_mm).pose;
    this.place(i, pose);
  }

  rotate(i, step) {
    const p = this.result?.pieces[i];
    if (p) this.place(i, [p.pose[0], p.pose[1], (p.pose[2] + step + 360) % 360]);
  }

  // join the selected piece to the nearest free connector or parallel piece, if one is near
  connect(i) {
    const p = this.result?.pieces[i];
    if (!p) return;
    const got = snap(p.pose, relative(p.pose, p.end), this.result.pieces, i, this.cat.track_width_mm, 5);
    if (got.snapped) this.place(i, got.pose);
    else toast(t("track.connect_none"));
  }

  // swap two pieces in the driving order (their place on the plan stays where it was pinned)
  reorder(i, dir) {
    const j = i + dir;
    if (i < 0 || j < 0 || j >= this.pieces.length) return;
    this.change(() => {
      const a = this.pieces[i], b = this.pieces[j];
      const [atA, atB] = [a.at, b.at];
      this.pieces[i] = { ...b, at: atA };
      this.pieces[j] = { ...a, at: atB };
      for (const k of [i, j]) if (!this.pieces[k].at) delete this.pieces[k].at;
      this.sel = j;
    });
  }

  select(i) {
    this.sel = Math.max(-1, Math.min(this.pieces.length - 1, i));
    this.draw();
  }

  starter() {
    // an oval: the finish line (lap sensor piece if the catalog has one), straights, two half turns
    const curve = [...this.cat.pieces].filter((p) => p.kind === "curve" && 180 % p.angle_deg === 0)
      .sort((a, b) => a.radius_mm - b.radius_mm || b.angle_deg - a.angle_deg)[0];
    const straight = this.cat.pieces.find((p) => p.kind === "straight" && p.length_mm >= 300) || this.cat.pieces.find((p) => p.kind === "straight");
    const finish = this.cat.pieces.find((p) => p.role === "finish" && p.length_mm === straight?.length_mm) || straight;
    if (!curve || !straight) return;
    const half = () => Array.from({ length: 180 / curve.angle_deg }, () => ({ piece: curve.id, turn: "left" })); // fresh objects each
    this.change(() => {
      this.pieces = [{ piece: finish.id }, { piece: straight.id }, ...half(), { piece: straight.id }, { piece: straight.id }, ...half()];
      this.sel = this.pieces.length - 1;
    });
  }

  blank() {
    const finish = this.cat.pieces.find((p) => p.role === "finish" && usable(p));
    if (finish) this.add(finish.id);
    toast(t("track.blank_toast"));
    this.search.focus();
  }

  key(ev) {
    if (ev.target.closest?.("input, select, textarea, [contenteditable]")) return;
    const mod = ev.ctrlKey || ev.metaKey;
    if (mod && ev.key.toLowerCase() === "z") { ev.preventDefault(); ev.shiftKey ? this.forward() : this.back(); }
    else if (mod) return;
    else if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); this.remove(); }
    else if (ev.key.startsWith("Arrow") && ev.shiftKey && this.sel >= 0) {
      ev.preventDefault();
      const [dx, dy] = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[ev.key];
      this.moveBy(this.sel, dx * MOVE_MM, dy * MOVE_MM, false);
    }
    else if ((ev.key === "ArrowLeft" || ev.key === "ArrowRight") && ev.altKey) { ev.preventDefault(); this.reorder(this.sel, ev.key === "ArrowLeft" ? -1 : 1); }
    else if (ev.key === "ArrowLeft") { ev.preventDefault(); this.select(this.sel - 1); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); this.select(this.sel + 1); }
    else if (ev.key.toLowerCase() === "f") this.flip();
    else if (ev.key.toLowerCase() === "r" && this.sel >= 0) this.rotate(this.sel, ev.shiftKey ? -ROT_STEP : ROT_STEP);
    else if (ev.key.toLowerCase() === "c" && this.sel >= 0) this.connect(this.sel);
  }

  // ------------------------------------------------------------ geometry from the server

  async render() {
    const seq = ++this.seq;
    try {
      const result = await request("assembler.build", { pieces: this.pieces, name: this.name });
      if (seq !== this.seq) return; // a newer change is on its way
      this.result = result;
    } catch (e) {
      if (seq === this.seq) toast(e.message, "error");
      return;
    }
    this.draw();
  }

  draw() {
    const r = this.result;
    if (!r) return;
    this.status();
    this.drawPlan(r);
    this.drawSequence();
    this.drawSelected(r);
    this.drawStats(r);
    this.drawPhotoControls();
  }

  drawPlan(r) {
    const empty = !this.pieces.length;
    toggle(this.planBox, "is-empty", empty);
    if (empty) {
      this.svg.replaceChildren();
      this.planBox.querySelector(".tp-empty")?.remove();
      this.planBox.append(h("div.tp-empty", {}, h("div.tp-empty-card", {},
        h("h3", { text: t("track.empty_title") }),
        h("p.dim", { text: t("track.empty_text") }),
        h("div.tp-empty-actions", {},
          h("button.btn.primary", { type: "button", text: t("track.start_oval"), onclick: () => this.starter() }),
          h("button.btn", { type: "button", text: t("track.start_blank"), onclick: () => this.blank() })))));
      this.closure.replaceChildren();
      return;
    }
    this.planBox.querySelector(".tp-empty")?.remove();
    const xs = [0], ys = [0];
    for (const p of r.pieces) for (const [x, y] of p.outline) { xs.push(x); ys.push(y); }
    for (const [x, y] of r.pit_lane?.band || []) { xs.push(x); ys.push(y); }
    const ph = this.photo;
    if (ph?.ratio) {
      const hw = ph.width / 2, hh = (ph.width * ph.ratio) / 2;
      xs.push(ph.x - hw, ph.x + hw); ys.push(ph.y - hh, ph.y + hh);
    }
    const pad = 450; // room to move pieces around
    const minx = Math.min(...xs) - pad, maxx = Math.max(...xs) + pad, miny = Math.min(...ys) - pad, maxy = Math.max(...ys) + pad;
    this.svg.setAttribute("viewBox", `${minx} ${-maxy} ${maxx - minx} ${maxy - miny}`);

    const layers = [];
    if (ph?.ratio) {
      const w = ph.width, hgt = ph.width * ph.ratio;
      layers.push(s("image", {
        href: ph.src, x: -w / 2, y: -hgt / 2, width: w, height: hgt, opacity: ph.opacity,
        transform: `translate(${ph.x} ${-ph.y}) rotate(${-ph.rot})`, preserveAspectRatio: "none", class: "tp-photo-img",
      }));
    }
    layers.unshift(asphalt(), ...grid(minx, -maxy, maxx - minx, maxy - miny));
    if (r.pit_lane) {
      // the pit lane, under the track: its surface, then its single slot between two rails
      layers.push(s("g", { class: "tp-pit" },
        s("path", { class: "tp-body", fill: "url(#tp-asphalt)", d: `${line(r.pit_lane.band)}Z` }),
        ...this.pitBox(r.pit_lane, true), ...this.slot(r.pit_lane.lane), ...this.pitBox(r.pit_lane)));
    }
    r.pieces.forEach((p, i) => {
      const centre = p.lanes[0].map((q, k) => lerp(q, p.lanes[1][k], 0.5));
      const g = s("g", { class: `tp-piece k-${p.kind}${i === this.sel ? " sel" : ""}`, tabindex: "-1", "data-i": i },
        ...Object.values(p.borders || {}).flatMap((b) => this.border(b)),
        s("path", { class: "tp-body", fill: "url(#tp-asphalt)", d: `${line(p.outline)}Z` }),
        ...this.patch(p),
        ...this.dashes(p, centre),
        ...this.laneSlots(p, centre),
        ...this.marking(p));
      if (p.mark && p.piece.startsWith("cu-")) g.append(...this.cuBox(p));
      if (i === this.sel) g.append(s("path", { class: "tp-sel-outline", d: `${line(p.outline)}Z` }));
      layers.push(g);
    });
    // where the next piece goes, and the driving direction at the start
    const end = this.sel >= 0 ? r.pieces[this.sel].end : null;
    if (end) layers.push(this.arrow(end, "tp-socket"));
    const head = r.closure.start || [0, 0, 0];
    layers.push(this.arrow(head, "tp-start"));
    if (!r.closure.closed) {
      const [ex, ey] = r.closure.end;
      layers.push(s("path", { class: "tp-gap", d: `M${ex},${-ey}L${head[0]},${-head[1]}` }));
    }
    // free connectors: where another piece can be joined
    for (const [x, y] of r.open_ends || []) layers.push(s("circle", { class: "tp-open-end", cx: x, cy: -y, r: 16 }));
    this.svg.replaceChildren(...layers);

    const c = r.closure;
    this.closure.replaceChildren(c.closed
      ? h("span.tp-ok", { text: t("track.closed") })
      : h("span.tp-open", { text: t("track.open", { gap: cm(c.gap_mm), angle: Math.round(c.angle_deg) }) }));
  }

  // lane slots: all the steel first, then all the grooves, so slots that cross (an X) read as crossing
  slots(lists) {
    const ds = lists.map(line);
    return [...ds.map((d) => s("path", { class: "tp-rail", d })), ...ds.map((d) => s("path", { class: "tp-slot", d }))];
  }

  slot(pts) {
    return this.slots([pts]);
  }

  // where a lane changer's slot leaves one lane and joins the other, as fractions of the piece
  span(p) {
    return this.byId.get(p.piece)?.radius_mm ? [0.4, 0.82] : [0.12, 0.88]; // a curve changer switches at the end of its lead
  }

  // the white centre dashes, broken where the piece has something else there
  dashes(p, centre) {
    const [a, b] = this.span(p), m = (a + b) / 2;
    const gap = p.kind === "changer" ? [m - 0.12, m + 0.1] : p.kind === "crossing" ? [0.42, 0.58]
      : this.byId.get(p.piece)?.role === "sector" ? [0.24, 0.86] : p.piece.startsWith("narrow-") ? [0.05, 0.95] : null;
    return this.dashRuns(centre, gap);
  }

  dashRuns(centre, gap) {
    const runs = gap ? [[0, gap[0]], [gap[1], 1]] : [[0, 1]];
    return runs.map(([a, b]) => s("path", { class: "tp-dash", d: line(part(centre, a, b)) }));
  }

  // the lanes of a piece, and any slot that joins them: a lane change, or the lane swap crossover's X
  laneSlots(p, centre) {
    const cat = this.byId.get(p.piece) || {};
    const [l0, l1] = p.lanes;
    if (cat.swaps_lanes) return [...this.slots([swerve(l0, l1, 0, 1), swerve(l1, l0, 0, 1)]), this.diamond(centre, 0.5, 1)];
    if (p.kind !== "changer") return this.slots(p.lanes);
    const [a, b] = this.span(p);
    const to = cat.changer?.to_lane;
    const diag = [];
    if (to !== "right") diag.push(swerve(l1, l0, a, b)); // to the left lane
    if (to !== "left") diag.push(swerve(l0, l1, a, b));
    return [...this.slots([l0, l1, ...diag]), ...(to === "left" || to === "right" ? [] : [this.diamond(centre, 0.5, 0.75)])];
  }

  // the black plastic insert where two slots cross
  diamond(centre, f, k) {
    const [x, y] = along(centre, f), [x0, y0] = along(centre, f - 0.01), [x1, y1] = along(centre, f + 0.01);
    return s("polygon", { class: "tp-diamond", points: `${-34 * k},0 0,${-14 * k} ${34 * k},0 0,${14 * k}`,
      transform: `translate(${x} ${-y}) rotate(${-(Math.atan2(y1 - y0, x1 - x0) * 180) / Math.PI})` });
  }

  // the darker pad under a Check Lane's markings
  patch(p) {
    if (!p.mark || this.byId.get(p.piece)?.role !== "sector") return [];
    const [x, y, deg] = p.mark;
    const edge = (this.cat.track_width_mm || 198) / 2;
    return [s("rect", { class: "tp-patch", x: -90, y: -edge, width: 215, height: edge * 2, transform: `translate(${x} ${-y}) rotate(${-deg})` })];
  }

  // a border: an asphalt strip with a red and white kerb on its outer edge, and a guardrail beyond it
  border(b) {
    const n = b.strip.length / 2;
    const inner = b.strip.slice(0, n), outer = b.strip.slice(n).reverse();
    const kerb = inner.map((q, k) => lerp(q, outer[k], 0.78));
    const out = [s("path", { class: "tp-body", fill: "url(#tp-asphalt)", d: `${line(b.strip)}Z` }),
      s("path", { class: "tp-kerb-base", d: line(kerb) }), s("path", { class: "tp-kerb", d: line(kerb) })];
    if (b.rail) out.push(s("path", { class: "tp-guard", d: `${line(b.rail)}Z` }));
    return out;
  }

  // what is painted on the piece: start/finish plate and chequers, Check Lane bars and arrows
  marking(p) {
    if (!p.mark || p.kind !== "sensor") return [];
    const [x, y, deg] = p.mark;
    const role = this.byId.get(p.piece)?.role;
    const edge = (this.cat.track_width_mm || 198) / 2;
    const g = s("g", { transform: `translate(${x} ${-y}) rotate(${-deg})` });
    if (role === "finish") {
      // chequers on both outer margins (outside the rails), START FINISH plate between the lanes
      const sq = 11, rows = 3;
      for (const side of [-1, 1]) {
        for (let c = 0; c < rows; c++) for (let col = 0; col < 2; col++) {
          const yy = side > 0 ? edge - (c + 1) * sq - 4 : -edge + c * sq + 4;
          g.append(s("rect", { x: (col - 1) * sq, y: yy, width: sq, height: sq, fill: (c + col) % 2 ? "#111" : "#f2f2f2" }));
        }
      }
      g.append(s("rect", { class: "tp-plate", x: -13, y: -30, width: 26, height: 60, rx: 2 }),
        s("text", { class: "tp-plate-text", x: 0, y: -2, transform: "rotate(90)" }, "START"),
        s("text", { class: "tp-plate-text", x: 0, y: 9, transform: "rotate(90)" }, "FINISH"));
    } else if (role === "sector") {
      // thin sector lines, a block of thick bars between the lanes, arrow tips on the margins, two sensor holes
      const bar = (cx, w) => s("path", { class: "tp-stripe", d: `M${cx - 9},16L${cx + 9},-16`, "stroke-width": w });
      for (const cx of [-62, -40]) g.append(bar(cx, 1.4));
      for (const cx of [10, 26, 42]) g.append(bar(cx, 7));
      for (const cx of [-76, 120]) for (const side of [-1, 1]) {
        g.append(s("polygon", { class: "tp-arrow", points: `${cx - 11},${side * (edge - 17)} ${cx + 11},${side * (edge - 10)} ${cx - 11},${side * (edge - 3)}` }));
      }
      g.append(s("circle", { class: "tp-hole", cx: -6, cy: -edge + 18, r: 3.2 }), s("circle", { class: "tp-hole", cx: 76, cy: edge - 18, r: 3.2 }));
    }
    return [g];
  }

  // the Control Unit beside its connecting section, on the left of the driving direction: a silver
  // box on the outer edge with its keys, and the arch of start lights bridging over the track margin
  cuBox(p) {
    const [x, y, deg] = p.mark;
    const e = -(this.cat.track_width_mm || 198) / 2; // the left edge, in the piece's frame
    const bez = (t) => { const u = 1 - t; return [-78 * (u * u - t * t), (e - 2) * (u * u + t * t) + 2 * u * t * (e + 64)]; };
    const arch = `M-78,${e - 2}Q0,${e + 64} 78,${e - 2}`;
    const keys = [0, 1, 2].flatMap((c) => [0, 1].map((r) => s("rect", { class: "tp-cu-key", x: -33 + c * 24, y: e - 42 + r * 17, width: 20, height: 12, rx: 3 })));
    return [s("g", { class: "tp-cu", transform: `translate(${x} ${-y}) rotate(${-deg})` },
      s("rect", { class: "tp-cu-panel", x: -52, y: e - 74, width: 104, height: 82, rx: 9 }),
      s("rect", { class: "tp-cu-pad", x: -42, y: e - 64, width: 84, height: 56, rx: 6 }),
      s("rect", { class: "tp-cu-screen", x: -33, y: e - 59, width: 66, height: 9, rx: 2 }),
      ...keys,
      s("path", { class: "tp-cu-arch", d: arch }),
      ...[0.1, 0.3, 0.5, 0.7, 0.9].map((t) => { const [cx, cy] = bez(t); return s("circle", { class: "tp-cu-led", cx, cy, r: 6 }); }))];
  }

  // the pit box between the pit switches: a flat patch under the slot (`under`), and over it four corner
  // ticks, the FUEL fan and its label, on the outer half where there is no slot
  pitBox(pit, under) {
    if (!pit || pit.length_mm < 500) return [];
    const [x, y] = along(pit.lane, 0.5), [x0, y0] = along(pit.lane, 0.46), [x1, y1] = along(pit.lane, 0.54);
    const w = 78, hh = 46; // half length, half width: the pit lane's own strip
    const g = s("g", { transform: `translate(${x} ${-y}) rotate(${-(Math.atan2(y1 - y0, x1 - x0) * 180) / Math.PI})` });
    if (under) { g.append(s("rect", { class: "tp-pitbox", x: -w, y: -hh, width: w * 2, height: hh * 2, rx: 3 })); return [g]; }
    const c = (sx, sy) => `M${sx * (w - 14)},${sy * hh}H${sx * w}V${sy * (hh - 14)}`;
    g.append(...[[-1, -1], [1, -1], [-1, 1], [1, 1]].map(([sx, sy]) => s("path", { class: "tp-fuel-tick", d: c(sx, sy) })),
      ...[-2, -1, 0, 1, 2].map((k) => s("path", { class: "tp-fuel-line", d: `M${-w + 14},14L${-w + 58},${14 + 16 + k * 11}` })),
      s("text", { class: "tp-fuel-text", x: 22, y: 33 }, "FUEL"));
    return [g];
  }

  arrow([x, y, deg], cls) {
    return s("path", { class: cls, d: "M-40,-34L34,0L-40,34Z", transform: `translate(${x} ${-y}) rotate(${-deg})` });
  }

  drawSequence() {
    this.seqList.replaceChildren(...this.pieces.map((it, i) => {
      const p = this.byId.get(it.piece);
      const turn = it.turn ? ` ${t(it.turn === "left" ? "track.left_short" : "track.right_short")}` : "";
      const b = h("button.tp-seq-btn", {
        type: "button", "aria-current": i === this.sel ? "true" : null, onclick: () => this.select(i),
      }, h("span.num.faint", { text: `${i + 1}` }), h("span", { text: `${p ? this.label(p) : it.piece}${turn}` }));
      return h("li", {}, b);
    }));
    // the list scrolls sideways to the selected piece (scrollIntoView would scroll the page too)
    const cur = this.seqList.querySelector("[aria-current]")?.parentElement;
    if (cur) this.seqList.scrollLeft = cur.offsetLeft - this.seqList.clientWidth / 2 + cur.offsetWidth / 2;
  }

  drawSelected(r) {
    const it = this.pieces[this.sel];
    if (!it) {
      this.selBox.replaceChildren(h("p.dim.small", { text: this.pieces.length ? t("track.select_hint") : t("track.select_none") }));
      return;
    }
    const p = this.byId.get(it.piece);
    const built = r.pieces[this.sel];
    this.selBox.replaceChildren(...[
      h("p.tp-sel-title", {}, h("strong", { text: `${this.sel + 1}. ${p ? this.label(p) : it.piece}` }),
        it.turn ? h("span.dim", { text: ` · ${t(it.turn === "left" ? "track.turn_left" : "track.turn_right")}` }) : null),
      p?.parts?.length ? h("p.dim.small", { text: this.refs(p) }) : null,
      built ? h("p.dim.small.num", { text: t("track.piece_lanes", { a: cm(built.lanes_mm[0]), b: cm(built.lanes_mm[1]) }) }) : null,
      this.borderControls(it),
      this.placeControls(),
      h("div.tp-sel-actions", {},
        h("button.btn.sm", { type: "button", text: t("track.prev"), "aria-keyshortcuts": "ArrowLeft", disabled: this.sel <= 0, onclick: () => this.select(this.sel - 1) }),
        h("button.btn.sm", { type: "button", text: t("track.next"), "aria-keyshortcuts": "ArrowRight", disabled: this.sel >= this.pieces.length - 1, onclick: () => this.select(this.sel + 1) }),
        it.turn ? h("button.btn.sm", { type: "button", text: t("track.flip"), "aria-keyshortcuts": "F", onclick: () => this.flip() }) : null,
        h("button.btn.sm.danger", { type: "button", text: t("track.remove"), "aria-keyshortcuts": "Delete", onclick: () => this.remove() })),
      h("p.faint.small", { text: t("track.insert_hint") }),
      h("p.faint.small", { text: t("track.place_hint") })].filter(Boolean));
  }

  placeControls() {
    const i = this.sel;
    const b = (text, label, keys, fn, disabled = false) =>
      h("button.btn.sm", { type: "button", text, "aria-label": label, title: label, "aria-keyshortcuts": keys, disabled, onclick: fn });
    return h("div.tp-place", { role: "group", "aria-label": t("track.place") },
      h("span.dim.small", { text: t("track.place") }),
      b("←", t("track.move_left"), "Shift+ArrowLeft", () => this.moveBy(i, -MOVE_MM, 0, false)),
      b("↑", t("track.move_up"), "Shift+ArrowUp", () => this.moveBy(i, 0, MOVE_MM, false)),
      b("↓", t("track.move_down"), "Shift+ArrowDown", () => this.moveBy(i, 0, -MOVE_MM, false)),
      b("→", t("track.move_right"), "Shift+ArrowRight", () => this.moveBy(i, MOVE_MM, 0, false)),
      b("⟲", t("track.rotate_left"), "R", () => this.rotate(i, ROT_STEP)),
      b("⟳", t("track.rotate_right"), "Shift+R", () => this.rotate(i, -ROT_STEP)),
      b(t("track.connect"), t("track.connect_title"), "C", () => this.connect(i)),
      b(t("track.order_earlier"), t("track.order_earlier_title"), "Alt+ArrowLeft", () => this.reorder(i, -1), i <= 0),
      b(t("track.order_later"), t("track.order_later_title"), "Alt+ArrowRight", () => this.reorder(i, 1), i >= this.pieces.length - 1));
  }

  // run-off strip or guardrail on each side of the selected piece (where a car leaving the slot lands)
  borderControls(it) {
    const opts = [{ value: "", label: t("track.border.none") }, { value: "strip", label: t("track.border.strip") },
      { value: "rail", label: t("track.border.rail") }];
    const row = (sideKey) => h("div.tp-border-row", {}, h("span.dim.small", { text: t(`track.border.${sideKey}`) }),
      Segmented(opts, it.border?.[sideKey] || "", (v) => this.setBorder(this.sel, sideKey, v || null),
        t(`track.border.${sideKey}`)).el);
    return h("div.tp-borders", {}, row("left"), row("right"));
  }

  setBorder(i, sideKey, kind) {
    const it = this.pieces[i];
    if (!it || (it.border?.[sideKey] || null) === kind) return;
    this.change(() => {
      const border = { ...(it.border || {}), [sideKey]: kind };
      if (!kind) delete border[sideKey];
      if (Object.keys(border).length) it.border = border;
      else delete it.border;
    });
  }

  // guardrails on the outer side of every curve (where cars fly off), or no border at all
  allBorders(on) {
    this.change(() => this.pieces.forEach((it) => {
      if (!on) { delete it.border; return; }
      if (!it.turn) return;
      it.border = { ...(it.border || {}), [it.turn === "left" ? "right" : "left"]: "rail" };
    }));
  }

  drawStats(r) {
    const changers = r.pieces.filter((p) => p.kind === "changer").length;
    const row = (k, v, cls = "") => h("div.tp-stat", {}, h("span.dim", { text: k }), h(`strong.num${cls}`, { text: v }));
    const parts = r.parts.map((x) => {
      const p = this.byId.get(x.piece);
      return h("li", {}, h("span.num", { text: `${x.count} ×` }), ` ${p ? this.label(p) : x.piece}`,
        p?.parts?.length ? h("span.faint", { text: ` (${p.parts[0]})` }) : null);
    });
    this.stats.replaceChildren(...[
      row(t("track.lane1"), metres(r.lanes_mm[0])),
      row(t("track.lane2"), metres(r.lanes_mm[1])),
      row(t("track.pieces_count"), String(this.pieces.length)),
      row(t("track.changers"), String(changers)),
      (r.loops || []).length > 1
        ? row(t("track.loops"), r.loops.map((lp) => metres(lp.length_mm)).join(" + ")) : null,
      (r.loops || []).length > 1 ? h("p.faint.small", { text: t("track.loops_note") }) : null,
      r.geometry ? null : h("p.faint.small", { text: t("track.not_used_open") }),
      parts.length ? h("details.tp-parts", {}, h("summary", { text: t("track.parts") }), h("ul", {}, parts)) : null,
      this.pieces.length ? h("div.tp-sel-actions", {},
        h("button.btn.sm", { type: "button", text: t("track.border.all_curves"), onclick: () => this.allBorders(true) }),
        h("button.btn.sm.ghost", { type: "button", text: t("track.border.clear"), onclick: () => this.allBorders(false) })) : null,
      h("p.faint.small", { text: t("track.border.hint") })].filter(Boolean));
  }

  // ------------------------------------------------------------ photo under the plan

  drawPhotoControls() {
    const ph = this.photo;
    const file = h("input", { type: "file", accept: "image/*", class: "hidden" });
    file.addEventListener("change", () => this.loadPhoto(file.files?.[0]));
    if (!ph) {
      this.photoBox.replaceChildren(h("p.dim.small", { text: t("track.photo_hint") }), file,
        h("button.btn", { type: "button", text: t("track.photo_add"), onclick: () => file.click() }));
      return;
    }
    const slider = (key, label, min, max, step, fmt) => {
      const input = h("input.tp-range", { type: "range", min, max, step, value: ph[key], "aria-label": label });
      const out = h("output.num.dim", { text: fmt(ph[key]) });
      input.addEventListener("input", () => {
        ph[key] = Number(input.value);
        setText(out, fmt(ph[key]));
        this.drawPlan(this.result);
        this.status();
      });
      return h("label.tp-range-row", {}, h("span", { text: label }), input, out);
    };
    const nudge = (dx, dy, label, text) => h("button.btn.sm", {
      type: "button", "aria-label": label, text,
      onclick: () => { ph.x += dx; ph.y += dy; this.drawPlan(this.result); this.status(); },
    });
    this.photoBox.replaceChildren(
      slider("opacity", t("track.photo_opacity"), 0.1, 1, 0.05, (v) => `${Math.round(v * 100)} %`),
      slider("width", t("track.photo_width"), 500, 12000, 50, (v) => metres(v)),
      slider("rot", t("track.photo_rot"), -180, 180, 1, (v) => `${v}°`),
      h("div.tp-nudge", { role: "group", "aria-label": t("track.photo_move") },
        h("span.dim.small", { text: t("track.photo_move") }),
        nudge(-NUDGE_MM, 0, t("track.photo_left"), "←"), nudge(0, NUDGE_MM, t("track.photo_up"), "↑"),
        nudge(0, -NUDGE_MM, t("track.photo_down"), "↓"), nudge(NUDGE_MM, 0, t("track.photo_right"), "→")),
      file,
      h("div.tp-sel-actions", {},
        h("button.btn.sm", { type: "button", text: t("track.photo_replace"), onclick: () => file.click() }),
        h("button.btn.sm.danger", { type: "button", text: t("track.photo_remove"), onclick: () => { this.photo = null; this.draw(); } })));
  }

  async loadPhoto(f) {
    if (!f) return;
    try {
      const bmp = await createImageBitmap(f);
      const k = Math.min(1, PHOTO_PX / Math.max(bmp.width, bmp.height));
      const canvas = h("canvas", { width: Math.round(bmp.width * k), height: Math.round(bmp.height * k) });
      canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
      let src = "";
      for (const q of [0.82, 0.7, 0.55, 0.4]) {
        src = canvas.toDataURL("image/jpeg", q);
        if (src.length <= PHOTO_CHARS) break;
      }
      if (src.length > PHOTO_CHARS) throw new Error(t("track.photo_too_big"));
      // first placement: centred on the plan, a bit wider than it
      const outl = this.result?.pieces.flatMap((p) => p.outline) || [];
      const xs = outl.map((p) => p[0]), ys = outl.map((p) => p[1]);
      const cx = xs.length ? (Math.min(...xs) + Math.max(...xs)) / 2 : 0, cy = ys.length ? (Math.min(...ys) + Math.max(...ys)) / 2 : 0;
      const width = xs.length ? Math.max(1500, (Math.max(...xs) - Math.min(...xs)) * 1.2) : 3000;
      this.photo = { src, x: cx, y: cy, width, rot: 0, opacity: 0.5, ratio: canvas.height / canvas.width };
      this.draw();
    } catch (e) {
      toast(e.message || t("track.photo_bad"), "error");
    }
  }

  // ------------------------------------------------------------ saving

  state() {
    const photo = this.photo ? { src: this.photo.src, x: this.photo.x, y: this.photo.y, width: this.photo.width, rot: this.photo.rot, opacity: this.photo.opacity } : null;
    return { name: this.name.trim(), pieces: this.pieces, photo };
  }

  status() {
    const dirty = this.savedAs !== JSON.stringify(this.state());
    setText(this.savedNote, dirty ? (this.pieces.length ? t("track.unsaved") : "") : t("track.saved_ok"));
    this.undoBtn.disabled = !this.undo.length;
    this.redoBtn.disabled = !this.redo.length;
    const name = this.name.trim();
    const inUse = name && name.toLowerCase() === (store.meta?.layout || "").toLowerCase();
    this.useBtn.disabled = !name || (inUse && !dirty); // with changes, it saves them first
    setText(this.useBtn, inUse && !dirty ? t("track.in_use") : t("track.use"));
    this.deleteBtn.classList.toggle("hidden", !this.savedName());
    this.fillPicker();
  }

  // the saved layout open in the editor, if any
  savedName() {
    const name = this.name.trim().toLowerCase();
    return this.savedAs ? this.layouts.find((l) => l.name.toLowerCase() === name)?.name || "" : "";
  }

  async drop(name) {
    if (!name) return false;
    const ok = await confirmModal({ title: t("track.delete_title", { name }), text: t("track.delete_text"), confirmLabel: t("track.delete"), danger: true });
    if (!ok) return false;
    try {
      this.layouts = (await run("assembler.delete", { name }, t("track.deleted_toast", { name }))).layouts;
    } catch {
      return false;
    }
    if (name.toLowerCase() === this.name.trim().toLowerCase()) {
      Object.assign(this, { pieces: [], sel: -1, photo: null, name: "", savedAs: null, undo: [], redo: [] });
      this.nameInput.value = "";
    }
    await refreshMeta().catch(() => {});
    this.render();
    return true;
  }

  fillPicker() {
    const name = this.name.trim().toLowerCase();
    const opts = [h("option", { value: "", text: t("track.new_layout") }),
      ...this.layouts.map((l) => h("option", {
        value: l.name, text: l.broken ? `${l.name} ${t("track.broken_tag")}` : l.closed ? l.name : `${l.name} ${t("track.open_tag")}`,
      }))];
    this.picker.replaceChildren(...opts);
    const match = this.layouts.find((l) => l.name.toLowerCase() === name && this.savedAs);
    this.picker.value = match ? match.name : "";
  }

  async pick(name) {
    if (this.dirty() && !(await confirmModal({ title: t("track.discard_title"), text: t("track.discard_text"), confirmLabel: t("track.discard"), danger: true }))) {
      this.fillPicker();
      return;
    }
    if (this.layouts.find((l) => l.name === name)?.broken) {
      // a piece the catalog no longer has: it cannot be drawn, only deleted
      toast(t("track.broken_text"), "error");
      if (!(await this.drop(name))) this.fillPicker();
      return;
    }
    if (!name) {
      Object.assign(this, { pieces: [], sel: -1, photo: null, name: "", savedAs: null, undo: [], redo: [] });
      this.nameInput.value = "";
      this.render();
      return;
    }
    await this.open(name);
  }

  dirty() { return this.pieces.length > 0 && this.savedAs !== JSON.stringify(this.state()); }

  async open(name) {
    let doc;
    try {
      doc = await request("assembler.get", { name });
    } catch (e) {
      toast(e.message, "error");
      return;
    }
    this.name = doc.name;
    this.nameInput.value = doc.name;
    this.pieces = doc.pieces;
    this.sel = doc.pieces.length - 1;
    this.photo = doc.photo ? { ...doc.photo } : null;
    this.undo = [];
    this.redo = [];
    this.result = doc.build;
    if (this.photo) {
      const img = new Image();
      img.src = this.photo.src;
      try { await img.decode(); this.photo.ratio = img.naturalHeight / img.naturalWidth; } catch { this.photo = null; }
    }
    this.savedAs = JSON.stringify(this.state());
    this.draw();
  }

  async save() {
    const st = this.state();
    if (!st.name) {
      toast(t("track.need_name"), "error");
      this.nameInput.focus();
      return false;
    }
    try {
      const res = await run("assembler.save", st, t("track.saved_toast", { name: st.name }));
      this.layouts = res.layouts;
      this.name = res.name;
      this.nameInput.value = res.name;
      this.savedAs = JSON.stringify(this.state());
      this.status();
      return true;
    } catch {
      return false;
    }
  }

  async use() {
    if (!(await this.save())) return;
    try {
      await run("layout.set", { name: this.name.trim() }, t("track.used_toast", { name: this.name.trim() }));
      await refreshMeta();
    } catch { /* toast shown */ }
    this.status();
  }

  exportFile() {
    const st = this.state();
    const blob = new Blob([JSON.stringify({ format: FILE_FORMAT, version: 1, ...st }, null, 1)], { type: "application/json" });
    const a = h("a", { href: URL.createObjectURL(blob), download: `${st.name || "circuit"}.racelab.json` });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  async importFile(f) {
    this.importInput.value = "";
    if (!f) return;
    try {
      const doc = JSON.parse(await f.text());
      if (doc.format !== FILE_FORMAT || !Array.isArray(doc.pieces)) throw new Error(t("track.import_bad"));
      const unknown = doc.pieces.find((it) => !this.byId.has(it?.piece));
      if (unknown) throw new Error(t("track.import_unknown", { piece: String(unknown?.piece) }));
      if (this.dirty() && !(await confirmModal({ title: t("track.discard_title"), text: t("track.discard_text"), confirmLabel: t("track.discard"), danger: true }))) return;
      let photo = null;
      if (typeof doc.photo?.src === "string" && doc.photo.src.startsWith("data:image/")) {
        const img = new Image();
        img.src = doc.photo.src;
        await img.decode();
        photo = { ...doc.photo, ratio: img.naturalHeight / img.naturalWidth };
      }
      this.photo = photo;
      this.name = String(doc.name || "").slice(0, 40);
      this.nameInput.value = this.name;
      this.savedAs = null;
      this.change(() => {
        this.pieces = doc.pieces.map((it) => ({
          piece: it.piece,
          ...(it.turn ? { turn: it.turn === "right" ? "right" : "left" } : {}),
          ...(it.border && typeof it.border === "object" ? { border: it.border } : {}),
          ...(it.at && typeof it.at === "object" ? { at: { x: +it.at.x || 0, y: +it.at.y || 0, rot: +it.at.rot || 0 } } : {}),
        }));
        this.sel = this.pieces.length - 1;
      });
      toast(t("track.imported"));
    } catch (e) {
      toast(e.message || t("track.import_bad"), "error");
    }
  }
}
