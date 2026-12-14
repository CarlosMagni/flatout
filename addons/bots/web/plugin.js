// The bots plugin's screens: the bots panel on Race, the controllers under the Bots switch in
// Settings, and the profile drawer that Setup's driver rows open. STOP and Escape stay in the core.
import { controllers } from "./controllers.js";
import { openProfileDrawer } from "./drawer.js";
import { botsPanel, profileText } from "./panel.js";
import { texts } from "./texts.js";

export default function register(ui) {
  ui.texts(texts);
  ui.slot("race.panels", botsPanel);
  ui.slot("settings.under.bots", controllers);
  ui.provide("bots.profile", { open: openProfileDrawer, text: profileText });
}
