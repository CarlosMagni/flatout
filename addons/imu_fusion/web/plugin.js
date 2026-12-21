// "Tracking without a camera" in RaceLab's Settings: under its switch, the position sources it uses
// (settings.under.imu, docs/api.md "Writing a plugin"). Everything comes from RaceLab's state: the CU link, the
// radio devices (state.radio: the cars' IMU nodes) and the Camera extension (state.plugins).
const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
const RING = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/></svg>';
const CSS = `
.imu-sources { margin: 0; padding: 0; list-style: none; }
.imu-sources li { display: grid; grid-template-columns: 22px 1fr auto; gap: 10px; align-items: center; padding: 10px 0;
  border-bottom: 1px solid var(--line); }
.imu-sources svg { width: 18px; height: 18px; stroke: currentColor; fill: none; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.imu-sources .on svg { color: var(--go); } .imu-sources .off svg { color: var(--text-3); }
.imu-sources .why { display: block; color: var(--text-2); font-size: 12.5px; }
.imu-tag { font-size: 12px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--line-2); color: var(--text-2); white-space: nowrap; }
.imu-sources .on .imu-tag { color: var(--go); border-color: rgba(48, 209, 88, .4); }
.imu-more { margin: 10px 0 0; font-size: 12.5px; color: var(--text-2); }
.imu-more button { background: none; border: 0; padding: 0; min-height: 44px; color: var(--info); text-decoration: underline; cursor: pointer; font: inherit; }
`;

export default function register(ui) {
  ui.texts({
    en: {
      "src.title": "Position sources",
      "src.cu": "Passes over the line",
      "src.cu_why": "from the CU, always there",
      "src.cu_none": "no CU connected",
      "src.imu": "IMU",
      "src.imu_car": "Car {n} · {name}, by radio (ESP32 no. {node})",
      "src.imu_car_plain": "Car {n}, by radio (ESP32 no. {node})",
      "src.imu_none": "no car sensor heard by the radio",
      "src.imu_no_hub": "no radio hub plugged in",
      "src.camera": "Camera",
      "src.camera_on": "the Camera extension is on",
      "src.camera_off": "the Camera extension is off",
      "tag.used": "used",
      "tag.absent": "absent",
      "tag.off": "off",
      "tag.car": "1 car",
      "tag.cars": "{n} cars",
      "tag.none": "none",
      "more": "for the signal and the updates of the sensors.",
      "open": "See the radio devices",
      "garage": "See the cars' profiles",
      "garage_more": "grip and speed in corners, measured from these sensors.",
    },
    fr: {
      "src.title": "Sources de position",
      "src.cu": "Passages sur la ligne",
      "src.cu_why": "par la CU, toujours là",
      "src.cu_none": "pas de CU connectée",
      "src.imu": "IMU",
      "src.imu_car": "Voiture {n} · {name}, par radio (ESP32 n°{node})",
      "src.imu_car_plain": "Voiture {n}, par radio (ESP32 n°{node})",
      "src.imu_none": "aucun capteur de voiture entendu par la radio",
      "src.imu_no_hub": "pas de hub radio branché",
      "src.camera": "Caméra",
      "src.camera_on": "l'extension Caméra est allumée",
      "src.camera_off": "l'extension Caméra est éteinte",
      "tag.used": "utilisée",
      "tag.absent": "absente",
      "tag.off": "éteinte",
      "tag.car": "1 voiture",
      "tag.cars": "{n} voitures",
      "tag.none": "aucune",
      "more": "pour le signal et les mises à jour des capteurs.",
      "open": "Voir les appareils radio",
      "garage": "Voir les profils des voitures",
      "garage_more": "adhérence et vitesse en virage, mesurées avec ces capteurs.",
    },
  });

  ui.slot("settings.under.imu", ({ h, t, store, components }) => {
    if (!document.getElementById("imu-sources-css")) document.head.append(h("style", { id: "imu-sources-css", text: CSS }));
    const row = () => {
      const icon = h("span");
      const what = h("span");
      const why = h("span.why");
      const tag = h("span.imu-tag");
      const li = h("li", {}, icon, h("span", {}, what, why), tag);
      return { li, set(on, name, reason, label) {
        li.className = on ? "on" : "off";
        icon.innerHTML = on ? CHECK : RING;
        what.textContent = name;
        why.textContent = reason;
        tag.textContent = label;
      } };
    };
    const cu = row(), imu = row(), cam = row();
    const el = h("div", {},
      h("h3", { text: t("imu.src.title") }),
      h("ul.imu-sources", { "aria-label": t("imu.src.title") }, cu.li, imu.li, cam.li),
      h("p.imu-more", {}, h("button", { type: "button", onclick: () => components.openRadioDrawer() }, t("imu.open")),
        " ", t("imu.more")),
      h("p.imu-more", {}, h("button", { type: "button", onclick: () => { location.hash = "#/garage"; } }, t("imu.garage")),
        " ", t("imu.garage_more")));
    let sig = "";
    return {
      el,
      update(state) {
        const radio = state.radio || {};
        const cars = (radio.devices || []).filter((d) => d.role === "imu-node" && d.slot != null && d.online && d.imu_hz > 0);
        const camera = (state.plugins || []).find((p) => p.id === "camera");
        const linked = state.link?.state === "connected";
        const now = JSON.stringify([linked, cars.map((d) => [d.node, d.slot]), !!radio.hub, !!camera?.on,
          (store.meta?.drivers || []).map((d) => d.name)]);
        if (now === sig) return;
        sig = now;
        cu.set(linked, t("imu.src.cu"), t(linked ? "imu.src.cu_why" : "imu.src.cu_none"), t(linked ? "imu.tag.used" : "imu.tag.absent"));
        const names = cars.map((d) => {
          const name = store.meta?.drivers?.find((x) => x.slot === d.slot)?.name;
          return t(name ? "imu.src.imu_car" : "imu.src.imu_car_plain", { n: d.node, name, node: d.node });
        });
        imu.set(cars.length > 0, t("imu.src.imu"),
          names.length ? names.join(" ; ") : t(radio.hub ? "imu.src.imu_none" : "imu.src.imu_no_hub"),
          cars.length === 1 ? t("imu.tag.car") : cars.length ? t("imu.tag.cars", { n: cars.length }) : t("imu.tag.none"));
        cam.set(!!camera?.on, t("imu.src.camera"), t(camera?.on ? "imu.src.camera_on" : "imu.src.camera_off"),
          t(camera?.on ? "imu.tag.used" : "imu.tag.off"));
      },
      destroy() {},
    };
  });
}
