"""Every tunable of the add-on, in one dataclass, saved to <RaceLab data>/addons/imu_fusion.json."""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# the data folder of the RaceLab that started this program (RACELAB_DATA_DIR), else ~/.racelab
PATH = Path(os.environ.get("RACELAB_DATA_DIR") or Path.home() / ".racelab").expanduser() / "addons" / "imu_fusion.json"


@dataclass
class Params:
    # for a node whose car has no calibration sheet (docs/calibration.md): its RaceLab slot (0..5), its axis signs
    # ([ax, ay, az, gx, gy, gz], each +1 or -1)
    node_slots: dict[str, int] = field(default_factory=lambda: {str(i): i - 1 for i in range(1, 7)})
    axis_signs: dict[str, list[int]] = field(default_factory=dict)
    # conversion (MPU-6050 at +-4 g / +-500 deg/s)
    accel_lsb: float = 8192.0
    gyro_lsb: float = 65.5
    still_gyro_rad_s: float = 0.1     # gyro norm under this = standing (with no throttle)
    still_accel_ms2: float = 1.5      # |a| within this of 1 g = standing
    still_min_s: float = 0.5
    bias_tau_s: float = 2.0           # gyro bias learning time constant
    acc_stuck: int = 1                # a sample with an acceleration at the end of its range is not heard: the accelerometer is stuck there; 0: heard, and
                                      # the car told standing, or flying, for as long, as until 2026-12-26. It goes with `mute_line` 2: at 1 a car that
                                      # drives unheard so is told where its driver's pace takes it, and believed (0.6 for 4 s, 1 to 3 m wrong)
    acc_zero_s: float = 1.5           # s, how long the acceleration is looked at after each start of a chip: a zero found off by 1 or 2 g is put back
                                      # until the next start (needs the car's sheet); 0: never, as until 2026-12-26
    # EKF [s, v, gyro z bias]
    accel_sigma: float = 1.0          # m/s per sqrt(s), process noise on the speed (white acceleration, any step size)
    pos_walk: float = 0.1             # m per sqrt(s), what the model leaves out (lane ratio, map error)
    bias_walk: float = 0.002          # rad/s per sqrt(s)
    ax_gain: float = 1.0              # 0 = pure constant speed; 1 = the forward accel moves the speed between measurements
    gyro_sigma: float = 0.03          # rad/s
    gate_sigma: float = 6.0           # IMU innovations beyond this many sigmas are skipped
    # per-car IMU filtering (vibration.py): a low-pass whose cut-off, between min and max, follows each car's
    # vibration so that about this much noise is left; that noise also lowers the IMU's weight for that car
    imu_hz: float = 100.0             # the node's sample rate (it averages 500 Hz readings by 5)
    yaw_fc_min: float = 4.0
    yaw_fc_max: float = 28.0
    yaw_noise: float = 0.02           # rad/s
    acc_fc_min: float = 2.0
    acc_fc_max: float = 22.0
    acc_noise: float = 0.3            # m/s²
    vib_tau_s: float = 2.0            # how fast a car's vibration level is learnt
    init_speed: float = 1.5           # m/s before anything is known
    still_vib_ms2: float = 0.2        # a car whose acceleration shakes less than this (fast noise, ~0.1 s) is not moving:
                                      # measured 0.02-0.03 m/s² standing, over 0.6 as soon as the motor turns
    v_max: float = 6.0                # m/s, no car goes faster on this kind of track (speeds are capped here; 4.84 seen)
    # a car with an IMU: the particle filter on (s, v) of locator.py says where it is
    pf_n: int = 2000                  # particles per car (0.1 ms a step: 0.5 % of a core per car)
    pf_seed: int = 0                  # of the particles' random draws (a replay with the same seed gives the same result)
    pf_hz: float = 50.0               # at most this many steps per second (the samples in between are skipped)
    grid: int = 1                     # the exact filter of grid.py says where an IMU car is; 0: the particles of locator.py, as until 2026-12-22
    motor: int = 1                    # a bot's motor (its sheet) tells its speed on a straight and what it did in a hole of the samples;
                                      # 0: as until 2026-12-23. Read at every sample: it can be turned while the cars drive
    ear: int = 2                      # on a track and for a car it was taught (ear.py), the network ... 1: says where the car is; 2: says it together
                                      # with the grid (GridLocator.with_ear); 3: the same, but a bot whose motor the grid hears (`motor`) keeps the
                                      # grid's place, and only its lane is told by both: for a network that never heard the bots of the day.
                                      # 0: the locator alone. It can be turned while the cars drive
    tow_m: float = 0.12               # the guide tows the body, whose rear axle is this far behind it (trackmap.towed)
    pf_yaw_sigma: float = 0.08        # rad/s, gyro against v * kappa: a floor ...
    pf_yaw_rel: float = 0.37          # ... plus this share of the yaw rate (slides, the real radius driven)
    pf_ay_sigma: float = 1.5          # m/s², sideways acceleration against v² * kappa of the slot: a floor ...
    pf_ay_rel: float = 0.25           # ... plus this share of it (slides, a body that leans)
    pf_outlier: float = 0.035         # likelihood floor: one sample that fits nothing does not kill a hypothesis
    pf_tau_s: float = 0.05            # the gyro counts as one independent measurement per this many seconds
    pf_accel_sigma: float = 0.20      # m/s per sqrt(s): how far the speed may wander from the integrated acceleration. Doubt costs
    # place: at the end of a straight the particles ahead of the car die in the turn it has not reached yet, those behind
    # stay (Audi, 2026-12-22, start of the U after the pits: told 47 cm late with 0.6, 19 with 0.25, 14 with 0.15). Too
    # little, and a car put back is told in a wrong place more often. 0.20: better at the turns and at the CU's line, no
    # worse elsewhere (2 days, 2 seeds). Tried with it and dropped: adding the 0.1 to 0.2 m/s² the forward acceleration
    # seems to miss on a driving car: turns told less late, but 2 to 5 cm further off at the CU's line
    pf_lost_fit: float = 0.1          # the gyro fits no hypothesis any more (mean likelihood under this ...
    pf_lost_s: float = 0.15           # ... averaged over this long): ...
    pf_lost_share: float = 0.3        # ... this share of them, per pf_lost_s, restart where the gyro fits (see Locator._reseed)
    pf_turn_rad_s: float = 1.0        # a yaw rate above this is a curve
    coast_decel: float = 4.0          # m/s², a car whose power is cut slows down this fast
    boot_s: float = 0.21              # a node is this long back on the air after its power returns: of a silence, only
                                      # the rest was without power (a braid bounce is 20 ms, not 230)
    putback_sigma_m: float = 1.5      # a car back after a crash is put back this close (std dev) to where it left ...
    putback_any: float = 0.3          # ... or, with this probability, anywhere on the track
    overdue_laps: float = 1.5         # no IMU: no crossing after this many times the last lap = not where the model says
    # absolute fixes
    fix_sigma_m: float = 0.01         # a CU crossing is the ground truth: near-certain, never gated
    fix_delay_s: float = 0.03         # CU crossing -> event on the clock
    fix_jitter_s: float = 0.02
    camera_sigma_m: float = 0.08
    camera_v_sigma: float = 0.3
    # speed model between fixes
    model_sigma_bot: float = 0.5      # m/s, trust in the motor model (a bot's throttle)
    model_sigma_human: float = 0.6    # m/s, trust in the lap-time profile
    model_tau_s: float = 0.05        # the model counts as one measurement per this many seconds
    min_move_throttle: float = 5.0    # a throttle under this does not drive a car (it brakes): the motor model's speed is 0
    bot_gain0: float = 1.0            # starting gain of the motor model (learnt per car at each fix)
    gain_alpha: float = 0.5
    profile_bins: int = 48
    profile_alpha: float = 0.7        # share of the lap-time correction applied at each fix
    profile_imu_alpha: float = 0.02   # per IMU sample, the EKF speed refines the profile
    lost_laps: float = 3.0            # a human with no fix and no IMU for this many laps is dropped
    # lane
    # a car with an IMU: its lane is part of its locator's particles; how many of them change lane at a changer
    lane_change_human: float = 0.08   # a driver's hand is not known: 17 % do at the 4.5 m changer, 6 to 8 % at the others
    # (0.15 left the lane "not known" after every changer: 9 to 14 points fewer lanes told right, 3 seeds, 2026-12-21)
    lane_change_asked: float = 0.9    # a bot that asked for it
    lane_change_unasked: float = 0.02  # a bot that did not
    # any other car: log-odds, set by what is known of it
    lane_vote_merge: float = 6.0      # log-odds set by a merge (a narrowing puts every car on one lane)
    lane_vote_changer: float = 4.0    # log-odds set by a bot's lane change at a changer
    lane_vote_camera: float = 6.0     # log-odds set by a camera lane
    lane_vote_cu: float = 6.0         # log-odds set by the CU's finish-line sensor (our hw8 firmware: `cu_lane`)
    cu_sensor_a_lane: int = 2         # the map lane of the CU's sensor A (0 or 1); 2 = learn it from the other sources
    lane_llr_max: float = 6.0         # votes saturate here (the last say stays reversible)
    lane_llr_hyst: float = 2.0        # the published lane flips only past this log-odds, else it is "unknown"
    lane_armed_hold_s: float = 2.5    # a bot's lane request counts for the next changer this long
    # off the track
    impact_ms2: float = 20.0          # a jolt (high-passed |a|, gravity and slow moves removed) above this = off ...
    impact_k: float = 8.0             # ... and above this many times the car's own vibration (a shaky car: higher)
    impact_hold_s: float = 0.0        # ... for this long while the IMU keeps streaming. 0 = a jolt alone is never "off":
                                      # of 300 jolts recorded on real cars 249 were no crash (a hard launch, a knock, a joint),
                                      # and a bot stops for an off car. A real deslot cuts the node's power: the silence tells
    # no IMU sample for this long = off (a shorter cut: a braid bounce, the car coasts on). Over the 1.00 to 1.08 s a node
    # with a firmware older than 2026-12-22 takes to start its silent sensor again (58 times in 7 sessions of that day, 3
    # reboots in that range): at 1.0 a car that drove on was told off for an instant, and its bot started carefully again.
    # With every node updated (that hole is then 20 ms) it can go back to 1.0 ...
    off_silence_s: float = 1.1
    tumble_s: float = 0.4             # ... for a car that rolled or pitched over 3.5 rad/s in its last half second: it lies where it was last heard. Of the silences
                                      # that began so, 362 lasted over 1.1 s and 69 were over by then (2026-12-21 to 26). As much as off_silence_s: like any other
    mute_line: int = 2                # a hand-driven car whose sensor alone is silent drives, it is not off: 1: one the CU sees cross the line after its last
                                      # sample, as until 2026-12-26; 2: and one it sees again and again in its silences, unless it tumbled as it was last heard;
                                      # 0: only if it had been silent for off_silence_s at the line, as until 2026-12-23
    cut_stays: int = 1                # after a short circuit (the CU cuts all the rails for 7 s) a car is looked for where it rolled out first, and believed as
                                      # soon as it is sure enough; 0: as one that went off and was put back by hand, after its first turn, as until 2026-12-26
    silent_forget_s: float = 10.0     # the confidence of a silent car's place falls to 0 over this long: after that it
                                      # was most likely picked up or moved, and nobody should wait behind it
    imu_lost_s: float = 3.0           # ... until this long, then the IMU is simply not there
    imu_active_s: float = 0.3
    publish_hz: float = 20.0
    # clocks and late data (all learnt / automatic; here only for tuning)
    clock_window_s: float = 10.0      # IMU node clock: window of the min(arrival - node time) offset estimate
    cu_clock_window_s: float = 120.0  # same for the CU's cu_ts (crossings are rare)
    link_latency_s: float = 0.002     # smallest radio / serial delay, contained in that minimum, subtracted again
    hist_window_s: float = 0.5        # history kept per car: a measurement inside it is replayed exactly
    late_speed_rel: float = 0.2       # older than the history: a position's sigma grows by this share of v per second of age
    late_tau_s: float = 0.5           # ... any other kind: sigma x (1 + age / this)
    acc_alpha: float = 0.02           # learnt source accuracy: weight of each normalised innovation
    acc_min: float = 0.5              # the factor on a source's reported sigma stays within [acc_min, acc_max]
    acc_max: float = 4.0
    # confidence of a car's position: 1 at a position std dev <= conf_sigma_hi_m, 0 at >= conf_sigma_lo_m, linear between
    conf_sigma_hi_m: float = 0.02
    conf_sigma_lo_m: float = 1.5

    def update(self, new: dict[str, Any]) -> None:
        """Validate then apply; raises ValueError on an unknown key or a bad value (nothing applied)."""
        known = {f.name: f for f in fields(self)}
        clean: dict[str, Any] = {}
        for k, v in new.items():
            if k not in known:
                raise ValueError(f"unknown parameter {k!r}")
            cur = getattr(self, k)
            if isinstance(cur, dict):
                if not isinstance(v, dict):
                    raise ValueError(f"{k}: an object is expected")
                if k == "node_slots":
                    v = {str(a): int(b) for a, b in v.items()}
                else:
                    v = {str(a): [1 if int(x) >= 0 else -1 for x in b] for a, b in v.items()}
                    if any(len(b) != 6 for b in v.values()):
                        raise ValueError("axis_signs: 6 signs per node")
            else:
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                    raise ValueError(f"{k}: a finite number is expected")
                v = type(cur)(v)
                if v < 0 or (k in ("accel_lsb", "gyro_lsb", "publish_hz", "profile_bins", "pf_hz", "v_max", "coast_decel") and v <= 0):
                    raise ValueError(f"{k}: out of range")
            clean[k] = v
        for k, v in clean.items():
            setattr(self, k, v)

    def conf(self, sigma_m: float) -> float:
        """The one mapping from the position standard deviation (m) to the published confidence 0..1."""
        hi, lo = self.conf_sigma_hi_m, max(self.conf_sigma_lo_m, self.conf_sigma_hi_m + 1e-9)
        return max(0.0, min(1.0, (lo - sigma_m) / (lo - hi)))

    def signs(self, node: int) -> list[int]:
        return self.axis_signs.get(str(node)) or [1] * 6


def load(path: Path = PATH) -> Params:
    """The saved settings over the defaults. A setting of an older version that is gone is skipped, not the others."""
    p = Params()
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        return p
    for k, v in saved.items() if isinstance(saved, dict) else ():
        try:
            p.update({k: v})
        except (ValueError, TypeError) as e:
            log.warning("setting %s ignored: %s", k, e)
    return p


def save(p: Params, path: Path = PATH) -> None:
    """Only what was changed: a file with every value froze the defaults of the day it was written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    d = asdict(Params())
    path.write_text(json.dumps({k: v for k, v in asdict(p).items() if v != d[k]}, indent=1))
