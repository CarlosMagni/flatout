"""Every tunable of the add-on, in one dataclass, saved to <RaceLab data>/addons/imu_fusion.json."""

from __future__ import annotations

import json
import math
import os
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

# the data folder of the RaceLab that started this program (RACELAB_DATA_DIR), else ~/.racelab
PATH = Path(os.environ.get("RACELAB_DATA_DIR") or Path.home() / ".racelab").expanduser() / "addons" / "imu_fusion.json"


@dataclass
class Params:
    # node id -> RaceLab slot (0..5); axis signs per node: [ax, ay, az, gx, gy, gz], each +1 or -1
    node_slots: dict[str, int] = field(default_factory=lambda: {str(i): i - 1 for i in range(1, 7)})
    axis_signs: dict[str, list[int]] = field(default_factory=dict)
    # node -> its chip's vertical (gravity at rest on the track, any length, after axis_signs). A chip is glued: it reads
    # the same within 1 degree at every stop, so a car that starts again without standing first knows it. Not given:
    # learnt the first time the car stands (until then a tilted chip reads a part of gravity as acceleration)
    mounts: dict[str, list[float]] = field(default_factory=dict)
    # conversion (MPU-6050 at +-4 g / +-500 deg/s)
    accel_lsb: float = 8192.0
    gyro_lsb: float = 65.5
    still_gyro_rad_s: float = 0.1     # gyro norm under this = standing (with no throttle)
    still_accel_ms2: float = 1.5      # |a| within this of 1 g = standing
    still_min_s: float = 0.5
    bias_tau_s: float = 2.0           # gyro bias learning time constant
    # EKF [s, v, gyro z bias]
    accel_sigma: float = 1.0          # m/s per sqrt(s), process noise on the speed (white acceleration, any step size)
    pos_walk: float = 0.1             # m per sqrt(s), what the model leaves out (lane ratio, map error)
    bias_walk: float = 0.002          # rad/s per sqrt(s)
    ax_gain: float = 1.0              # 0 = pure constant speed; 1 = the forward accel moves the speed between measurements
    gyro_sigma: float = 0.03          # rad/s
    ay_sigma: float = 2.0             # m/s², lower weight than the gyro
    kappa_rel_err: float = 0.05       # map curvature error (share): inflates both noises in curves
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
    v_max: float = 4.5                # m/s, no car goes faster on this kind of track (speeds are capped here)
    # a car with an IMU: the particle filter on (s, v) of locator.py says where it is
    pf_n: int = 2000                  # particles per car (0.1 ms a step: 0.5 % of a core per car)
    pf_seed: int = 0                  # of the particles' random draws (a replay with the same seed gives the same result)
    pf_hz: float = 50.0               # at most this many steps per second (the samples in between are skipped)
    kappa_smooth_m: float = 0.2       # the map's curvature is averaged over this length (a car's yaw sets in over its own)
    yaw_lag_m: float = 0.10           # a car is towed by its guide: the body turns this much track after the guide does.
                                      # Set so that the position has no bias at the CU's line (2026-12-21, four cars:
                                      # 9 cm short without it, 1 cm with it)
    pf_yaw_sigma: float = 0.08        # rad/s, gyro against v * kappa: a floor ...
    pf_yaw_rel: float = 0.37          # ... plus this share of the yaw rate (slides, the real radius driven)
    pf_outlier: float = 0.035         # likelihood floor: one sample that fits nothing does not kill a hypothesis
    pf_tau_s: float = 0.05            # the gyro counts as one independent measurement per this many seconds
    pf_accel_sigma: float = 0.6       # m/s per sqrt(s): how far the speed may wander from the integrated acceleration
                                      # (at 2.0 the place stood still before each curve, the hypotheses that reached it
                                      # without a turn being dropped: 25 cm late at the entry in the median, now 6)
    pf_model_tau_s: float = 0.3       # the speed is pulled to the speed model's (lap profile / motor) with this time constant; 0 = no pull
    pf_bot_model: int = 0             # 1 = a bot's speed is pulled to the motor model's (its throttle is known). Off: on
                                      # the real cars it put the bots half a metre off at the line (a linear motor they are not)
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
    lane_min_kappa: float = 1.0       # 1/m, only curves tighter than this tell the lane
    lane_min_omega: float = 1.0       # rad/s
    lane_tau_s: float = 0.3
    lane_min_curve_s: float = 0.2
    lane_vote_rate: float = 3.0       # IMU radius vote: log-odds per second of curve at full evidence
    # ... for a car with a locator, per pass of a curve instead (the per-sample ratio is too noisy to tell 5 cm):
    # sum |a_y| / sum w² over the pass = the radius driven, against the two lanes' radii there, less the car's own
    # offset (its sensor is not on the guide: learnt from a left and a right curve, whose mean is the centre's)
    lane_pass_omega: float = 2.6      # rad/s (150 deg/s): the pass is the stretch turning faster than this ...
    lane_pass_min: int = 25           # ... of at least this many samples
    lane_vote_pass: float = 5.0       # log-odds per pass at one lane offset of evidence ...
    lane_pass_keep: float = 0.3       # ... added to this share of what was believed before (a car may have changed lane
                                      # at the changer before the curve: one clear pass must be able to say so)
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
    off_silence_s: float = 1.0        # no IMU sample for this long = off (a shorter cut: a braid bounce, the car coasts on) ...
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
                elif k == "mounts":
                    v = {str(a): [float(x) for x in b] for a, b in v.items()}
                    if any(len(b) != 3 or not all(map(math.isfinite, b)) or b[2] <= 0 for b in v.values()):
                        raise ValueError("mounts: [x, y, z] per node, z up")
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
    p = Params()
    try:
        p.update(json.loads(path.read_text()))
    except (OSError, ValueError, TypeError):
        pass
    return p


def save(p: Params, path: Path = PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(p), indent=1))
