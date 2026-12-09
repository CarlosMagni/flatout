// Free placement in the track assembler (views/track.js): drag a piece on the plan, then it snaps
// to a free connector (its start on another piece's end, or its end on another's start), beside a
// parallel piece one track width away (a second track, for more lanes), or else to the grid.
// Poses are [x, y, heading in degrees], in mm with the y axis up (the plan's frame).
import { s } from "../dom.js";

const SNAP_MM = 80; // a connector this close catches the piece
const SNAP_DEG = 25;
const BESIDE_MM = 90; // same for side by side
export const GRID_MM = 10; // free moves land on 1 cm
export const ROT_STEP = 15;
export const NUDGE_MM = 10;

const rad = (d) => (d * Math.PI) / 180;
const norm = (d) => ((d % 360) + 360) % 360;
const angle = (a, b) => Math.abs((((a - b) % 360) + 540) % 360 - 180);

/** pose `b`, given in the frame of pose `a`, in the plan's frame */
export function compose(a, b) {
  const c = Math.cos(rad(a[2])), sn = Math.sin(rad(a[2]));
  return [a[0] + c * b[0] - sn * b[1], a[1] + sn * b[0] + c * b[1], norm(a[2] + b[2])];
}

/** pose `b` in the frame of pose `a` */
export function relative(a, b) {
  const c = Math.cos(rad(a[2])), sn = Math.sin(rad(a[2])), dx = b[0] - a[0], dy = b[1] - a[1];
  return [c * dx + sn * dy, -sn * dx + c * dy, b[2] - a[2]];
}

function inverse(t) {
  const c = Math.cos(rad(t[2])), sn = Math.sin(rad(t[2]));
  return [-(c * t[0] + sn * t[1]), sn * t[0] - c * t[1], -t[2]];
}

const tidy = (p) => [Math.round(p[0] * 10) / 10, Math.round(p[1] * 10) / 10, Math.round(norm(p[2]) * 100) / 100];

/**
 * Where a moved piece lands. `pose`: its start after the move; `rel`: its end in its own frame;
 * `pieces`: the drawn pieces of the last build (pose, end); `skip`: its index; `width`: track width.
 * Returns {pose, snapped}: snapped when it caught a connector or a parallel piece.
 */
export function snap(pose, rel, pieces, skip, width, reach = 1) {
  const end = compose(pose, rel);
  let best = null;
  const take = (d, p) => { if (!best || d < best.d) best = { d, pose: p }; };
  pieces.forEach((p, j) => {
    if (j === skip) return;
    let d = Math.hypot(p.end[0] - pose[0], p.end[1] - pose[1]);
    if (d < SNAP_MM * reach && angle(p.end[2], pose[2]) < SNAP_DEG) take(d, p.end);
    d = Math.hypot(p.pose[0] - end[0], p.pose[1] - end[1]);
    if (d < SNAP_MM * reach && angle(p.pose[2], end[2]) < SNAP_DEG) take(d, compose(p.pose, inverse(rel)));
    if (angle(p.pose[2], pose[2]) < SNAP_DEG) {
      const r = relative(p.pose, pose);
      for (const side of [1, -1]) {
        d = Math.hypot(r[0], r[1] - side * width);
        if (d < BESIDE_MM * reach) take(d + 1, compose(p.pose, [0, side * width, 0])); // ends first, then beside
      }
    }
  });
  if (best) return { pose: tidy(best.pose), snapped: true };
  return { pose: tidy([Math.round(pose[0] / GRID_MM) * GRID_MM, Math.round(pose[1] / GRID_MM) * GRID_MM, pose[2]]), snapped: false };
}

/** the background: mowed-lawn stripes 50 cm wide and the 10 cm grid (1 m lines stronger), all in
 * plan units so they zoom and pan with the track; it reaches 50 m past the drawing on every side */
export function grid(minx, miny, w, h) {
  const minor = s("pattern", { id: "tp-grid-minor", patternUnits: "userSpaceOnUse", width: 100, height: 100 },
    s("path", { class: "tp-grid-line", d: "M100,0H0V100" }));
  const major = s("pattern", { id: "tp-grid-major", patternUnits: "userSpaceOnUse", width: 1000, height: 1000 },
    s("rect", { width: 1000, height: 1000, fill: "#3b7f37" }), s("rect", { x: 500, width: 500, height: 1000, fill: "#438a3e" }),
    s("rect", { width: 1000, height: 1000, fill: "url(#tp-grid-minor)" }),
    s("path", { class: "tp-grid-major", d: "M1000,0H0V1000" }));
  const far = 50000;
  return [s("defs", {}, minor, major),
    s("rect", { x: minx - far, y: miny - far, width: w + 2 * far, height: h + 2 * far, fill: "url(#tp-grid-major)", class: "tp-grid" })];
}

/**
 * Drag pieces on the plan with a mouse, a pen or a finger. A press that does not move is a click.
 * onClick(i); onDrop(i, dx, dy) with the move in plan mm (y up).
 */
export function draggable(svg, { onClick, onDrop }) {
  let drag = null;
  const toPlan = (ev) => {
    const p = new DOMPoint(ev.clientX, ev.clientY).matrixTransform(svg.getScreenCTM().inverse());
    return [p.x, -p.y];
  };
  svg.addEventListener("pointerdown", (ev) => {
    const g = ev.target.closest?.(".tp-piece");
    if (!g || ev.button > 0) return;
    drag = { i: Number(g.dataset.i), g, from: toPlan(ev), px: [ev.clientX, ev.clientY], moved: false };
    try { svg.setPointerCapture(ev.pointerId); } catch { /* synthetic event: no capture */ }
  });
  svg.addEventListener("pointermove", (ev) => {
    if (!drag) return;
    if (!drag.moved && Math.hypot(ev.clientX - drag.px[0], ev.clientY - drag.px[1]) < 5) return;
    drag.moved = true;
    const [x, y] = toPlan(ev);
    drag.d = [x - drag.from[0], y - drag.from[1]];
    drag.g.setAttribute("transform", `translate(${drag.d[0]} ${-drag.d[1]})`);
    drag.g.classList.add("dragging");
  });
  const end = (ev, cancel) => {
    if (!drag) return;
    const d = drag;
    drag = null;
    if (svg.hasPointerCapture?.(ev.pointerId)) svg.releasePointerCapture(ev.pointerId);
    if (!d.moved) { if (!cancel) onClick(d.i); return; }
    d.g.classList.remove("dragging");
    if (cancel) { d.g.removeAttribute("transform"); return; }
    onDrop(d.i, d.d[0], d.d[1]);
  };
  svg.addEventListener("pointerup", (ev) => end(ev, false));
  svg.addEventListener("pointercancel", (ev) => end(ev, true));
}

/**
 * Zoom and pan the plan: the wheel (or a trackpad pinch) zooms on the pointer, dragging the
 * background pans, two fingers pinch. `get()` returns the viewBox [x, y, w, h] in use, `set(vb)`
 * applies one. Pieces keep their own drag (draggable): only presses off a piece pan.
 */
export function zoomable(svg, { get, set }) {
  const at = (ev) => new DOMPoint(ev.clientX, ev.clientY).matrixTransform(svg.getScreenCTM().inverse());
  svg.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const p = at(ev);
    zoomAt(get(), set, p.x, p.y, Math.exp(ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0015)));
  }, { passive: false });
  const pts = new Map();
  let pan = null;
  svg.addEventListener("pointerdown", (ev) => {
    if (ev.target.closest?.(".tp-piece") || ev.button > 0) return;
    pts.set(ev.pointerId, [ev.clientX, ev.clientY]);
    try { svg.setPointerCapture(ev.pointerId); } catch { /* synthetic event */ }
    pan = { vb: get(), scale: 1 / svg.getScreenCTM().a, pts: new Map(pts) };
  });
  svg.addEventListener("pointermove", (ev) => {
    if (!pan || !pts.has(ev.pointerId)) return;
    pts.set(ev.pointerId, [ev.clientX, ev.clientY]);
    const [x, y, w, h] = pan.vb;
    if (pts.size === 1 && pan.pts.size === 1) {
      const [x0, y0] = [...pan.pts.values()][0], [x1, y1] = [...pts.values()][0];
      set([x - (x1 - x0) * pan.scale, y - (y1 - y0) * pan.scale, w, h]);
    } else if (pts.size === 2 && pan.pts.size === 2) {
      const [a0, b0] = [...pan.pts.values()], [a1, b1] = [...pts.values()];
      const f = Math.hypot(a0[0] - b0[0], a0[1] - b0[1]) / (Math.hypot(a1[0] - b1[0], a1[1] - b1[1]) || 1);
      const mid = at({ clientX: (a0[0] + b0[0]) / 2, clientY: (a0[1] + b0[1]) / 2 });
      set(pan.vb); // from where the pinch started
      zoomAt(pan.vb, set, mid.x, mid.y, f);
    }
  });
  const end = (ev) => {
    pts.delete(ev.pointerId);
    pan = pts.size ? { vb: get(), scale: 1 / svg.getScreenCTM().a, pts: new Map(pts) } : null;
  };
  svg.addEventListener("pointerup", end);
  svg.addEventListener("pointercancel", end);
}

/** zoom the viewBox `vb` by factor `f` (>1 = out) around the point (px, py) */
export function zoomAt(vb, set, px, py, f) {
  const [x, y, w, h] = vb;
  const k = Math.min(Math.max(f, 50 / w), 60000 / w); // between ~5 cm and 60 m across
  set([px - (px - x) * k, py - (py - y) * k, w * k, h * k]);
}
