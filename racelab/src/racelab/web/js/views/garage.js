// The garage: the cars one owns, with a photo cropped to the car (trackloc, the camera add-on, learns
// each car's look from it). Used by the Session screen (panel + driver rows) and the records.
import { h } from "../dom.js";
import { lang, t } from "../i18n.js";
import { refreshMeta, request, store } from "../store.js";
import { Segmented, confirmModal, openDrawer, run, toast } from "../ui/components.js";
import { Compare, calibLine, headline, openPhysics, physicsOf, sourceLine, stateOf } from "./garage-physics.js";

const NAME_MAX = 24;
const NOTES_MAX = 500;
const SCALES = ["1:24", "1:32"];
const PHOTO_PX = 640; // longest side of the stored photo
const PHOTO_CHARS = 880_000; // data URL limit (the server takes 900 kB)
const MIN_CROP = 0.04; // smallest crop side, as a fraction of the photo
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const key = (name) => String(name || "").trim().toLocaleLowerCase();

export const garageCars = () => store.meta?.garage || [];
export const findCar = (name) => garageCars().find((c) => key(c.name) === key(name) && key(name));

// ------------------------------------------------------------ thumbnails

const photos = new Map(); // name key -> Promise<data URL | null>, dropped whenever the garage changes
function photoOf(car) {
  const k = key(car.name);
  if (!photos.has(k)) photos.set(k, request("garage.get", { name: car.name }).then((d) => d.photo || null, () => null));
  return photos.get(k);
}

/** A small <span> showing the car's photo once loaded; null when the garage has no photo for this name. */
export function carThumb(name) {
  const car = findCar(name);
  if (!car?.has_photo) return null;
  const el = h("span.car-thumb", { title: car.name });
  photoOf(car).then((src) => { if (src) el.append(h("img", { src, alt: car.name, loading: "lazy" })); });
  return el;
}

async function changed() {
  photos.clear();
  await refreshMeta().catch(() => {});
}

// ------------------------------------------------------------ panel

export class GaragePanel {
  /** `onChange`: called once the garage list changed (the driver rows repaint their suggestions). */
  constructor(onChange) {
    this.onChange = onChange;
    this.names = h("datalist", { id: "garage-names" });
    this.count = h("span.faint");
    this.box = h("div.garage-list");
    this.el = h("details.drv-extra.roster.garage", { open: true },
      h("summary", {}, h("span", { text: t("garage.title") }), this.count),
      this.box);
    this.render();
  }

  render() {
    const cars = garageCars();
    this.names.replaceChildren(...cars.map((c) => h("option", { value: c.name })));
    this.count.textContent = t("garage.count", { n: cars.length });
    const add = h("button.btn.sm", { type: "button", text: t("garage.add"), onclick: () => this.edit(null) });
    this.box.replaceChildren(
      ...cars.map((c) => {
        const open = h("button.garage-card", { type: "button", title: t("garage.edit", { name: c.name }), onclick: () => this.edit(c) },
          carThumb(c.name) || h("span.car-thumb.empty", { "aria-hidden": "true" }),
          h("span.roster-name", { text: c.name }),
          h("span.faint", { text: [c.scale, c.driver].filter(Boolean).join(" · ") }));
        const del = h("button.icon-btn", { type: "button", title: t("garage.delete", { name: c.name }),
          "aria-label": t("garage.delete", { name: c.name }), onclick: () => this.remove(c), text: "×" });
        return h("div.garage-item", {}, open, del);
      }),
      ...(cars.length ? [] : [h("p.dim.small", { text: t("garage.empty") })]),
      add);
  }

  async remove(car) {
    const ok = await confirmModal({ title: t("garage.delete_title", { name: car.name }), text: t("garage.delete_text"),
      confirmLabel: t("common.remove"), danger: true });
    if (!ok) return;
    try {
      await run("garage.delete", { name: car.name }, t("garage.deleted", { name: car.name }));
    } catch { return; }
    await this.refresh();
  }

  async refresh() {
    await changed();
    this.render();
    this.onChange?.();
  }

  async edit(car) {
    let full = null;
    if (car?.has_photo) full = await request("garage.get", { name: car.name }).catch(() => null);
    const form = new CarForm(car, full?.photo || null);
    openDrawer(car ? t("garage.edit", { name: car.name }) : t("garage.add"), form.el, [
      { label: t("common.save"), primary: true, run: async () => {
        const args = form.value();
        if (!args) return false;
        await run("garage.save", { ...args, replaces: car?.name }, t("garage.saved", { name: args.name }));
        await this.refresh();
      } },
    ]);
  }
}

// ------------------------------------------------------------ the Garage tab

const REFRESH_MS = 15_000; // an add-on writes a car's section without any event: the list is read again now and then

// The cars one owns, in their own tab (asked for on the forum: easier to find than inside Session): one card per
// car with what the measuring add-on knows of it, then the cars compared.
export class GarageView {
  constructor(root) {
    this.panel = new GaragePanel(() => this.show(garageCars()));  // edit / delete / save; its own list stays unmounted
    this.sig = "";
    this.metaRef = store.meta;
    this.invite = h("div");
    this.box = h("div.gcars");
    this.compare = Compare();
    root.append(h("div.screen.garage-page", {},
      h("h1.page", { text: t("nav.garage") }),
      h("p.dim", { text: t("garage.page_hint") }),
      this.invite, this.box,
      h("button.btn.gadd", { type: "button", text: t("garage.add"), onclick: () => this.panel.edit(null) }),
      this.compare.el));
    this.show(garageCars());
    this.timer = setInterval(() => this.poll(), REFRESH_MS);
  }

  async poll() {
    if (document.hidden) return;
    try { this.show(await request("garage.list")); } catch { /* offline: the banner says so */ }
  }

  show(cars) {
    const sig = JSON.stringify([cars, Math.floor(Date.now() / 60_000)]);  // the "updated 5 min ago" moves by the minute
    if (sig === this.sig) return;
    this.sig = sig;
    const none = cars.map(physicsOf).find((sec) => sec && stateOf(sec) === "missing");
    this.invite.replaceChildren(...(none ? [this.inviteBanner(none)] : []));
    this.box.replaceChildren(...cars.map((c) => this.card(c)),
      ...(cars.length ? [] : [h("p.dim.small", { text: t("garage.empty") })]));
    this.compare.update(cars);
  }

  // nothing measures the cars yet: say what it would give and where to get it (Settings > Extensions)
  inviteBanner(sec) {
    const name = sec.source?.name?.[lang] || sec.source?.name?.en || t("gphys.addon");
    return h("div.ginvite", {}, h("div", {}, h("b", { text: t("gphys.invite_title", { name }) }),
      h("p.dim.small", { text: t("gphys.invite_text") })),
      h("a.btn", { href: "#/settings" }, t("gphys.add")));
  }

  card(c) {
    const sec = physicsOf(c), measured = sec?.rev != null;
    const edit = h("button.garage-card", { type: "button", title: t("garage.edit", { name: c.name }), onclick: () => this.panel.edit(c) },
      carThumb(c.name) || h("span.car-thumb.empty", { "aria-hidden": "true" }),
      h("span.gcar-id", {}, h("span.roster-name", { text: c.name }), h("span.faint", { text: [c.scale, c.driver].filter(Boolean).join(" · ") })));
    const del = h("button.icon-btn", { type: "button", title: t("garage.delete", { name: c.name }),
      "aria-label": t("garage.delete", { name: c.name }), onclick: () => this.panel.remove(c), text: "×" });
    return h(`article.gcar${measured ? "" : ".unmeasured"}`, {}, h("div.gcar-head", {}, edit, del),
      sec ? sourceLine(sec) : null,
      calibLine(c),
      measured ? headline(sec) : null,
      measured ? h("button.btn.sm.gcar-more", { type: "button", onclick: () => openPhysics(c) }, t("gphys.more")) : null);
  }

  update() {
    if (this.metaRef !== store.meta) { this.metaRef = store.meta; this.show(garageCars()); }  // a car changed elsewhere
  }

  destroy() { clearInterval(this.timer); }
}

// ------------------------------------------------------------ the form: fields + photo crop

class CarForm {
  constructor(car, photo) {
    this.stored = photo; // the saved photo, kept as it is while the crop is left alone
    this.touched = false;
    this.bmp = null;
    this.rect = { cx: 0.5, cy: 0.5, w: 1, h: 1 }; // the crop, as fractions of the photo
    this.scale = car?.scale || SCALES[1];

    this.name = h("input.input", { type: "text", maxlength: NAME_MAX, autocomplete: "off", value: car?.name || "" });
    this.driver = h("input.input", { type: "text", maxlength: NAME_MAX, autocomplete: "off", value: car?.driver || "", list: "roster-names" });
    this.notes = h("textarea.input", { maxlength: NOTES_MAX, rows: 3 });
    this.notes.value = car?.notes || "";
    this.seg = Segmented(SCALES.map((v) => ({ value: v, label: v })), this.scale, (v) => { this.scale = v; this.seg.set?.(v); }, t("garage.scale"));
    this.file = h("input", { type: "file", accept: "image/*", class: "hidden", onchange: () => this.load(this.file.files[0]) });
    this.canvas = h("canvas.crop-canvas", { width: 360, height: 270, role: "img", "aria-label": t("garage.crop_aria") });
    this.sliders = {
      zoom: this.slider(t("garage.zoom"), 1, 16, 0.1, (v) => this.zoomTo(v)),
      x: this.slider(t("garage.offset_x"), 0, 1, 0.005, (v) => this.move(v, null)),
      y: this.slider(t("garage.offset_y"), 0, 1, 0.005, (v) => this.move(null, v)),
    };
    this.crop = h("div.crop.hidden", {}, this.canvas, h("p.dim.small", { text: t("garage.crop_hint") }),
      this.sliders.zoom.el, this.sliders.x.el, this.sliders.y.el);
    this.pick = h("button.btn.sm", { type: "button", text: t(photo ? "garage.photo_replace" : "garage.photo_add"), onclick: () => this.file.click() });
    this.el = h("div.car-form", {},
      h("label.field", {}, h("span", { text: t("garage.name") }), this.name),
      h("div.field", {}, h("span", { text: t("garage.scale") }), this.seg.el),
      h("div.field", {}, h("span", { text: t("garage.photo") }), h("p.dim.small", { text: t("garage.photo_hint") }), this.pick, this.file, this.crop),
      h("label.field", {}, h("span", { text: t("garage.driver") }), this.driver),
      h("label.field", {}, h("span", { text: t("garage.notes") }), this.notes));
    this.pointer();
    if (photo) this.open(photo).catch(() => {});
  }

  slider(label, min, max, step, onInput) {
    const input = h("input", { type: "range", min, max, step, "aria-label": label });
    input.addEventListener("input", () => onInput(parseFloat(input.value)));
    return { input, el: h("label.field.crop-slider", {}, h("span", { text: label }), input) };
  }

  async load(f) {
    if (!f) return;
    try {
      await this.open(f);
      this.touched = true;
    } catch {
      toast(t("garage.photo_bad"), "error");
    }
  }

  async open(src) { // a File or a data URL
    const blob = typeof src === "string" ? await (await fetch(src)).blob() : src;
    this.bmp = await createImageBitmap(blob);
    this.rect = { cx: 0.5, cy: 0.5, w: 1, h: 1 };
    this.crop.classList.remove("hidden");
    this.draw();
  }

  // the canvas shows the whole photo; the crop rectangle is what is kept
  draw() {
    const { bmp, canvas, rect } = this;
    const k = Math.min(360 / bmp.width, 360 / bmp.height);
    canvas.width = Math.round(bmp.width * k);
    canvas.height = Math.round(bmp.height * k);
    const g = canvas.getContext("2d");
    g.drawImage(bmp, 0, 0, canvas.width, canvas.height);
    const x = (rect.cx - rect.w / 2) * canvas.width, y = (rect.cy - rect.h / 2) * canvas.height;
    const w = rect.w * canvas.width, hh = rect.h * canvas.height;
    g.fillStyle = "rgba(0,0,0,.55)";
    g.beginPath();
    g.rect(0, 0, canvas.width, canvas.height);
    g.rect(x, y, w, hh);
    g.fill("evenodd");
    g.strokeStyle = "#6aa9ff";
    g.lineWidth = 2;
    g.strokeRect(x, y, w, hh);
    this.sliders.zoom.input.value = 1 / Math.max(rect.w, rect.h);
    this.sliders.x.input.value = rect.cx;
    this.sliders.y.input.value = rect.cy;
  }

  fit() { // keep the rectangle inside the photo
    const r = this.rect;
    r.cx = clamp(r.cx, r.w / 2, 1 - r.w / 2);
    r.cy = clamp(r.cy, r.h / 2, 1 - r.h / 2);
  }

  zoomTo(z) {
    const r = this.rect, f = 1 / z / Math.max(r.w, r.h);
    r.w = clamp(r.w * f, MIN_CROP, 1);
    r.h = clamp(r.h * f, MIN_CROP, 1);
    this.edited();
  }

  move(cx, cy) {
    if (cx != null) this.rect.cx = cx;
    if (cy != null) this.rect.cy = cy;
    this.edited();
  }

  edited() { this.touched = true; this.fit(); this.draw(); }

  // drag a rectangle on the photo
  pointer() {
    let from = null;
    const at = (ev) => {
      const b = this.canvas.getBoundingClientRect();
      return [clamp((ev.clientX - b.left) / b.width, 0, 1), clamp((ev.clientY - b.top) / b.height, 0, 1)];
    };
    this.canvas.addEventListener("pointerdown", (ev) => { from = at(ev); this.canvas.setPointerCapture(ev.pointerId); });
    this.canvas.addEventListener("pointermove", (ev) => {
      if (!from) return;
      const [x, y] = at(ev);
      this.rect = { cx: (x + from[0]) / 2, cy: (y + from[1]) / 2, w: Math.max(MIN_CROP, Math.abs(x - from[0])), h: Math.max(MIN_CROP, Math.abs(y - from[1])) };
      this.edited();
    });
    const end = () => { from = null; };
    this.canvas.addEventListener("pointerup", end);
    this.canvas.addEventListener("pointercancel", end);
  }

  // the cropped photo as a JPEG data URL (the saved one as is while the crop was not touched)
  photo() {
    if (!this.bmp) return null;
    if (!this.touched && this.stored) return this.stored;
    const { bmp, rect } = this;
    const sw = rect.w * bmp.width, sh = rect.h * bmp.height;
    const k = Math.min(1, PHOTO_PX / Math.max(sw, sh));
    const out = h("canvas", { width: Math.max(1, Math.round(sw * k)), height: Math.max(1, Math.round(sh * k)) });
    out.getContext("2d").drawImage(bmp, (rect.cx - rect.w / 2) * bmp.width, (rect.cy - rect.h / 2) * bmp.height, sw, sh, 0, 0, out.width, out.height);
    let src = "";
    for (const q of [0.88, 0.75, 0.6, 0.45]) {
      src = out.toDataURL("image/jpeg", q);
      if (src.length <= PHOTO_CHARS) return src;
    }
    throw new Error(t("garage.photo_too_big"));
  }

  value() {
    const name = this.name.value.trim();
    if (!name) { toast(t("garage.name_needed"), "error"); this.name.focus(); return null; }
    try {
      return { name, scale: this.scale, photo: this.photo(), driver: this.driver.value.trim(), notes: this.notes.value.trim() };
    } catch (e) {
      toast(e.message, "error");
      return null;
    }
  }
}
