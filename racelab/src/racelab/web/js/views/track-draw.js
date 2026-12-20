// The circuit drawn like the track editor does, from a build result of assembler.build():
// pieces with outline and asphalt, lane slots and rails, centre dashes, lane changers, borders,
// hairpin tyres, bridges, pit lane, CU, finish chequers. Plan mm, y up; the SVG is y down.
import { s } from "../dom.js";

let byId = new Map(), cat = {}; // the catalog in use during a drawTrack() call

export const pt = ([x, y]) => `${x},${-y}`; // plan: y up; SVG: y down
export const line = (pts) => `M${pts.map(pt).join("L")}`;
export const lerp = (a, b, u) => [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];

// the point at fraction f of a polyline's length
export function along(pts, f) {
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
    s("rect", { width: 40, height: 40, fill: "#26272a" }), ...specks),
  // red and white kerb blocks for the rounded end pieces
  s("pattern", { id: "tp-kerb-stripes", patternUnits: "userSpaceOnUse", width: 56, height: 56, patternTransform: "rotate(45)" },
    s("rect", { width: 56, height: 56, fill: "#f2f2f2" }), s("rect", { width: 28, height: 56, fill: "#e1001a" })));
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


// lane slots: all the steel first, then all the grooves, so slots that cross (an X) read as crossing
function slots(lists) {
  const ds = lists.map(line);
  return [...ds.map((d) => s("path", { class: "tp-rail", d })), ...ds.map((d) => s("path", { class: "tp-slot", d }))];
}

function slot(pts) {
  return slots([pts]);
}

// where a lane changer's slot leaves one lane and joins the other, as fractions of the piece
function span(p) {
  // a curve changer (photo of a 30365, 2026-12-20): the crossover leaves its lane ~45 mm into the straight lead,
  // drifts slowly across it (about halfway over at the joint) and meets the other lane ~45° round the 60° curve
  return byId.get(p.piece)?.radius_mm ? [0.07, 0.88] : [0.12, 0.88];
}

// the white centre dashes, broken where the piece has something else there
function dashes(p, centre) {
  if (p.piece.startsWith("hairpin")) return []; // no centre line in the hairpin
  const [a, b] = span(p), m = (a + b) / 2;
  const gap = p.kind === "changer" ? [m - 0.12, m + 0.1] : p.kind === "crossing" ? [0.42, 0.58]
    : byId.get(p.piece)?.role === "sector" ? [0.24, 0.86] : p.piece.startsWith("narrow-") ? [0.05, 0.95] : null;
  return dashRuns(centre, gap);
}

function dashRuns(centre, gap) {
  const runs = gap ? [[0, gap[0]], [gap[1], 1]] : [[0, 1]];
  return runs.map(([a, b]) => s("path", { class: "tp-dash", d: line(part(centre, a, b)) }));
}

// the lanes of a piece, and any slot that joins them: a lane change, or the lane swap crossover's X
function laneSlots(p, centre) {
  const cat = byId.get(p.piece) || {};
  const [l0, l1] = p.lanes;
  if (cat.swaps_lanes) return [...slots([swerve(l0, l1, 0, 1), swerve(l1, l0, 0, 1)]), diamond(centre, 0.5, 1)];
  if (p.kind !== "changer") return slots(p.lanes);
  const [a, b] = span(p);
  const to = cat.changer?.to_lane;
  const diag = [];
  if (to !== "right") diag.push(swerve(l1, l0, a, b)); // to the left lane
  if (to !== "left") diag.push(swerve(l0, l1, a, b));
  return [...slots([l0, l1, ...diag]), ...(to === "left" || to === "right" ? [] : [diamond(centre, 0.5, 0.75)])];
}

// the black plastic insert where two slots cross
function diamond(centre, f, k) {
  const [x, y] = along(centre, f), [x0, y0] = along(centre, f - 0.01), [x1, y1] = along(centre, f + 0.01);
  return s("polygon", { class: "tp-diamond", points: `${-34 * k},0 0,${-14 * k} ${34 * k},0 0,${14 * k}`,
    transform: `translate(${x} ${-y}) rotate(${-(Math.atan2(y1 - y0, x1 - x0) * 180) / Math.PI})` });
}

// painted under the rails: the darker pad of a Check Lane, the chequered band across the finish line
function patch(p) {
  const role = byId.get(p.piece)?.role;
  if (p.mark && role === "finish") {
    const [x, y, deg] = p.mark, edge = (cat.track_width_mm || 198) / 2, sq = 22, n = Math.round((2 * edge) / sq);
    const w = (2 * edge) / n;
    const cells = [];
    for (let row = 0; row < 2; row++) for (let k = 0; k < n; k++) {
      cells.push(s("rect", { x: (row - 1) * sq, y: -edge + k * w, width: sq, height: w, fill: (row + k) % 2 ? "#111" : "#f2f2f2" }));
    }
    return [s("g", { transform: `translate(${x} ${-y}) rotate(${-deg})` }, ...cells)];
  }
  if (!p.mark || role !== "sector") return [];
  const [x, y, deg] = p.mark;
  const edge = (cat.track_width_mm || 198) / 2;
  return [s("rect", { class: "tp-patch", x: -90, y: -edge, width: 215, height: edge * 2, transform: `translate(${x} ${-y}) rotate(${-deg})` })];
}

// the hairpin set's tyre wall: a row of tyre stacks round the apex, on the inner kerb
function tyres(p) {
  const n = p.outline.length / 2, left = p.outline.slice(0, n), right = p.outline.slice(n).reverse();
  const [outer, inner] = p.turn === "right" ? [left, right] : [right, left];
  const out = [];
  for (let k = 1; k < n - 1; k += 2) {
    const [ox, oy] = outer[k], [ix, iy] = inner[k], d = Math.hypot(ox - ix, oy - iy) || 1;
    const x = ix + ((ix - ox) / d) * 90, y = iy + ((iy - oy) / d) * 90; // on the inner kerb
    out.push(s("circle", { class: "tp-tyre", cx: x, cy: -y, r: 17 }), s("circle", { class: "tp-tyre-hole", cx: x, cy: -y, r: 7 }));
  }
  return out;
}

// a piece on a bridge: a low wall along both sides (its shadow is drawn under it)
function parapets(p) {
  const n = p.outline.length / 2;
  return [p.outline.slice(0, n), p.outline.slice(n)].map((side) => s("path", { class: "tp-parapet", d: line(side) }));
}

// an end piece (Carrera): a small piece of its own, not a border along the whole piece. It
// clips onto the end of the neighbour's border and rounds off in a quarter circle (110 mm, the
// shoulder's width) down to the track edge; the rest of this side stays bare. Returns the
// shoulder's width factor (0..1) at `d` mm from the piece start, `len` being the edge's length.
function endShape(r, i, side) {
  const p = r.pieces[i];
  const near = (a, c) => Math.hypot(a[0] - c[0], a[1] - c[1]) < 5 && Math.abs((((a[2] - c[2]) % 360) + 540) % 360 - 180) < 3;
  const has = (q) => q?.borders?.[side] && q.borders[side].kind !== "end";
  const before = has(r.pieces.find((q) => q !== p && near(q.end, p.pose)));
  const after = has(r.pieces.find((q) => q !== p && near(q.pose, p.end)));
  const W = 110, quarter = (x) => (x >= W ? 0 : Math.sqrt(1 - (x / W) ** 2));
  return (d, len) => Math.max(before || !after ? quarter(d) : 0, after ? quarter(len - d) : 0);
}

// a border (Carrera shoulder, 110 mm): black run-off, then a 40 mm red and white kerb on its outer
// side; a guardrail beyond it. `shape(d, len)` (an end piece) narrows it along the piece.
function border(b, shape = null) {
  const n = b.strip.length / 2;
  let inner = b.strip.slice(0, n), outer = b.strip.slice(n).reverse();
  if (shape) { // every ~10 mm, so the rounding is smooth even on a straight (2 points)
    const fi = [], fo = [];
    for (let k = 0; k < n - 1; k++) {
      const m = Math.max(1, Math.ceil(Math.hypot(inner[k + 1][0] - inner[k][0], inner[k + 1][1] - inner[k][1]) / 10));
      for (let j = 0; j < m; j++) { fi.push(lerp(inner[k], inner[k + 1], j / m)); fo.push(lerp(outer[k], outer[k + 1], j / m)); }
    }
    fi.push(inner[n - 1]); fo.push(outer[n - 1]);
    const dist = [0];
    for (let k = 1; k < fi.length; k++) dist.push(dist[k - 1] + Math.hypot(fi[k][0] - fi[k - 1][0], fi[k][1] - fi[k - 1][1]));
    const len = dist[dist.length - 1];
    outer = fo.map((q, k) => lerp(fi[k], q, shape(dist[k], len)));
    inner = fi;
  }
  const kerb = inner.map((q, k) => lerp(q, outer[k], 1 - 20 / 110)); // the middle of the kerb
  const width = (k) => Math.hypot(outer[k][0] - inner[k][0], outer[k][1] - inner[k][1]);
  const body = `${line([...inner, ...outer.slice().reverse()])}Z`;
  const out = [s("path", { class: "tp-body", fill: "url(#tp-asphalt)", d: body })];
  if (shape) { // the kerb follows the rounding: the outer 40 mm of whatever width is left
    const kin = inner.map((q, k) => lerp(q, outer[k], Math.max(0, width(k) - 40) / (width(k) || 1)));
    out.push(s("path", { class: "tp-kerb-fill", d: `${line([...kin, ...outer.slice().reverse()])}Z` }));
  } else {
    out.push(s("path", { class: "tp-kerb-base", d: line(kerb) }), s("path", { class: "tp-kerb", d: line(kerb) }));
  }
  if (b.rail) out.push(s("path", { class: "tp-guard", d: `${line(b.rail)}Z` }));
  return out;
}

// what is painted on the piece: start/finish plate and chequers, Check Lane bars and arrows
function marking(p) {
  if (!p.mark || p.kind !== "sensor") return [];
  const [x, y, deg] = p.mark;
  const role = byId.get(p.piece)?.role;
  const edge = (cat.track_width_mm || 198) / 2;
  const g = s("g", { transform: `translate(${x} ${-y}) rotate(${-deg})` });
  if (role === "finish") {
    // the chequered band is under the rails (patch); START FINISH plate between the lanes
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

// the Control Unit seen from above, as Carrera makes it: a black hood along the track's left edge
// (left of the driving direction) with the five start lights, and under it the silver box whose
// key panel sticks out beyond the hood
function cuBox(p) {
  const [x, y, deg] = p.mark;
  const e = -(cat.track_width_mm || 198) / 2; // the left edge, in the piece's frame
  const keys = [];
  for (let r = 0; r < 2; r++) for (let c = 0; c < 3; c++) {
    keys.push(s("rect", { class: "tp-cu-key", x: -78 + c * 54, y: e - 160 + r * 30, width: 44, height: 20, rx: 6 }));
  }
  return [s("g", { class: "tp-cu", transform: `translate(${x} ${-y}) rotate(${-deg})` },
    s("rect", { class: "tp-cu-box", x: -110, y: e - 182, width: 220, height: 130, rx: 16 }),
    s("rect", { class: "tp-cu-panel", x: -96, y: e - 170, width: 192, height: 66, rx: 10 }),
    ...keys,
    s("path", { class: "tp-cu-hood", d: `M-160,${e}V${e - 52}Q-160,${e - 80} -132,${e - 80}H132Q160,${e - 80} 160,${e - 52}V${e}Z` }),
    s("path", { class: "tp-cu-hood-edge", d: `M-150,${e - 6}H150` }),
    ...[-60, -30, 0, 30, 60].map((cx) => s("circle", { class: "tp-cu-led", cx, cy: e - 40, r: 7 })))];
}

// the pit box between the pit switches: a flat patch under the slot (`under`), and over it four corner
// ticks, the FUEL fan and its label, on the outer half where there is no slot
function pitBox(pit, under) {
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

// The layers for a build result `r` and the catalog `c`; `under` goes beneath the pit lane and the
// pieces (the editor's lawn grid and photo), `sel` is the index of the piece drawn selected.
export function drawTrack(r, c, { under = [], sel = -1 } = {}) {
  byId = new Map(c.pieces.map((p) => [p.id, p]));
  cat = c;
  const layers = [asphalt(), ...under];
  if (r.pit_lane) {
    // the pit lane, under the track: its surface, then its single slot between two rails
    layers.push(s("g", { class: "tp-pit" },
      s("path", { class: "tp-body", fill: "url(#tp-asphalt)", d: `${line(r.pit_lane.band)}Z` }),
      ...pitBox(r.pit_lane, true), ...slot(r.pit_lane.lane), ...pitBox(r.pit_lane)));
  }
  // floor pieces first, then the bridges over them
  const order = r.pieces.map((p, i) => i).sort((a, b) => (r.pieces[a].level || 0) - (r.pieces[b].level || 0));
  const up = r.pieces.filter((p) => p.level);
  order.forEach((i) => {
    const p = r.pieces[i];
    if (p.level && p === r.pieces[order.find((j) => r.pieces[j].level)]) {
      layers.push(...up.map((q) => s("path", { class: "tp-shadow", d: `${line(q.outline)}Z` }))); // all bridge shadows, under every bridge
    }
    const centre = p.lanes[0].map((q, k) => lerp(q, p.lanes[1][k], 0.5));
    const g = s("g", { class: `tp-piece k-${p.kind}${p.level ? " tp-up" : ""}${i === sel ? " sel" : ""}`, tabindex: "-1", "data-i": i },
      ...Object.entries(p.borders || {}).flatMap(([side, b]) => border(b, b.kind === "end" ? endShape(r, i, side) : null)),
      s("path", { class: "tp-body", fill: "url(#tp-asphalt)", d: `${line(p.outline)}Z` }),
      ...(p.joints || []).map(([a, b]) => s("path", { class: "tp-joint", d: line([a, b]) })),
      ...patch(p),
      ...dashes(p, centre),
      ...laneSlots(p, centre),
      ...marking(p));
    if (p.level) g.append(...parapets(p));
    if (p.piece === "hairpin-r1-60") g.append(...tyres(p));
    if (p.mark && p.piece.startsWith("cu-")) g.append(...cuBox(p));
    if (i === sel) g.append(s("path", { class: "tp-sel-outline", d: `${line(p.outline)}Z` }));
    layers.push(g);
  });
  return layers;
}
