// The bots plugin's screens: the computer's settings (a drawer, opened from a car's sheet) and the words about what it is
// doing. Who drives each car, STOP and Escape are the core's.
import { openProfileDrawer } from "./drawer.js";
import { texts } from "./texts.js";
import { doing, profileText, short } from "./words.js";

export default function register(ui) {
  ui.texts(texts);
  ui.provide("bots.profile", { open: openProfileDrawer, text: profileText, short, doing });
}
