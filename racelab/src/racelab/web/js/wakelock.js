// Keep the display awake while RaceLab is fullscreen or on the big screen (Screen Wake Lock API).
// Browsers drop the lock when the tab is hidden: it is taken again when the tab comes back.
const wanted = new Set();
let lock = null;

async function sync() {
  const want = (wanted.size > 0 || !!document.fullscreenElement) && document.visibilityState === "visible";
  if (want && !lock && "wakeLock" in navigator) {
    try {
      lock = await navigator.wakeLock.request("screen");
      lock.addEventListener("release", () => { lock = null; });
    } catch {
      lock = null; // refused (battery saver, unsupported browser): the screen may still sleep
    }
  } else if (!want && lock) {
    const held = lock;
    lock = null;
    held.release().catch(() => {});
  }
}

/** keepAwake("bigscreen", true) while a view must stay visible; false when it closes. */
export function keepAwake(reason, on) {
  if (on) wanted.add(reason);
  else wanted.delete(reason);
  sync();
}

document.addEventListener("fullscreenchange", sync);
document.addEventListener("visibilitychange", sync);
