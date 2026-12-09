"""RaceLab bots extension: the race brain (profile kind "brain") with its pilots (corner speed, MPC, copy of a
reference lap) and the corner-speed profile (kind "corners") with its learning.

RaceLab's core keeps what a bot needs to be safe and to run: the manager (gate, dead man, E-STOP, the link
to the CU), the profile interface, the simple profiles, the learned store. It finds this package through the
"racelab.bots" entry point; importing it registers its kinds in racelab.bots.profiles."""

from racelab.bots.profiles import META, PROFILE_LABELS, PROFILES

from .corners import CornersProfile

PROFILES[CornersProfile.kind] = CornersProfile
PROFILE_LABELS[CornersProfile.kind] = "Corner speed (map)"

from . import brain  # noqa: E402  registers "brain" (after "corners": the UI lists the kinds in this order)

META["pilots"] = brain.pilots_meta  # the race brain's driving models, in the UI's selector order
