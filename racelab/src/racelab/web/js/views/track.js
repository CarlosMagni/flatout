// Track assembler: build the circuit from Carrera Digital 124/132 pieces, drawn to scale (the
// geometry is computed by the server, assembler.py), with a photo of the real track underneath.
// Saved as a layout: its name is the one records are kept by, and once the loop closes its
// shape, lane lengths and lane changers feed the race map, the race AI and the virtual CU.
import { h, s, setText, toggle } from "../dom.js";
import { lang, locale, t } from "../i18n.js";
import { onEvent, refreshMeta, request, store } from "../store.js";
import { Segmented, confirmModal, run, toast } from "../ui/components.js";
import { drawTrack } from "./track-draw.js";
import { NUDGE_MM as MOVE_MM, ROT_STEP, draggable, grid, relative, snap, zoomAt, zoomable } from "./track-edit.js";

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
const ease = (u) => u * u * (3 - 2 * u);
const poseAt = ([x, y, rot]) => ({ x, y, rot }); // a drawn pose as a piece's `at`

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
    this.view = null; // the user's zoom and pan (viewBox), null = the whole track
    const setView = (vb) => { this.view = vb; this.svg.setAttribute("viewBox", vb.join(" ")); };
    const curView = () => this.view || this.fit || [0, 0, 1000, 1000];
    zoomable(this.svg, { get: curView, set: setView });
    const zoomBtn = (text, label, fn) => h("button.btn.tp-zoom-btn", { type: "button", text, title: label, "aria-label": label, onclick: fn });
    const zoomBy = (f) => { const [x, y, w, hh] = curView(); zoomAt(curView(), setView, x + w / 2, y + hh / 2, f); };
    this.zoomBar = h("div.tp-zoom", { role: "group", "aria-label": t("track.zoom") },
      zoomBtn("+", t("track.zoom_in"), () => zoomBy(1 / 1.4)),
      zoomBtn("−", t("track.zoom_out"), () => zoomBy(1.4)),
      zoomBtn("⤢", t("track.zoom_fit"), () => { this.view = null; if (this.fit) this.svg.setAttribute("viewBox", this.fit.join(" ")); }));
    this.planBox = h("div.tp-plan", {}, this.svg, this.zoomBar);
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
    // the selected piece's options, right under the plan, only while a piece is selected
    this.selPanel = h("section.panel.tp-panel.tp-sel-panel.hidden", { "aria-label": t("track.selected") }, this.selBox);
    this.planBox.append(this.selPanel); // over the bottom of the plan: no scrolling to reach it
    this.stats = h("div.tp-stats");
    this.photoBox = h("div.tp-photo");
    this.wrap.replaceChildren(
      bar,
      h("div.tp-main", {},
        h("div.tp-left", {}, this.planBox, this.closure, this.seqList, h("p.faint.small.tp-hint", { text: t("track.edit_hint") })),
        h("aside.tp-side", {},
          h("section.panel.tp-panel.tp-palette", {}, h("h2", { text: t("track.pieces") }),
            h("p.dim.small", { text: t("track.pieces_hint") }), this.search, this.searchNone,
            h("div.tp-palette-scroll", {}, ...groups.filter(Boolean))),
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
    this.fit = [minx, -maxy, maxx - minx, maxy - miny];
    this.svg.setAttribute("viewBox", (this.view || this.fit).join(" "));

    const under = [...grid(minx, -maxy, maxx - minx, maxy - miny)];
    if (ph?.ratio) {
      const w = ph.width, hgt = ph.width * ph.ratio;
      under.push(s("image", {
        href: ph.src, x: -w / 2, y: -hgt / 2, width: w, height: hgt, opacity: ph.opacity,
        transform: `translate(${ph.x} ${-ph.y}) rotate(${-ph.rot})`, preserveAspectRatio: "none", class: "tp-photo-img",
      }));
    }
    const layers = drawTrack(r, this.cat, { under, sel: this.sel });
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
    toggle(this.selPanel, "hidden", !it);
    if (!it) return;
    const p = this.byId.get(it.piece);
    const built = r.pieces[this.sel];
    const i = this.sel;
    const act = (text, label, keys, fn, cls = "") =>
      h(`button.btn.tp-act${cls}`, { type: "button", text, title: `${label} (${keys})`, "aria-label": label, "aria-keyshortcuts": keys, onclick: fn });
    const more = h("details.tp-more", { open: Boolean(it.level) || this.moreOpen },
      h("summary", { text: t("track.more") }),
      this.levelControls(it),
      h("div.tp-border-row", {}, h("span.dim.small", { text: t("track.order") }),
        h("div.tp-order", {},
          h("button.btn.sm", { type: "button", text: t("track.order_earlier"), title: t("track.order_earlier_title"), disabled: i <= 0, onclick: () => this.reorder(i, -1) }),
          h("button.btn.sm", { type: "button", text: t("track.order_later"), title: t("track.order_later_title"), disabled: i >= this.pieces.length - 1, onclick: () => this.reorder(i, 1) }))));
    more.addEventListener("toggle", () => { this.moreOpen = more.open; });
    this.selBox.replaceChildren(...[
      h("button.btn.ghost.tp-sel-close", { type: "button", text: "×", title: t("common.close"), "aria-label": t("common.close"), onclick: () => this.select(-1) }),
      h("p.tp-sel-title", {}, h("strong", { text: `${i + 1}. ${p ? this.label(p) : it.piece}` }),
        it.turn ? h("span.dim", { text: ` · ${t(it.turn === "left" ? "track.turn_left" : "track.turn_right")}` }) : null),
      p?.parts?.length ? h("p.dim.small", { text: this.refs(p) }) : null,
      built ? h("p.dim.small.num", { text: t("track.piece_lanes", { a: cm(built.lanes_mm[0]), b: cm(built.lanes_mm[1]) }) }) : null,
      h("div.tp-acts", { role: "group", "aria-label": t("track.place") },
        act("⟲", t("track.rotate_left"), "R", () => this.rotate(i, ROT_STEP), ".tp-icon-btn"),
        act("⟳", t("track.rotate_right"), "Shift+R", () => this.rotate(i, -ROT_STEP), ".tp-icon-btn"),
        act(t("track.connect"), t("track.connect_title"), "C", () => this.connect(i)),
        it.turn ? act(t("track.flip"), t("track.flip"), "F", () => this.flip()) : null,
        act(t("track.remove"), t("track.remove"), "Delete", () => this.remove(), ".danger")),
      this.borderControls(it), // the borders: always in view
      more].filter(Boolean));
  }

  // run-off strip or guardrail on each side of the selected piece (where a car leaving the slot lands)
  borderControls(it) {
    const opts = [{ value: "", label: t("track.border.none") }, { value: "strip", label: t("track.border.strip") },
      { value: "rail", label: t("track.border.rail") }, { value: "end", label: t("track.border.end") }];
    const row = (sideKey) => h("div.tp-border-row", {}, h("span.dim.small", { text: t(`track.border.${sideKey}`) }),
      Segmented(opts, it.border?.[sideKey] || "", (v) => this.setBorder(this.sel, sideKey, v || null),
        t(`track.border.${sideKey}`)).el);
    return h("div.tp-borders", {}, row("left"), row("right"));
  }

  // floor or bridge: a bridge piece is drawn over the floor pieces it crosses
  levelControls(it) {
    const opts = [{ value: "0", label: t("track.level.floor") }, { value: "1", label: t("track.level.bridge") }];
    return h("div.tp-border-row", {}, h("span.dim.small", { text: t("track.level") }),
      Segmented(opts, String(it.level || 0), (v) => this.change(() => { if (v === "1") it.level = 1; else delete it.level; }),
        t("track.level")).el);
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
    this.view = null;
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
          ...(it.level === 1 ? { level: 1 } : {}),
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
