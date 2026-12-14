"""RaceLab bots plugin: the race brain (profile kind "brain") with its pilots (corner speed, MPC, copy of a
reference lap), the corner-speed profile (kind "corners") with its learning, and the bots-only commands.

RaceLab's core keeps what a bot needs to be safe and to run: the manager (gate, dead man, E-STOP, the link
to the CU), the driving ops, the profile interface, the simple profiles, the learned store, the reference
laps. Importing this package registers its kinds in racelab.bots.profiles (through the "racelab.bots" entry
point, before the saved profiles load); `register(api)` adds the ops, meta and session types that exist only
while the bots are on."""

from racelab.bots.profiles import PROFILE_LABELS, PROFILES
from racelab.errors import OpError

from .corners import CornersProfile

PROFILES[CornersProfile.kind] = CornersProfile
PROFILE_LABELS[CornersProfile.kind] = "Corner speed (map)"

from . import brain  # noqa: E402  registers "brain" (after "corners": the UI lists the kinds in this order)


def register(api):
    app = api.app

    def bot_profile(args, client):
        """Set a bot slot's driving profile (saved with the settings)."""
        result = app.bots.set_profile(int(args["slot"]), args["profile"])
        app.cfg.bots = app.bots.dump_profiles()
        app._save()
        return result

    def bot_brain(args, client):
        """Ask the race brain of a slot for something (e.g. a pit stop)."""
        app.bots.brain_request(int(args["slot"]), str(args.get("request", "")))

    def bot_params(args, client):
        """Change a bot's live profile parameters in place (everything learned is kept)."""
        return app.bots.set_params(int(args["slot"]), args["params"])

    def references():
        return {"layout": app.cfg.layout, "record": app.cfg.record_references, "references": app.refs.list()}

    def ai_references(args, client):
        """The reference laps of the layout in use (driver, lap ms, date) and the recording setting."""
        return references()

    def ai_reference_delete(args, client):
        """Delete a driver's reference lap on the layout in use."""
        if not app.refs.delete(str(args["driver"])):
            raise OpError("no reference lap for this driver on this layout")
        return references()

    def ai_record(args, client):
        """Record the people's laps as references, or not (saved like the other settings)."""
        app.cfg.record_references = bool(args.get("on"))
        app._save()
        return references()

    for name, fn in {"bot.profile": bot_profile, "bot.brain": bot_brain, "bot.params": bot_params,
                     "ai.references": ai_references, "ai.reference.delete": ai_reference_delete,
                     "ai.record": ai_record}.items():
        api.op(name, fn)
    api.meta("pilots", brain.pilots_meta)  # the race brain's driving models, in the UI's selector order
    api.session_types(["rival", "training"])
