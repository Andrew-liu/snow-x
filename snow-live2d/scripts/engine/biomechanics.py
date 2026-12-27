"""Pure-Math Human Biomechanics Kinematic Motion & Expressive Preset Generator.

Generates anatomically coordinated, character-adaptive PSD2Live 4.1.1 motion clips
(`motion_put`) and mathematically calibrated 7-expression presets (`expression_put` +
WebGL override profiles) for both front-facing (`style="standard"`, e.g. sakura_girl)
and 3/4 tilted / crossed-leg (`style="gentle"`, e.g. dorothy_nostalgia) Live2D rigs.

Key Biomechanical Laws Enforced:
  1. Contrapposto (`WeightShift`, `Sway`, `Idle`, `IdleCute`):
     Pelvis shift/tilt (theta_p) -> opposing thoracic counter-tilt (theta_c = -0.55 * theta_p,
     +80ms lag) -> vestibular head horizon stabilization (theta_h = -0.75 * body_z, +140ms lag)
     -> stance leg anchor vs unweighted knee softening -> trailing arm counterbalance.
  2. Clavicle-Torso-Arm-Wrist Kinematic Chain (`Wave`, `Cheer`, `IdleCute`, `Sway`):
     Arm elevation couples to ribcage lean & breath lift, with strict proximal-to-distal
     phase lag (torso 0ms -> upper arm +70ms -> forearm +140ms -> wrist/hand +210ms),
     smooth anticipation -> action -> micro-overshoot -> settle easing, and anatomically
     safe 2D angular ceilings so sleeves never pinch or fold into rubber noodles.
  3. True Human Hip-Hinge Crouch (`Crouch`):
     Forward torso pitch (ParamBodyAngleY < 0) + vestibular head counter-pitch
     (ParamAngleY > 0) + subtle aligned knee flexion (<= 3.5 deg, ZERO frog-leg bow!)
     + ankle grounding + sweeping arm counterbalance + chest breath.
  4. Living Physiological Idle (`Idle`, 12.0s seamless loop):
     Multi-harmonic breathing, micro-contrapposto sway, fixation-plateau eye saccades,
     and natural asymmetric human blink cadence (guaranteed min EyeOpen == 0.0).
  5. Zero-Bug Calibrated 7 Expressions (`smile`, `angry`, `sleepy`, `sad`, `shy`,
     `surprised`, `gloom`):
     Angry counteracts brow.lid-coupling via EyeOpen ~ 1.28; sleepy zeroes EyeOpen
     with zero EyeForm distortion; surprised opens cleanly without rectangular cutout;
     smile is unmistakably warm and joyful.
"""

from __future__ import annotations

import math
from typing import Any, Callable


# ---------------------------------------------------------------------------
# 1. Character-Adaptive Anatomical 2D Safety Ceilings
# ---------------------------------------------------------------------------

# (min_safe, max_safe) ceilings layered ON TOP OF each model's true param_ranges
# so 2D meshes never fold sleeves, twist 3/4 forearms thin, or bow knees like a frog.
SAFE_CEILINGS: dict[str, dict[str, tuple[float, float]]] = {
    "standard": {
        "ParamAngleX": (-22.0, 22.0),
        "ParamAngleY": (-16.0, 16.0),
        "ParamAngleZ": (-18.0, 18.0),
        "ParamBodyAngleX": (-9.5, 9.5),
        "ParamBodyAngleY": (-9.8, 8.5),
        "ParamBodyAngleZ": (-8.5, 8.5),
        "ParamBodyLean": (-8.5, 8.5),
        "ParamBreath": (0.0, 1.0),
        "ParamSkelUpperBody": (-10.0, 10.0),
        "ParamSkelLowerBody": (-9.0, 9.0),
        "ParamArmRA": (-12.0, 70.0),
        "ParamArmLA": (-12.0, 70.0),
        "ParamArmRB": (-24.0, 40.0),
        "ParamArmLB": (-24.0, 40.0),
        "ParamHandR": (-26.0, 24.0),
        "ParamHandL": (-26.0, 24.0),
        "ParamLegRA": (-5.0, 4.5),
        "ParamLegLA": (-5.0, 4.5),
        "ParamLegRB": (-8.5, 4.5),
        "ParamLegLB": (-8.5, 4.5),
        "ParamFootR": (-6.0, 6.0),
        "ParamFootL": (-6.0, 6.0),
        "ParamSkelCrouch": (0.0, 0.65),
        "ParamSkelWeight": (-0.85, 0.85),
        "ParamSkelHop": (0.0, 0.40),
        "ParamSkelKneesIn": (0.0, 0.35),
    },
    "gentle": {
        "ParamAngleX": (-14.0, 14.0),
        "ParamAngleY": (-12.0, 12.0),
        "ParamAngleZ": (-14.0, 14.0),
        "ParamBodyAngleX": (-6.8, 6.8),
        "ParamBodyAngleY": (-8.8, 6.5),
        "ParamBodyAngleZ": (-6.5, 6.5),
        "ParamBodyLean": (-6.5, 6.5),
        "ParamBreath": (0.0, 1.0),
        "ParamSkelUpperBody": (-6.5, 6.5),
        "ParamSkelLowerBody": (-6.0, 6.0),
        "ParamArmRA": (-10.0, 68.0),
        "ParamArmLA": (-10.0, 44.0),
        "ParamArmRB": (-18.0, 22.0),
        "ParamArmLB": (-18.0, 22.0),
        "ParamHandR": (-22.0, 18.0),
        "ParamHandL": (-22.0, 18.0),
        "ParamLegRA": (-3.0, 2.8),
        "ParamLegLA": (-3.0, 2.8),
        "ParamLegRB": (-5.5, 3.0),
        "ParamLegLB": (-5.5, 3.0),
        "ParamFootR": (-4.0, 4.0),
        "ParamFootL": (-4.0, 4.0),
        "ParamSkelCrouch": (0.0, 0.45),
        "ParamSkelWeight": (-0.60, 0.60),
        "ParamSkelHop": (0.0, 0.25),
        "ParamSkelKneesIn": (0.0, 0.20),
    },
}

# Standard hierarchical kinematic phase lags (seconds)
LAG_THORAX = 0.080    # Ribcage contrapposto trails pelvis
LAG_UPPER_ARM = 0.070 # Upper arm trails torso/clavicle drive
LAG_FOREARM = 0.140   # Forearm trails upper arm (+70ms)
LAG_HAND = 0.210      # Wrist/hand trails forearm (+70ms)
LAG_HEAD = 0.140      # Vestibular head stabilization trails ribcage


# ---------------------------------------------------------------------------
# 2. Pure-Math Smooth Spline, Easing & Phase-Lag Helpers
# ---------------------------------------------------------------------------

def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _smoothstep5(u: float) -> float:
    """C2 quintic smoothstep on [0, 1] with zero 1st & 2nd derivatives at endpoints."""
    u = _clamp(u, 0.0, 1.0)
    return u * u * u * (u * (u * 6.0 - 15.0) + 10.0)


def _bell(t: float, t_start: float, t_peak: float, t_end: float) -> float:
    """C2 smooth asymmetric bell in [0, 1] rising on [t_start, t_peak] and falling on [t_peak, t_end]."""
    if t <= t_start or t >= t_end:
        return 0.0
    if t < t_peak:
        return _smoothstep5((t - t_start) / max(1e-6, t_peak - t_start))
    return 1.0 - _smoothstep5((t - t_peak) / max(1e-6, t_end - t_peak))


def _plateau(t: float, t0: float, t1: float, t2: float, t3: float) -> float:
    """C2 smooth ramp-up [t0, t1], hold 1.0 on [t1, t2], ramp-down [t2, t3]."""
    if t <= t0 or t >= t3:
        return 0.0
    if t < t1:
        return _smoothstep5((t - t0) / max(1e-6, t1 - t0))
    if t <= t2:
        return 1.0
    return 1.0 - _smoothstep5((t - t2) / max(1e-6, t3 - t2))


def _hermite_eval(points: list[tuple[float, float]], t: float, periodic: bool = False, period: float = 1.0) -> float:
    """Evaluate a C1 Catmull-Rom / Fritsch-Carlson monotone-safe Hermite spline through (time, value) knots."""
    n = len(points)
    if n == 0:
        return 0.0
    if n == 1:
        return points[0][1]
    if periodic:
        t = t % period
    if t <= points[0][0]:
        return points[0][1]
    if t >= points[-1][0]:
        return points[-1][1]

    # Locate segment i such that t_i <= t <= t_{i+1}
    lo, hi = 0, n - 2
    while lo < hi:
        mid = (lo + hi) // 2
        if points[mid + 1][0] < t:
            lo = mid + 1
        else:
            hi = mid
    i = lo
    t0, v0 = points[i]
    t1, v1 = points[i + 1]
    dt = max(1e-9, t1 - t0)
    s = (t - t0) / dt

    # Compute Fritsch-Carlson monotone slopes (prevents wild cubic ringing!)
    def _slope(idx: int) -> float:
        if idx == 0:
            if periodic and n >= 3:
                dt_prev = (points[-1][0] - points[-2][0])
                dt_next = (points[1][0] - points[0][0])
                m_prev = (points[-1][1] - points[-2][1]) / max(1e-9, dt_prev)
                m_next = (points[1][1] - points[0][1]) / max(1e-9, dt_next)
                if m_prev * m_next <= 0.0:
                    return 0.0
                return 2.0 * m_prev * m_next / (m_prev + m_next)
            return 0.0
        if idx == n - 1:
            if periodic and n >= 3:
                return _slope(0)
            return 0.0
        m_prev = (points[idx][1] - points[idx - 1][1]) / max(1e-9, points[idx][0] - points[idx - 1][0])
        m_next = (points[idx + 1][1] - points[idx][1]) / max(1e-9, points[idx + 1][0] - points[idx][0])
        if m_prev * m_next <= 0.0:
            return 0.0
        return 2.0 * m_prev * m_next / (m_prev + m_next)

    m0 = _slope(i)
    m1 = _slope(i + 1)
    s2 = s * s
    s3 = s2 * s
    h00 = 2.0 * s3 - 3.0 * s2 + 1.0
    h10 = s3 - 2.0 * s2 + s
    h01 = -2.0 * s3 + 3.0 * s2
    h11 = s3 - s2
    return h00 * v0 + h10 * dt * m0 + h01 * v1 + h11 * dt * m1


def _blink_curve(t: float, blink_times: list[float]) -> float:
    """Asymmetric human blink curve in [0.0, 1.0]: 70ms close -> 35ms shut hold -> 150ms open."""
    val = 1.0
    for tb in blink_times:
        dt = t - tb
        if -0.075 <= dt <= 0.190:
            if dt < 0.0:
                # Rapid upper-lid drop (70ms)
                u = (dt + 0.075) / 0.075
                v = 1.0 - _smoothstep5(u)
            elif dt <= 0.035:
                # True sealed closed-eye hold (35ms at exact 0.0!)
                v = 0.0
            else:
                # Gentle smooth lid lift (155ms)
                u = (dt - 0.035) / 0.155
                v = _smoothstep5(u)
            if v < val:
                val = v
    return val


def _clamp_param(
    param: str,
    value: float,
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
    apply_safe_ceiling: bool = True,
) -> float:
    """Strictly clamp value inside both model param_ranges and anatomical safety ceilings."""
    v = float(value)
    if apply_safe_ceiling:
        ceil_map = SAFE_CEILINGS.get(style, SAFE_CEILINGS["standard"])
        if param in ceil_map:
            slo, shi = ceil_map[param]
            v = _clamp(v, slo, shi)
    if param in param_ranges:
        pmin, _pdef, pmax = param_ranges[param]
        v = _clamp(v, float(pmin), float(pmax))
    return v


def _sample_curve(
    param: str,
    fn: Callable[[float], float],
    duration: float,
    sample_times: list[float],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
    force_exact_loop: bool = True,
    apply_safe_ceiling: bool = True,
) -> dict[str, Any]:
    """Sample a smooth analytical/Hermite function into PSD2Live `motion_put` LINEAR keys."""
    keys: list[dict[str, Any]] = []
    first_val: float | None = None
    last_idx = len(sample_times) - 1
    for idx, ts in enumerate(sample_times):
        t = round(float(ts), 4)
        v = _clamp_param(param, fn(ts), param_ranges, style, apply_safe_ceiling=apply_safe_ceiling)
        if idx == 0:
            first_val = v
        elif idx == last_idx and force_exact_loop and first_val is not None:
            v = first_val
        keys.append({"time": t, "value": round(v, 4), "interpolation": "LINEAR"})
    return {"parameter": param, "keys": keys}


def _uniform_times(duration: float, hz: float = 15.0, extra_times: list[float] | None = None) -> list[float]:
    """Build sorted unique sample timestamps covering [0.0, duration] plus exact critical timestamps."""
    n_steps = max(2, int(round(duration * hz)))
    ts = {round(duration * i / n_steps, 4) for i in range(n_steps + 1)}
    ts.add(0.0)
    ts.add(round(duration, 4))
    if extra_times:
        for et in extra_times:
            if 0.0 <= et <= duration:
                ts.add(round(float(et), 4))
    return sorted(ts)


# ---------------------------------------------------------------------------
# 3. Eight Human Biomechanical Clip Builders
# ---------------------------------------------------------------------------

def _make_clip_dict(
    name: str,
    duration: float,
    loop: bool,
    curve_fns: dict[str, Callable[[float], float]],
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
    hz: float = 15.0,
    extra_times: list[float] | None = None,
    fade_in: float = 0.35,
    fade_out: float = 0.35,
    fps: int = 30,
) -> dict[str, Any]:
    sample_times = _uniform_times(duration, hz=hz, extra_times=extra_times)
    curves: list[dict[str, Any]] = []
    for pname, fn in curve_fns.items():
        if pname not in available_params:
            continue
        curves.append(
            _sample_curve(
                param=pname,
                fn=fn,
                duration=duration,
                sample_times=sample_times,
                param_ranges=param_ranges,
                style=style,
                force_exact_loop=True,
            )
        )
    return {
        "name": name,
        "builtin": name,
        "loop": bool(loop),
        "duration": round(float(duration), 4),
        "fps": int(fps),
        "fade_in": round(float(fade_in), 3),
        "fade_out": round(float(fade_out), 3),
        "enabled": True,
        "curves": curves,
    }


def _build_idle_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
    head_tilt_deg: float,
) -> dict[str, Any]:
    """12.0s living physiological Idle: multi-harmonic breathing, micro-contrapposto sway,
    clavicle/arm breath drift with hierarchical lag, fixation-plateau eye saccades, and
    3 realistic asymmetric human blinks (min EyeOpen == 0.0)."""
    T = 12.0
    w1 = 2.0 * math.pi / T        # 12s slow contrapposto cycle
    w_br = 2.0 * math.pi * 3.0 / T  # 4s natural resting breath (15 breaths/min)
    is_g = style == "gentle"
    sc = 0.68 if is_g else 1.0

    # Natural blink instants (including realistic double-blink at 10.15s & 10.60s)
    blinks = [2.60, 6.85, 10.15, 10.60]
    blink_extra: list[float] = []
    for tb in blinks:
        for off in (-0.075, -0.04, -0.015, 0.0, 0.018, 0.035, 0.07, 0.12, 0.19):
            blink_extra.append(tb + off)

    def breath(t: float) -> float:
        # Multi-harmonic periodic breath in [0.12, 0.92]
        return 0.50 + 0.34 * math.sin(w_br * t) + 0.06 * math.sin(2.0 * w_br * t - 0.5) + 0.04 * math.cos(w1 * t)

    def sway(t: float) -> float:
        # Periodic micro-contrapposto sway in [-1, +1]
        return 0.80 * math.sin(w1 * t) + 0.20 * math.sin(2.0 * w1 * t + 0.4)

    # Fixation-plateau gaze saccades (realistic hold -> crisp 140ms shift -> hold)
    gaze_x_knots = [
        (0.0, 0.0), (1.8, 0.0), (1.96, 0.34 * sc), (3.6, 0.34 * sc),
        (3.76, -0.28 * sc), (5.9, -0.28 * sc), (6.06, 0.18 * sc), (7.9, 0.18 * sc),
        (8.06, -0.15 * sc), (9.9, -0.15 * sc), (10.08, 0.0), (12.0, 0.0),
    ]
    gaze_y_knots = [
        (0.0, 0.0), (1.8, 0.0), (1.96, 0.12 * sc), (3.6, 0.12 * sc),
        (3.76, -0.10 * sc), (5.9, -0.10 * sc), (6.06, 0.08 * sc), (7.9, 0.08 * sc),
        (8.06, -0.06 * sc), (9.9, -0.06 * sc), (10.08, 0.0), (12.0, 0.0),
    ]
    # Subtle bias away from pre-tilted neck side on 3/4 poses
    tilt_bias = 0.0 if abs(head_tilt_deg) < 4.0 else (-0.8 if head_tilt_deg > 0 else 0.8)

    lb_amp = 2.4 * sc
    bz_amp = 1.9 * sc

    fns: dict[str, Callable[[float], float]] = {
        "ParamBreath": breath,
        # Subtle breath-coupled chest lift & micro-contrapposto
        "ParamBodyAngleY": lambda t: 1.3 * sc * (breath(t) - 0.50) - 0.4 * sc * (sway(t) ** 2),
        "ParamBodyAngleX": lambda t: 2.6 * sc * sway(t),
        "ParamSkelWeight": lambda t: 0.28 * sc * sway(t),
        "ParamSkelLowerBody": lambda t: lb_amp * sway(t),
        # Opposing thoracic contrapposto (-0.55 * pelvis, +80ms lag)
        "ParamSkelUpperBody": lambda t: -0.55 * lb_amp * sway(t - LAG_THORAX),
        "ParamBodyAngleZ": lambda t: -bz_amp * sway(t - LAG_THORAX),
        # Vestibular head horizon stabilization (-0.75 * body_z, +140ms lag) + gentle organic gaze
        "ParamAngleZ": lambda t: 0.75 * bz_amp * sway(t - LAG_HEAD) + 1.4 * sc * math.sin(w1 * t + 0.6) + tilt_bias * (0.5 - 0.5 * math.cos(w1 * t)),
        "ParamAngleX": lambda t: 3.8 * sc * _hermite_eval(gaze_x_knots, t, periodic=True, period=T) + 1.6 * sc * sway(t - 0.12),
        "ParamAngleY": lambda t: 2.2 * sc * (breath(t - 0.06) - 0.50) + 2.4 * sc * _hermite_eval(gaze_y_knots, t, periodic=True, period=T),
        # Clavicle/breath-coupled subtle arm drift with strict hierarchical phase lag
        "ParamArmRA": lambda t: 1.9 * sc * (breath(t - LAG_UPPER_ARM) - 0.50) + 1.1 * sc * sway(t - LAG_UPPER_ARM),
        "ParamArmLA": lambda t: 1.9 * sc * (breath(t - LAG_UPPER_ARM) - 0.50) - 1.1 * sc * sway(t - LAG_UPPER_ARM),
        "ParamArmRB": lambda t: 1.4 * sc * (breath(t - LAG_FOREARM) - 0.50) + 0.9 * sc * sway(t - LAG_FOREARM),
        "ParamArmLB": lambda t: 1.4 * sc * (breath(t - LAG_FOREARM) - 0.50) - 0.9 * sc * sway(t - LAG_FOREARM),
        "ParamHandR": lambda t: 1.3 * sc * (breath(t - LAG_HAND) - 0.50) + 0.8 * sc * sway(t - LAG_HAND),
        "ParamHandL": lambda t: 1.3 * sc * (breath(t - LAG_HAND) - 0.50) - 0.8 * sc * sway(t - LAG_HAND),
        # Natural asymmetric blinks + subtle brow follow
        "ParamEyeLOpen": lambda t: _blink_curve(t, blinks),
        "ParamEyeROpen": lambda t: _blink_curve(t, blinks),
        "ParamEyeBallX": lambda t: _hermite_eval(gaze_x_knots, t, periodic=True, period=T),
        "ParamEyeBallY": lambda t: _hermite_eval(gaze_y_knots, t, periodic=True, period=T),
        "ParamBrowLY": lambda t: 0.06 * (breath(t) - 0.50) - 0.05 * (1.0 - _blink_curve(t, blinks)),
        "ParamBrowRY": lambda t: 0.06 * (breath(t) - 0.50) - 0.05 * (1.0 - _blink_curve(t, blinks)),
        "ParamBustY": lambda t: 0.25 * sc * (breath(t - 0.06) - 0.50),
    }

    return _make_clip_dict(
        name="Idle",
        duration=T,
        loop=True,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=10.0,
        extra_times=blink_extra,
        fade_in=0.45,
        fade_out=0.45,
    )


def _build_weight_shift_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
) -> dict[str, Any]:
    """3.6s true human Contrapposto WeightShift:
    Pelvis shift/tilt (theta_p) -> opposing thoracic S-curve (theta_c = -0.55 * theta_p, +80ms)
    -> vestibular head horizon stabilization (theta_h = -0.75 * body_z, +140ms)
    -> unweighted-leg knee softening (ZERO frog bow!) -> trailing arm counterbalance."""
    T = 3.6
    is_g = style == "gentle"

    # Smooth C2 periodic weight-transfer wave: 0 -> +1 (Left stance, t=0.9s) -> 0 (t=1.8s) -> -1 (Right stance, t=2.7s) -> 0
    def s_wave(t: float) -> float:
        ph = 2.0 * math.pi * (t % T) / T
        # Slightly flattened hold at peaks via fundamental + small 3rd harmonic (still strictly odd & periodic)
        return _clamp(1.10 * math.sin(ph) + 0.11 * math.sin(3.0 * ph), -1.0, 1.0)

    a_bx = 4.8 if is_g else 7.6
    a_lb = 4.8 if is_g else 7.8     # Pelvis tilt amplitude (theta_p)
    a_bz = 3.6 if is_g else 5.6     # Thoracic/shoulder counter-tilt amplitude
    a_knee = 2.2 if is_g else 4.0   # Unweighted-leg gentle knee soften ONLY
    a_arm_free = 6.8 if is_g else 11.5
    a_arm_stance = 2.0 if is_g else 3.2

    def pos(x: float) -> float:
        return x if x > 0.0 else 0.0

    def neg(x: float) -> float:
        return -x if x < 0.0 else 0.0

    fns: dict[str, Callable[[float], float]] = {
        "ParamSkelWeight": lambda t: (0.55 if is_g else 0.80) * s_wave(t),
        "ParamBodyAngleX": lambda t: a_bx * s_wave(t),
        "ParamBodyAngleY": lambda t: -(1.4 if is_g else 2.0) * (s_wave(t) ** 2),
        # 1. Pelvis tilt (theta_p, 0ms)
        "ParamSkelLowerBody": lambda t: a_lb * s_wave(t),
        # 2. Opposing thoracic/ribcage tilt (theta_c = -0.55 * theta_p, +80ms lag -> S-curve spine!)
        "ParamSkelUpperBody": lambda t: -0.55 * a_lb * s_wave(t - LAG_THORAX),
        "ParamBodyAngleZ": lambda t: -a_bz * s_wave(t - LAG_THORAX),
        # 3. Vestibular head horizon stabilization (theta_h = -0.75 * body_z, +140ms lag!)
        "ParamAngleZ": lambda t: 0.75 * a_bz * s_wave(t - LAG_HEAD),
        "ParamAngleX": lambda t: 0.55 * a_bx * s_wave(t - 0.11),
        "ParamAngleY": lambda t: 1.2 * (s_wave(t - 0.10) ** 2),
        # Viewer-locked eye counter-gaze
        "ParamEyeBallX": lambda t: -(0.22 if is_g else 0.30) * s_wave(t - 0.10),
        # 4. Asymmetric stance-anchor vs unweighted knee softening (ZERO symmetric frog bow!)
        "ParamLegRA": lambda t: a_knee * pos(s_wave(t)) + 0.4 * neg(s_wave(t)),
        "ParamLegRB": lambda t: -1.65 * a_knee * pos(s_wave(t)),
        "ParamFootR": lambda t: 0.70 * a_knee * pos(s_wave(t)),
        "ParamLegLA": lambda t: a_knee * neg(s_wave(t)) + 0.4 * pos(s_wave(t)),
        "ParamLegLB": lambda t: -1.65 * a_knee * neg(s_wave(t)),
        "ParamFootL": lambda t: 0.70 * a_knee * neg(s_wave(t)),
        # 5. Trailing arm counterbalance (upper arm +70ms -> forearm +140ms -> hand +210ms)
        "ParamArmRA": lambda t: a_arm_free * pos(s_wave(t - LAG_UPPER_ARM)) - a_arm_stance * neg(s_wave(t - LAG_UPPER_ARM)),
        "ParamArmRB": lambda t: -1.15 * a_arm_free * pos(s_wave(t - LAG_FOREARM)) + 0.4 * a_arm_stance * neg(s_wave(t - LAG_FOREARM)),
        "ParamHandR": lambda t: 0.90 * a_arm_free * pos(s_wave(t - LAG_HAND)),
        "ParamArmLA": lambda t: a_arm_free * neg(s_wave(t - LAG_UPPER_ARM)) - a_arm_stance * pos(s_wave(t - LAG_UPPER_ARM)),
        "ParamArmLB": lambda t: -1.15 * a_arm_free * neg(s_wave(t - LAG_FOREARM)) + 0.4 * a_arm_stance * pos(s_wave(t - LAG_FOREARM)),
        "ParamHandL": lambda t: 0.90 * a_arm_free * neg(s_wave(t - LAG_HAND)),
        "ParamBreath": lambda t: 0.35 + 0.35 * (s_wave(t) ** 2),
    }

    return _make_clip_dict(
        name="WeightShift",
        duration=T,
        loop=True,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=20.0,
        extra_times=[0.0, 0.90, 1.80, 2.70, 3.60],
        fade_in=0.35,
        fade_out=0.35,
    )


def _build_wave_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
) -> dict[str, Any]:
    """3.2s Clavicle-Torso-Arm-Wrist Wave with strict hierarchical phase lag:
    torso/clavicle (0ms) -> upper arm (+70ms) -> forearm (+140ms) -> wrist/hand (+210ms),
    anticipation -> action -> micro-overshoot -> settle, and safe 2D sleeve ceilings."""
    T = 3.2
    is_g = style == "gentle"

    # Primary arm-elevation envelope with anticipation dip + micro-overshoot + elastic settle
    def elev_env(t: float) -> float:
        if t <= 0.0 or t >= T:
            return 0.0
        antic = -0.06 * _bell(t, 0.0, 0.14, 0.28)
        main = _plateau(t, 0.22, 0.78, 2.28, 2.98)
        overshoot = 0.05 * _bell(t, 0.65, 0.84, 1.05) - 0.04 * _bell(t, 2.82, 2.98, 3.16)
        return antic + main + overshoot

    # Smooth 2.5-cycle oscillatory wave carrier inside active wave window [0.70, 2.45]
    omega_w = 2.0 * math.pi / 0.68

    def wave_osc(t: float) -> float:
        win = _plateau(t, 0.58, 0.85, 2.15, 2.52)
        return win * math.sin(omega_w * (t - 0.72))

    # Whole-body coordinated studio-Live2D Wave:
    # Shoulder leads into one silky harmonious curve (RA~62-66 deg), elbow bends gently
    # (RB~11-17 deg gentle / 26-36 deg standard -> ZERO upper-elbow crease or V-dip!),
    # feminine relaxed wrist waves with +210ms lag, opposite arm floats in graceful
    # ballerina counterbalance (NEVER hangs dead-rigid!), and torso+head counter-flow!
    arm_ra_base = 62.0
    arm_ra_osc = 4.0 if is_g else 5.0
    arm_rb_base = 11.5 if is_g else 26.0
    arm_rb_osc = 5.5 if is_g else 10.0
    hand_r_base = -4.0
    hand_r_osc = 14.0 if is_g else 19.0
    arm_la_base = 18.0
    arm_la_osc = -3.5
    arm_lb_base = 10.0 if is_g else 12.0
    arm_lb_osc = -3.0 if is_g else -3.5
    hand_l_base = -10.0 if is_g else -9.0
    hand_l_osc = -4.0 if is_g else -5.0

    bz_base = 5.2 if is_g else 6.2
    bx_base = 4.2 if is_g else 5.0
    by_base = 2.8 if is_g else 3.2
    ub_base = 4.6 if is_g else 5.6
    lb_base = -2.8 if is_g else -3.4
    hz_base = -7.6 if is_g else -9.0
    hx_base = 7.0 if is_g else 8.2
    hy_base = 4.2 if is_g else 4.8
    eye_x = -0.18 if is_g else -0.22

    fns: dict[str, Callable[[float], float]] = {
        # 0ms: Whole-body contrapposto ribcage lean, clavicle lift & breath
        "ParamBreath": lambda t: 0.28 + 0.62 * max(0.0, elev_env(t)) + 0.08 * wave_osc(t),
        "ParamBodyAngleZ": lambda t: bz_base * elev_env(t) + (1.1 if is_g else 1.3) * wave_osc(t),
        "ParamBodyAngleX": lambda t: bx_base * elev_env(t) + (0.9 if is_g else 1.0) * wave_osc(t),
        "ParamBodyAngleY": lambda t: by_base * elev_env(t) - (1.2 if is_g else 1.4) * _bell(t, 0.0, 0.14, 0.30),
        "ParamSkelUpperBody": lambda t: ub_base * elev_env(t) + (1.0 if is_g else 1.2) * wave_osc(t),
        "ParamSkelLowerBody": lambda t: lb_base * elev_env(t),
        "ParamSkelWeight": lambda t: (0.34 if is_g else 0.42) * elev_env(t),
        # Warm engaging head tilt + eye contact lock toward viewer
        "ParamAngleZ": lambda t: hz_base * elev_env(t - 0.06) - (1.8 if is_g else 2.0) * wave_osc(t - 0.08),
        "ParamAngleX": lambda t: hx_base * elev_env(t - 0.06) + (1.2 if is_g else 1.5) * wave_osc(t - 0.08),
        "ParamAngleY": lambda t: hy_base * elev_env(t - 0.06),
        "ParamEyeBallX": lambda t: eye_x * elev_env(t - 0.05),
        # +70ms: Shoulder-led upper arm lift into one smooth horizontal-upward sweep
        "ParamArmRA": lambda t: arm_ra_base * elev_env(t - LAG_UPPER_ARM) + arm_ra_osc * wave_osc(t - LAG_UPPER_ARM),
        # +140ms: Silky gentle elbow wave (strictly lags upper arm by +70ms; zero crease!)
        "ParamArmRB": lambda t: arm_rb_base * elev_env(t - LAG_FOREARM) + arm_rb_osc * wave_osc(t - LAG_FOREARM),
        # +210ms: Graceful relaxed wrist wave (strictly lags forearm by +70ms!)
        "ParamHandR": lambda t: hand_r_base * elev_env(t - LAG_HAND) + hand_r_osc * wave_osc(t - LAG_HAND),
        # Coordinated opposite-arm ballerina counterbalance (NEVER dead-rigid!)
        "ParamArmLA": lambda t: arm_la_base * elev_env(t - LAG_UPPER_ARM) + arm_la_osc * wave_osc(t - LAG_UPPER_ARM),
        "ParamArmLB": lambda t: arm_lb_base * elev_env(t - LAG_FOREARM) + arm_lb_osc * wave_osc(t - LAG_FOREARM),
        "ParamHandL": lambda t: hand_l_base * elev_env(t - LAG_HAND) + hand_l_osc * wave_osc(t - LAG_HAND),
    }

    return _make_clip_dict(
        name="Wave",
        duration=T,
        loop=False,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=25.0,
        fade_in=0.25,
        fade_out=0.35,
    )


def _build_crouch_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
) -> dict[str, Any]:
    """2.6s True Human Hip-Hinge Crouch (ZERO frog-leg bow!):
    Anticipation rise -> forward torso hip-hinge pitch (BodyAngleY < 0, BodyLean < 0)
    -> vestibular head horizon lock (AngleY > 0) -> subtle aligned knee flexion (<= 3.0 deg)
    -> sweeping arm counterbalance with lag -> springy recovery."""
    T = 2.6
    is_g = style == "gentle"

    def depth(t: float) -> float:
        if t <= 0.0 or t >= T:
            return 0.0
        # Subtle upward inhale anticipation -> smooth deep squat hold -> tiny elastic rise overshoot
        antic = -0.10 * _bell(t, 0.0, 0.14, 0.28)
        main = _plateau(t, 0.20, 0.78, 1.48, 2.28)
        recoil = -0.08 * _bell(t, 2.15, 2.34, 2.56)
        return antic + main + recoil

    def d_pos(t: float) -> float:
        return max(0.0, depth(t))

    # Keep thigh abduction strictly tiny (<= 2.8 deg standard, <= 2.2 deg gentle) -> ZERO frog-leg bow!
    knee_r = 1.6 if is_g else 2.8
    knee_l = 2.4 if is_g else 2.8
    shin_r = -3.0 if is_g else -5.2
    shin_l = -4.2 if is_g else -5.2
    arm_a = 10.5 if is_g else 15.0
    arm_b = -14.0 if is_g else -21.0
    hand_a = 8.0 if is_g else 12.0

    fns: dict[str, Callable[[float], float]] = {
        # Forward torso hip-hinge pitch (primary unmistakable human crouch cue!)
        "ParamBodyAngleY": lambda t: -(8.4 if is_g else 9.6) * depth(t),
        "ParamBodyLean": lambda t: -(5.6 if is_g else 7.4) * depth(t),
        "ParamSkelCrouch": lambda t: (0.44 if is_g else 0.62) * d_pos(t),
        # Graceful subtle 3/4 curtsy twist on Dorothy; clean centered hip compression on Sakura
        "ParamBodyAngleZ": lambda t: (-3.6 if is_g else 1.2) * d_pos(t),
        "ParamBodyAngleX": lambda t: (-2.8 if is_g else 0.0) * d_pos(t),
        "ParamSkelLowerBody": lambda t: (2.8 if is_g else -2.6) * d_pos(t),
        "ParamSkelUpperBody": lambda t: (-3.6 if is_g else 2.2) * d_pos(t - 0.05),
        # Vestibular head horizon stabilization (counter-pitches UP as torso hinges forward!)
        "ParamAngleY": lambda t: (7.2 if is_g else 8.8) * depth(t - 0.06),
        "ParamAngleZ": lambda t: (3.2 if is_g else -1.2) * d_pos(t - 0.10),
        "ParamAngleX": lambda t: (2.2 if is_g else 0.0) * d_pos(t - 0.08),
        # Aligned non-frog knee softening + planted ankle compensation
        "ParamLegRA": lambda t: knee_r * d_pos(t),
        "ParamLegRB": lambda t: shin_r * d_pos(t),
        "ParamFootR": lambda t: -0.52 * shin_r * d_pos(t),
        "ParamLegLA": lambda t: knee_l * d_pos(t),
        "ParamLegLB": lambda t: shin_l * d_pos(t),
        "ParamFootL": lambda t: -0.52 * shin_l * d_pos(t),
        # Natural arm counterbalance with hierarchical phase lag
        "ParamArmRA": lambda t: arm_a * depth(t - LAG_UPPER_ARM),
        "ParamArmRB": lambda t: arm_b * depth(t - LAG_FOREARM),
        "ParamHandR": lambda t: hand_a * depth(t - LAG_HAND),
        "ParamArmLA": lambda t: (0.85 * arm_a if is_g else arm_a) * depth(t - LAG_UPPER_ARM),
        "ParamArmLB": lambda t: (0.85 * arm_b if is_g else arm_b) * depth(t - LAG_FOREARM),
        "ParamHandL": lambda t: hand_a * depth(t - LAG_HAND),
        # Exhale on descent, deep inhale on rise
        "ParamBreath": lambda t: 0.55 - 0.40 * d_pos(t) + 0.30 * _bell(t, 1.50, 2.00, 2.55),
    }

    return _make_clip_dict(
        name="Crouch",
        duration=T,
        loop=False,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=20.0,
        fade_in=0.25,
        fade_out=0.35,
    )


def _build_cheer_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
) -> dict[str, Any]:
    """2.6s Full-Body Coordinated Cheer:
    Anticipation dip -> springy upward torso/breath/head burst with joyful ribcage bounce
    -> dual-arm elevation strictly inside safe 2D shoulder/sleeve ceilings with phase lag."""
    T = 2.6
    is_g = style == "gentle"
    sc = 0.72 if is_g else 1.0

    def dip(t: float) -> float:
        return _bell(t, 0.0, 0.18, 0.36)

    def burst(t: float) -> float:
        if t <= 0.20 or t >= T:
            return 0.0
        main = _plateau(t, 0.24, 0.72, 1.72, 2.38)
        over = 0.04 * _bell(t, 0.60, 0.78, 0.98) - 0.04 * _bell(t, 2.24, 2.40, 2.58)
        return main + over

    # Two joyful celebration pumps while arms are raised
    def pump(t: float) -> float:
        win = _plateau(t, 0.66, 0.84, 1.60, 1.88)
        return win * math.sin(2.0 * math.pi * (t - 0.72) / 0.54)

    # Whole-body coordinated studio-Live2D Cheer:
    # Shoulder-led smooth sweeping V-arc (RA=62-64 deg, gentle LA=36 deg protecting 3/4 sheer sleeve),
    # ultra-smooth gentle elbow (RB/LB=11 deg gentle / 24 deg standard -> ZERO upper-elbow crease!),
    # soft ballerina wrist drape (-9/-6 deg), and lively contrapposto torso + head celebration!
    arm_ra = 62.0 if is_g else 64.0
    arm_la = 36.0 if is_g else 64.0
    arm_rb = 11.0 if is_g else 24.0
    arm_lb = 11.0 if is_g else 24.0
    hand_base = -9.0 if is_g else -6.0
    hand_p = 9.0 if is_g else 14.0
    arm_pump = 3.5 if is_g else 4.0
    fore_pump = 5.0 if is_g else 7.5

    fns: dict[str, Callable[[float], float]] = {
        # Coordinated full-body spring (smooth vertical acceleration so XPBD hair bounces without flipping!)
        "ParamBodyAngleY": lambda t: -2.2 * sc * dip(t) + 3.2 * sc * burst(t) + 0.9 * sc * pump(t),
        "ParamBodyAngleZ": lambda t: (2.2 if is_g else 2.6) * burst(t) + (3.6 if is_g else 4.2) * pump(t),
        "ParamBodyAngleX": lambda t: (2.0 if is_g else 2.4) * burst(t) + (2.5 if is_g else 3.0) * pump(t),
        "ParamSkelUpperBody": lambda t: (2.6 if is_g else 3.2) * burst(t) + (4.2 if is_g else 4.8) * pump(t),
        "ParamSkelLowerBody": lambda t: -(1.6 if is_g else 2.0) * burst(t) - (2.6 if is_g else 3.0) * pump(t),
        "ParamSkelCrouch": lambda t: 0.20 * sc * dip(t),
        "ParamSkelHop": lambda t: 0.0,
        "ParamBreath": lambda t: 0.30 - 0.15 * dip(t) + 0.68 * max(0.0, burst(t)),
        # Bright uplifting head motion with warm contrapposto tilt
        "ParamAngleY": lambda t: -1.4 * sc * dip(t) + 4.8 * sc * burst(t - 0.05) + 1.0 * sc * pump(t - 0.06),
        "ParamAngleZ": lambda t: -(3.2 if is_g else 3.8) * burst(t - 0.06) - (4.5 if is_g else 5.2) * pump(t - 0.08),
        "ParamAngleX": lambda t: (3.0 if is_g else 3.8) * burst(t - 0.06) + 2.0 * sc * pump(t - 0.08),
        # Safe knee spring on anticipation dip only (<= 2.2 deg, zero frog bow)
        "ParamLegRA": lambda t: (1.2 if is_g else 2.2) * dip(t),
        "ParamLegRB": lambda t: -(2.0 if is_g else 3.8) * dip(t),
        "ParamLegLA": lambda t: (1.2 if is_g else 2.2) * dip(t),
        "ParamLegLB": lambda t: -(2.0 if is_g else 3.8) * dip(t),
        # Shoulder-led dual-arm celebration with strict hierarchical lag (+70ms / +140ms / +210ms)
        "ParamArmRA": lambda t: -4.0 * sc * dip(t) + arm_ra * burst(t - LAG_UPPER_ARM) + arm_pump * pump(t - LAG_UPPER_ARM),
        "ParamArmLA": lambda t: -4.0 * sc * dip(t) + arm_la * burst(t - LAG_UPPER_ARM) - arm_pump * pump(t - LAG_UPPER_ARM),
        "ParamArmRB": lambda t: -4.0 * sc * dip(t) + arm_rb * burst(t - LAG_FOREARM) + fore_pump * pump(t - LAG_FOREARM),
        "ParamArmLB": lambda t: -4.0 * sc * dip(t) + arm_lb * burst(t - LAG_FOREARM) - fore_pump * pump(t - LAG_FOREARM),
        "ParamHandR": lambda t: hand_base * burst(t - LAG_HAND) + hand_p * pump(t - LAG_HAND),
        "ParamHandL": lambda t: hand_base * burst(t - LAG_HAND) - hand_p * pump(t - LAG_HAND),
    }

    return _make_clip_dict(
        name="Cheer",
        duration=T,
        loop=False,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=25.0,
        fade_in=0.22,
        fade_out=0.35,
    )


def _build_idle_cute_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
) -> dict[str, Any]:
    """6.0s Lively Cute Idle: rhythmic contrapposto bounce, playful head tilt,
    alternating wrist/forearm float with phase lag, breathing, and 1 natural blink."""
    T = 6.0
    w = 2.0 * math.pi / T
    w2 = 2.0 * w
    is_g = style == "gentle"
    sc = 0.68 if is_g else 1.0
    blinks = [3.10]
    blink_extra = [3.10 + off for off in (-0.075, -0.03, 0.0, 0.035, 0.09, 0.19)]

    lb_amp = 4.4 * sc
    bz_amp = 3.4 * sc

    fns: dict[str, Callable[[float], float]] = {
        "ParamBreath": lambda t: 0.48 + 0.36 * math.sin(w2 * t),
        "ParamBodyAngleX": lambda t: 4.2 * sc * math.sin(w * t),
        "ParamBodyAngleY": lambda t: 2.0 * sc * math.sin(w2 * t - 0.3),
        "ParamSkelWeight": lambda t: 0.42 * sc * math.sin(w * t),
        "ParamSkelLowerBody": lambda t: lb_amp * math.sin(w * t),
        "ParamSkelUpperBody": lambda t: -0.55 * lb_amp * math.sin(w * (t - LAG_THORAX)),
        "ParamBodyAngleZ": lambda t: -bz_amp * math.sin(w * (t - LAG_THORAX)),
        # Cute playful head tilt with vestibular blend
        "ParamAngleZ": lambda t: 0.75 * bz_amp * math.sin(w * (t - LAG_HEAD)) + 4.8 * sc * math.sin(w * (t - 0.18)),
        "ParamAngleX": lambda t: 5.5 * sc * math.sin(w * (t - 0.10)),
        "ParamAngleY": lambda t: 3.0 * sc * math.sin(w2 * (t - 0.08)),
        # Alternating gentle cute arm float with strict phase lag
        "ParamArmRA": lambda t: 7.5 * sc * (0.5 + 0.5 * math.sin(w * (t - LAG_UPPER_ARM))),
        "ParamArmRB": lambda t: -9.5 * sc * (0.5 + 0.5 * math.sin(w * (t - LAG_FOREARM))),
        "ParamHandR": lambda t: 9.0 * sc * math.sin(w * (t - LAG_HAND)),
        "ParamArmLA": lambda t: 7.5 * sc * (0.5 - 0.5 * math.sin(w * (t - LAG_UPPER_ARM))),
        "ParamArmLB": lambda t: -9.5 * sc * (0.5 - 0.5 * math.sin(w * (t - LAG_FOREARM))),
        "ParamHandL": lambda t: -9.0 * sc * math.sin(w * (t - LAG_HAND)),
        "ParamEyeLOpen": lambda t: _blink_curve(t, blinks),
        "ParamEyeROpen": lambda t: _blink_curve(t, blinks),
        "ParamEyeBallX": lambda t: 0.25 * sc * math.sin(w * (t - 0.05)),
        "ParamEyeBallY": lambda t: 0.12 * sc * math.sin(w2 * t),
    }

    return _make_clip_dict(
        name="IdleCute",
        duration=T,
        loop=True,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=15.0,
        extra_times=blink_extra,
        fade_in=0.40,
        fade_out=0.40,
    )


def _build_sway_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
) -> dict[str, Any]:
    """3.6s Continuous Musical S-Curve Sway with Contrapposto & Arm Wave."""
    T = 3.6
    w = 2.0 * math.pi / T
    is_g = style == "gentle"
    sc = 0.70 if is_g else 1.0

    lb_amp = 5.4 * sc
    bz_amp = 4.2 * sc

    fns: dict[str, Callable[[float], float]] = {
        "ParamSkelWeight": lambda t: 0.52 * sc * math.sin(w * t),
        "ParamBodyAngleX": lambda t: 5.5 * sc * math.sin(w * t),
        "ParamBodyAngleY": lambda t: -1.6 * sc * (1.0 - math.cos(2.0 * w * t)) * 0.5,
        "ParamSkelLowerBody": lambda t: lb_amp * math.sin(w * t),
        "ParamSkelUpperBody": lambda t: -0.55 * lb_amp * math.sin(w * (t - LAG_THORAX)),
        "ParamBodyAngleZ": lambda t: -bz_amp * math.sin(w * (t - LAG_THORAX)),
        "ParamAngleZ": lambda t: 0.75 * bz_amp * math.sin(w * (t - LAG_HEAD)),
        "ParamAngleX": lambda t: 4.5 * sc * math.sin(w * (t - 0.10)),
        "ParamArmRA": lambda t: 8.5 * sc * math.sin(w * (t - LAG_UPPER_ARM)),
        "ParamArmRB": lambda t: 10.5 * sc * math.sin(w * (t - LAG_FOREARM)),
        "ParamHandR": lambda t: 11.0 * sc * math.sin(w * (t - LAG_HAND)),
        "ParamArmLA": lambda t: -8.5 * sc * math.sin(w * (t - LAG_UPPER_ARM)),
        "ParamArmLB": lambda t: -10.5 * sc * math.sin(w * (t - LAG_FOREARM)),
        "ParamHandL": lambda t: -11.0 * sc * math.sin(w * (t - LAG_HAND)),
        "ParamBreath": lambda t: 0.45 + 0.30 * math.cos(2.0 * w * t),
    }

    return _make_clip_dict(
        name="Sway",
        duration=T,
        loop=True,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=20.0,
        fade_in=0.35,
        fade_out=0.35,
    )


def _build_head_tilt_clip(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str,
    head_tilt_deg: float,
) -> dict[str, Any]:
    """2.6s Expressive Curious HeadTilt adapted to the character's rest head_tilt_deg."""
    T = 2.6
    is_g = style == "gentle"
    sc = 0.72 if is_g else 1.0
    # Tilt AWAY from an already-tilted rest neck so 3/4 poses stay naturally balanced!
    sign = 1.0 if head_tilt_deg <= -4.0 else (-1.0 if head_tilt_deg >= 4.0 else 1.0)

    def env(t: float) -> float:
        if t <= 0.0 or t >= T:
            return 0.0
        antic = -0.08 * _bell(t, 0.0, 0.16, 0.30)
        main = _plateau(t, 0.22, 0.76, 1.66, 2.38)
        settle = -0.05 * _bell(t, 2.24, 2.40, 2.58)
        return antic + main + settle

    fns: dict[str, Callable[[float], float]] = {
        "ParamAngleZ": lambda t: sign * (11.5 if is_g else 14.5) * env(t),
        "ParamAngleX": lambda t: sign * (4.5 if is_g else 6.2) * env(t - 0.04),
        "ParamAngleY": lambda t: (3.2 if is_g else 4.2) * env(t - 0.05),
        # Soft coupled thoracic & shoulder micro-shrug with lag
        "ParamBodyAngleZ": lambda t: sign * 3.4 * sc * env(t - 0.06),
        "ParamSkelUpperBody": lambda t: sign * 2.8 * sc * env(t - 0.06),
        "ParamSkelLowerBody": lambda t: -sign * 1.6 * sc * env(t - 0.06),
        "ParamArmRA": lambda t: (6.0 if sign > 0 else 2.5) * sc * env(t - LAG_UPPER_ARM),
        "ParamArmRB": lambda t: (-11.0 if sign > 0 else -5.0) * sc * env(t - LAG_FOREARM),
        "ParamHandR": lambda t: 7.0 * sc * env(t - LAG_HAND),
        "ParamArmLA": lambda t: (2.5 if sign > 0 else 6.0) * sc * env(t - LAG_UPPER_ARM),
        "ParamArmLB": lambda t: (-5.0 if sign > 0 else -11.0) * sc * env(t - LAG_FOREARM),
        "ParamHandL": lambda t: 7.0 * sc * env(t - LAG_HAND),
        "ParamEyeBallX": lambda t: -sign * 0.18 * sc * env(t - 0.04),
        "ParamEyeBallY": lambda t: 0.14 * sc * env(t - 0.04),
        "ParamBreath": lambda t: 0.35 + 0.45 * max(0.0, env(t)),
    }

    return _make_clip_dict(
        name="HeadTilt",
        duration=T,
        loop=False,
        curve_fns=fns,
        available_params=available_params,
        param_ranges=param_ranges,
        style=style,
        hz=20.0,
        fade_in=0.25,
        fade_out=0.35,
    )


def build_biomech_clips(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str = "standard",
    head_tilt_deg: float = 0.0,
) -> list[dict[str, Any]]:
    """Build all 8 human-biomechanical PSD2Live `motion_put` clip specs.

    Args:
        available_params: Set of parameter IDs present on the target Live2D model.
        param_ranges: Mapping `param_id -> (min_val, default_val, max_val)`.
        style: `"standard"` (front-facing, e.g. Sakura) or `"gentle"` (3/4 tilted, e.g. Dorothy).
        head_tilt_deg: Character's rest head roll in degrees (e.g. `0.0` Sakura, `-16.0` Dorothy).

    Returns:
        List of 8 PSD2Live `motion_put` clip dictionaries (`Idle`, `IdleCute`, `Wave`,
        `Crouch`, `WeightShift`, `Cheer`, `Sway`, `HeadTilt`).
    """
    st = "gentle" if str(style).lower() == "gentle" else "standard"
    return [
        _build_idle_clip(available_params, param_ranges, st, head_tilt_deg),
        _build_idle_cute_clip(available_params, param_ranges, st),
        _build_wave_clip(available_params, param_ranges, st),
        _build_crouch_clip(available_params, param_ranges, st),
        _build_weight_shift_clip(available_params, param_ranges, st),
        _build_cheer_clip(available_params, param_ranges, st),
        _build_sway_clip(available_params, param_ranges, st),
        _build_head_tilt_clip(available_params, param_ranges, st, head_tilt_deg),
    ]


# ---------------------------------------------------------------------------
# 4. Calibrated Zero-Bug 7-Expression Presets (`expression_put` + WebGL)
# ---------------------------------------------------------------------------

_EXPR_META: dict[str, tuple[str, float, float]] = {
    "smile": ("Smile", 0.40, 0.40),
    "angry": ("Angry", 0.32, 0.38),
    "sleepy": ("Sleepy", 0.45, 0.45),
    "sad": ("Sad", 0.45, 0.45),
    "shy": ("Shy", 0.42, 0.42),
    "surprised": ("Surprised", 0.28, 0.35),
    "gloom": ("Gloomy", 0.48, 0.48),
}


def build_expressive_presets(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str = "standard",
) -> dict[str, list[dict[str, Any]]]:
    """Return mathematically calibrated, zero-bug PSD2Live `expression_put` entry lists
    for all 7 expressions (`smile`, `angry`, `sleepy`, `sad`, `shy`, `surprised`, `gloom`).

    Every entry value is strictly filtered to `available_params` and clamped inside
    `param_ranges` (respecting blend semantics).
    """
    is_g = str(style).lower() == "gentle"

    raw_defs: dict[str, list[tuple[str, str, float]]] = {
        # 1. SMILE: Unmistakably cheerful open anime smile vs Neutral (joyful curved open mouth, strong eye-smile, rosy blush)
        "smile": [
            ("ParamEyeLOpen", "MULTIPLY", 0.96),
            ("ParamEyeROpen", "MULTIPLY", 0.96),
            ("ParamEyeLSmile", "OVERWRITE", 0.78 if is_g else 0.92),
            ("ParamEyeRSmile", "OVERWRITE", 0.78 if is_g else 0.92),
            ("ParamEyeLSquint", "OVERWRITE", 0.0),
            ("ParamEyeRSquint", "OVERWRITE", 0.0),
            ("ParamEyeLForm", "OVERWRITE", 0.16),
            ("ParamEyeRForm", "OVERWRITE", 0.16),
            ("ParamMouthForm", "OVERWRITE", 1.0),
            ("ParamMouthCornerL", "OVERWRITE", 0.85),
            ("ParamMouthCornerR", "OVERWRITE", 0.85),
            ("ParamMouthPuckerWiden", "OVERWRITE", 0.28),
            ("ParamMouthOpenY", "OVERWRITE", 0.28 if is_g else 0.42),
            ("ParamA", "OVERWRITE", 0.18 if is_g else 0.28),
            ("ParamBrowLY", "ADD", 0.30),
            ("ParamBrowRY", "ADD", 0.30),
            ("ParamBrowLAngle", "OVERWRITE", 0.28),
            ("ParamBrowRAngle", "OVERWRITE", 0.28),
            ("ParamCheek", "OVERWRITE", 1.0),
        ],
        # 2. ANGRY: Crisp fierce anime anger — EyeOpen=1.28 + BrowY=-0.05 gives crisp V-brows with breathing room above wide eyes!
        "angry": [
            ("ParamEyeLOpen", "MULTIPLY", 1.26 if is_g else 1.28),
            ("ParamEyeROpen", "MULTIPLY", 1.26 if is_g else 1.28),
            ("ParamEyeLForm", "OVERWRITE", 0.0),
            ("ParamEyeRForm", "OVERWRITE", 0.0),
            ("ParamEyeLSmile", "OVERWRITE", 0.0),
            ("ParamEyeRSmile", "OVERWRITE", 0.0),
            ("ParamEyeLSquint", "OVERWRITE", 0.0),
            ("ParamEyeRSquint", "OVERWRITE", 0.0),
            ("ParamEyeBallForm", "OVERWRITE", -0.08),
            ("ParamBrowLY", "ADD", -0.05),
            ("ParamBrowRY", "ADD", -0.05),
            ("ParamBrowLX", "OVERWRITE", -0.35),
            ("ParamBrowRX", "OVERWRITE", -0.35),
            ("ParamBrowLAngle", "OVERWRITE", -1.0),
            ("ParamBrowRAngle", "OVERWRITE", -1.0),
            ("ParamBrowLForm", "OVERWRITE", -0.28),
            ("ParamBrowRForm", "OVERWRITE", -0.28),
            ("ParamMouthForm", "OVERWRITE", -0.95),
            ("ParamMouthCornerL", "OVERWRITE", -0.75),
            ("ParamMouthCornerR", "OVERWRITE", -0.75),
            ("ParamMouthShrug", "OVERWRITE", 0.45),
            ("ParamMouthOpenY", "OVERWRITE", 0.18 if is_g else 0.22),
            ("ParamCheek", "OVERWRITE", 0.38),
        ],
        # 3. SLEEPY: Pure serene closed eyes — EyeOpen=0.0 AND EyeForm/Smile/Squint=0.0 (ZERO iris/lid leak!)
        "sleepy": [
            ("ParamEyeLOpen", "MULTIPLY", 0.0),
            ("ParamEyeROpen", "MULTIPLY", 0.0),
            ("ParamEyeLSmile", "OVERWRITE", 0.0),
            ("ParamEyeRSmile", "OVERWRITE", 0.0),
            ("ParamEyeLSquint", "OVERWRITE", 0.0),
            ("ParamEyeRSquint", "OVERWRITE", 0.0),
            ("ParamEyeLForm", "OVERWRITE", 0.0),
            ("ParamEyeRForm", "OVERWRITE", 0.0),
            ("ParamEyeBallY", "OVERWRITE", -0.35),
            ("ParamBrowLY", "ADD", -0.22),
            ("ParamBrowRY", "ADD", -0.22),
            ("ParamBrowLAngle", "OVERWRITE", 0.22),
            ("ParamBrowRAngle", "OVERWRITE", 0.22),
            ("ParamMouthForm", "OVERWRITE", -0.08),
            ("ParamMouthOpenY", "OVERWRITE", 0.0),
        ],
        # 4. SAD: Clear empathetic melancholy (upturned inner brows, glossy downcast gaze, downturned mouth)
        "sad": [
            ("ParamEyeLOpen", "MULTIPLY", 0.88),
            ("ParamEyeROpen", "MULTIPLY", 0.88),
            ("ParamEyeLForm", "OVERWRITE", -0.18),
            ("ParamEyeRForm", "OVERWRITE", -0.18),
            ("ParamEyeLSmile", "OVERWRITE", 0.0),
            ("ParamEyeRSmile", "OVERWRITE", 0.0),
            ("ParamEyeLSquint", "OVERWRITE", 0.0),
            ("ParamEyeRSquint", "OVERWRITE", 0.0),
            ("ParamEyeBallY", "OVERWRITE", -0.38),
            ("ParamBrowLY", "ADD", -0.30),
            ("ParamBrowRY", "ADD", -0.30),
            ("ParamBrowLAngle", "OVERWRITE", 0.82),
            ("ParamBrowRAngle", "OVERWRITE", 0.82),
            ("ParamBrowLForm", "OVERWRITE", 0.52),
            ("ParamBrowRForm", "OVERWRITE", 0.52),
            ("ParamMouthForm", "OVERWRITE", -0.78),
            ("ParamMouthCornerL", "OVERWRITE", -0.55),
            ("ParamMouthCornerR", "OVERWRITE", -0.55),
            ("ParamMouthOpenY", "OVERWRITE", 0.0),
        ],
        # 5. SHY: Bashful rosy blush + averted downward gaze + gentle embarrassed smile
        "shy": [
            ("ParamCheek", "OVERWRITE", 1.0),
            ("ParamEyeLOpen", "MULTIPLY", 0.94),
            ("ParamEyeROpen", "MULTIPLY", 0.94),
            ("ParamEyeLSmile", "OVERWRITE", 0.28),
            ("ParamEyeRSmile", "OVERWRITE", 0.28),
            ("ParamEyeLSquint", "OVERWRITE", 0.0),
            ("ParamEyeRSquint", "OVERWRITE", 0.0),
            ("ParamEyeLForm", "OVERWRITE", 0.0),
            ("ParamEyeRForm", "OVERWRITE", 0.0),
            ("ParamEyeBallX", "OVERWRITE", 0.34),
            ("ParamEyeBallY", "OVERWRITE", -0.32),
            ("ParamBrowLY", "ADD", 0.14),
            ("ParamBrowRY", "ADD", 0.14),
            ("ParamBrowLAngle", "OVERWRITE", 0.48),
            ("ParamBrowRAngle", "OVERWRITE", 0.48),
            ("ParamMouthForm", "OVERWRITE", 0.48),
            ("ParamMouthPuckerWiden", "OVERWRITE", -0.18),
            ("ParamMouthOpenY", "OVERWRITE", 0.0),
        ],
        # 6. SURPRISED: Wide bright eyes + high brows + delicate clean "o" mouth (ZERO rectangular skin-cut!)
        "surprised": [
            ("ParamEyeLOpen", "OVERWRITE", 1.20 if is_g else 1.24),
            ("ParamEyeROpen", "OVERWRITE", 1.20 if is_g else 1.24),
            ("ParamEyeLForm", "OVERWRITE", 0.12),
            ("ParamEyeRForm", "OVERWRITE", 0.12),
            ("ParamEyeLSmile", "OVERWRITE", 0.0),
            ("ParamEyeRSmile", "OVERWRITE", 0.0),
            ("ParamEyeLSquint", "OVERWRITE", 0.0),
            ("ParamEyeRSquint", "OVERWRITE", 0.0),
            ("ParamEyeBallForm", "OVERWRITE", -0.22),
            ("ParamBrowLY", "ADD", 0.78),
            ("ParamBrowRY", "ADD", 0.78),
            ("ParamBrowLAngle", "OVERWRITE", 0.28),
            ("ParamBrowRAngle", "OVERWRITE", 0.28),
            ("ParamMouthForm", "OVERWRITE", 0.06),
            ("ParamMouthOpenY", "OVERWRITE", 0.44 if is_g else 0.54),
            ("ParamA", "OVERWRITE", 0.26 if is_g else 0.34),
            ("ParamO", "OVERWRITE", 0.28 if is_g else 0.34),
            ("ParamMouthPuckerWiden", "OVERWRITE", -0.14),
        ],
        # 7. GLOOM: Atmospheric shadow + heavy downcast half-lidded expression
        "gloom": [
            ("ParamGloom", "OVERWRITE", 0.88),
            ("ParamEyeLOpen", "MULTIPLY", 0.76),
            ("ParamEyeROpen", "MULTIPLY", 0.76),
            ("ParamEyeLForm", "OVERWRITE", -0.14),
            ("ParamEyeRForm", "OVERWRITE", -0.14),
            ("ParamEyeLSmile", "OVERWRITE", 0.0),
            ("ParamEyeRSmile", "OVERWRITE", 0.0),
            ("ParamEyeLSquint", "OVERWRITE", 0.0),
            ("ParamEyeRSquint", "OVERWRITE", 0.0),
            ("ParamEyeBallY", "OVERWRITE", -0.48),
            ("ParamBrowLY", "ADD", -0.38),
            ("ParamBrowRY", "ADD", -0.38),
            ("ParamBrowLAngle", "OVERWRITE", 0.46),
            ("ParamBrowRAngle", "OVERWRITE", 0.46),
            ("ParamMouthForm", "OVERWRITE", -0.62),
            ("ParamMouthCornerL", "OVERWRITE", -0.42),
            ("ParamMouthCornerR", "OVERWRITE", -0.42),
            ("ParamMouthOpenY", "OVERWRITE", 0.0),
        ],
    }

    out: dict[str, list[dict[str, Any]]] = {}
    for eid, specs in raw_defs.items():
        entries: list[dict[str, Any]] = []
        for pname, blend, val in specs:
            if pname not in available_params:
                continue
            v = float(val)
            if pname in param_ranges:
                pmin, pdef, pmax = param_ranges[pname]
                if blend == "OVERWRITE":
                    v = _clamp(v, float(pmin), float(pmax))
                elif blend == "MULTIPLY":
                    # Clamp multiplier so default * mult stays within [pmin, pmax]
                    if pdef > 1e-6:
                        v = _clamp(v, float(pmin) / pdef, float(pmax) / pdef)
                    else:
                        v = _clamp(v, 0.0, 2.0)
                elif blend == "ADD":
                    v = _clamp(v, float(pmin) - float(pdef), float(pmax) - float(pdef))
            entries.append({"parameter": pname, "blend": blend, "value": round(v, 4)})
        out[eid] = entries
    return out


def build_expression_put_specs(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str = "standard",
) -> dict[str, dict[str, Any]]:
    """Wrap `build_expressive_presets` into full PSD2Live `expression_put` payload dicts."""
    presets = build_expressive_presets(available_params, param_ranges, style=style)
    out: dict[str, dict[str, Any]] = {}
    for eid, entries in presets.items():
        disp, fin, fout = _EXPR_META[eid]
        out[eid] = {
            "id": eid,
            "name": disp,
            "fade_in": fin,
            "fade_out": fout,
            "entries": entries,
        }
    return out


def build_webgl_expression_overrides(
    available_params: set[str],
    param_ranges: dict[str, tuple[float, float, float]],
    style: str = "standard",
) -> dict[str, dict[str, float]]:
    """Build synchronized WebGL `p2l_set_parameter_override` profiles for all 7 expressions.

    Ensures WebGL runtime overrides match PSD2Live native `.exp3.json` / `.p2lrt` `EXPR`,
    guaranteeing `sleepy` keeps eyes locked at `0.0` over `Idle` blinks, `angry` holds
    `EyeOpen ~ 1.28` over `brow.lid-coupling`, and `surprised` opens cleanly.
    """
    presets = build_expressive_presets(available_params, param_ranges, style=style)
    overrides: dict[str, dict[str, float]] = {}
    for eid, entries in presets.items():
        ov: dict[str, float] = {}
        for ent in entries:
            pid = ent["parameter"]
            blend = ent["blend"]
            val = float(ent["value"])
            pmin, pdef, pmax = param_ranges.get(pid, (-100.0, 0.0, 100.0))
            if blend == "OVERWRITE":
                target = val
            elif blend == "MULTIPLY":
                target = pdef * val
            else:  # ADD
                target = pdef + val
            ov[pid] = round(_clamp(target, float(pmin), float(pmax)), 4)
        overrides[eid] = ov
    return overrides


# ---------------------------------------------------------------------------
# 5. Built-In Quantitative Biomechanics Self-Test (`python engine/biomechanics.py`)
# ---------------------------------------------------------------------------

def _default_test_ranges() -> dict[str, tuple[float, float, float]]:
    return {
        "ParamAngleX": (-30.0, 0.0, 30.0),
        "ParamAngleY": (-20.0, 0.0, 20.0),
        "ParamAngleZ": (-30.0, 0.0, 30.0),
        "ParamCheek": (0.0, 0.0, 1.0),
        "ParamGloom": (0.0, 0.0, 1.0),
        "ParamEyeLOpen": (0.0, 1.0, 2.0),
        "ParamEyeROpen": (0.0, 1.0, 2.0),
        "ParamEyeBallX": (-1.0, 0.0, 1.0),
        "ParamEyeBallY": (-1.0, 0.0, 1.0),
        "ParamEyeBallForm": (-1.0, 0.0, 1.0),
        "ParamEyeLSmile": (0.0, 0.0, 1.0),
        "ParamEyeRSmile": (0.0, 0.0, 1.0),
        "ParamEyeLForm": (-1.0, 0.0, 1.0),
        "ParamEyeRForm": (-1.0, 0.0, 1.0),
        "ParamEyeLSquint": (0.0, 0.0, 1.0),
        "ParamEyeRSquint": (0.0, 0.0, 1.0),
        "ParamBrowLY": (-1.0, 0.0, 1.0),
        "ParamBrowRY": (-1.0, 0.0, 1.0),
        "ParamBrowLX": (-1.0, 0.0, 1.0),
        "ParamBrowRX": (-1.0, 0.0, 1.0),
        "ParamBrowLAngle": (-1.0, 0.0, 1.0),
        "ParamBrowRAngle": (-1.0, 0.0, 1.0),
        "ParamBrowLForm": (-1.0, 0.0, 1.0),
        "ParamBrowRForm": (-1.0, 0.0, 1.0),
        "ParamMouthForm": (-1.0, 0.0, 1.0),
        "ParamMouthOpenY": (0.0, 0.0, 1.0),
        "ParamMouthCornerL": (-1.0, 0.0, 1.0),
        "ParamMouthCornerR": (-1.0, 0.0, 1.0),
        "ParamMouthPuckerWiden": (-1.0, 0.0, 1.0),
        "ParamMouthShrug": (0.0, 0.0, 1.0),
        "ParamA": (0.0, 0.0, 1.0),
        "ParamO": (0.0, 0.0, 1.0),
        "ParamBodyAngleX": (-10.0, 0.0, 10.0),
        "ParamBodyAngleY": (-10.0, 0.0, 10.0),
        "ParamBodyAngleZ": (-10.0, 0.0, 10.0),
        "ParamBodyLean": (-10.0, 0.0, 10.0),
        "ParamBreath": (0.0, 0.0, 1.0),
        "ParamBustY": (-1.0, 0.0, 1.0),
        "ParamSkelUpperBody": (-30.0, 0.0, 30.0),
        "ParamSkelLowerBody": (-20.0, 0.0, 20.0),
        "ParamArmLA": (-90.0, 0.0, 150.0),
        "ParamArmLB": (-150.0, 0.0, 150.0),
        "ParamHandL": (-90.0, 0.0, 90.0),
        "ParamArmRA": (-90.0, 0.0, 150.0),
        "ParamArmRB": (-150.0, 0.0, 150.0),
        "ParamHandR": (-90.0, 0.0, 90.0),
        "ParamLegLA": (-60.0, 0.0, 120.0),
        "ParamLegLB": (-120.0, 0.0, 120.0),
        "ParamFootL": (-60.0, 0.0, 60.0),
        "ParamLegRA": (-60.0, 0.0, 120.0),
        "ParamLegRB": (-120.0, 0.0, 120.0),
        "ParamFootR": (-60.0, 0.0, 60.0),
        "ParamSkelCrouch": (0.0, 0.0, 1.0),
        "ParamSkelWeight": (-1.0, 0.0, 1.0),
        "ParamSkelHop": (0.0, 0.0, 1.0),
    }


def _curve_map(clip: dict[str, Any]) -> dict[str, list[tuple[float, float]]]:
    return {
        c["parameter"]: [(k["time"], k["value"]) for k in c["keys"]]
        for c in clip["curves"]
    }


def _eval_linear(pts: list[tuple[float, float]], t: float) -> float:
    if t <= pts[0][0]:
        return pts[0][1]
    if t >= pts[-1][0]:
        return pts[-1][1]
    for i in range(len(pts) - 1):
        t0, v0 = pts[i]
        t1, v1 = pts[i + 1]
        if t0 <= t <= t1:
            u = (t - t0) / max(1e-9, t1 - t0)
            return v0 + (v1 - v0) * u
    return pts[-1][1]


def _peak_time_in_window(pts: list[tuple[float, float]], t_lo: float, t_hi: float) -> float:
    best_t, best_v = t_lo, -1e18
    for t, v in pts:
        if t_lo <= t <= t_hi and v > best_v:
            best_v = v
            best_t = t
    return best_t


def _run_self_test() -> None:
    ranges = _default_test_ranges()
    avail = set(ranges.keys())

    for style, tilt in (("standard", 0.0), ("gentle", -16.0)):
        clips = build_biomech_clips(avail, ranges, style=style, head_tilt_deg=tilt)
        by_name = {c["name"]: c for c in clips}
        expected = {"Idle", "IdleCute", "Wave", "Crouch", "WeightShift", "Cheer", "Sway", "HeadTilt"}
        assert set(by_name.keys()) == expected, f"Missing clips: {expected - set(by_name.keys())}"

        # 1. Bounds & loop-closure assertions on EVERY clip & EVERY curve
        ceil_map = SAFE_CEILINGS[style]
        for cname, clip in by_name.items():
            dur = clip["duration"]
            assert clip["fps"] == 30
            for cv in clip["curves"]:
                pid = cv["parameter"]
                keys = cv["keys"]
                assert len(keys) >= 2
                assert abs(keys[0]["time"]) < 1e-6
                assert abs(keys[-1]["time"] - dur) < 1e-3
                # Seamless loop closure: |v(0) - v(T)| < 1e-3
                v0, vT = keys[0]["value"], keys[-1]["value"]
                assert abs(v0 - vT) < 1e-3, f"{style}/{cname}/{pid}: loop mismatch {v0} vs {vT}"
                pmin, _pdef, pmax = ranges[pid]
                slo, shi = ceil_map.get(pid, (pmin, pmax))
                lo, hi = max(pmin, slo) - 1e-4, min(pmax, shi) + 1e-4
                for k in keys:
                    val = k["value"]
                    assert lo <= val <= hi, f"{style}/{cname}/{pid}@{k['time']}: {val} outside [{lo}, {hi}]"

        # 2. Contrapposto sign inversion on WeightShift (pelvis vs thoracic vs vestibular head!)
        ws = _curve_map(by_name["WeightShift"])
        t_left = 0.90
        lb_v = _eval_linear(ws["ParamSkelLowerBody"], t_left)
        ub_v = _eval_linear(ws["ParamSkelUpperBody"], t_left + LAG_THORAX)
        bz_v = _eval_linear(ws["ParamBodyAngleZ"], t_left + LAG_THORAX)
        hz_v = _eval_linear(ws["ParamAngleZ"], t_left + LAG_HEAD)
        assert lb_v > 2.0, f"{style} WeightShift pelvis tilt too small: {lb_v}"
        assert ub_v < -1.0, f"{style} WeightShift upper body must oppose pelvis: lb={lb_v}, ub={ub_v}"
        assert bz_v < -1.0, f"{style} WeightShift BodyAngleZ must oppose pelvis: lb={lb_v}, bz={bz_v}"
        assert hz_v > 1.0, f"{style} WeightShift head AngleZ must stabilize against BodyAngleZ: bz={bz_v}, hz={hz_v}"
        # Verify unweighted leg vs stance leg asymmetry (zero symmetric frog bow)
        leg_r = _eval_linear(ws["ParamLegRA"], t_left)
        leg_l = _eval_linear(ws["ParamLegLA"], t_left)
        assert leg_r > leg_l + 1.0, f"{style} WeightShift should soften free leg more than stance leg: R={leg_r}, L={leg_l}"

        # 3. Strict hierarchical phase-lag ordering AND shoulder-led anti-kink ratio on Wave & Cheer!
        wv = _curve_map(by_name["Wave"])
        # First wave peak around t ~ 0.90..1.35s
        t_ra = _peak_time_in_window(wv["ParamArmRA"], 0.80, 1.30)
        t_rb = _peak_time_in_window(wv["ParamArmRB"], 0.80, 1.35)
        t_hd = _peak_time_in_window(wv["ParamHandR"], 0.85, 1.45)
        assert t_ra < t_rb < t_hd, f"{style} Wave phase lag violated: ArmRA={t_ra:.3f}s, ArmRB={t_rb:.3f}s, HandR={t_hd:.3f}s"
        max_wv_ra = max(v for _, v in wv["ParamArmRA"])
        max_wv_rb = max(v for _, v in wv["ParamArmRB"])
        max_wv_la = max(v for _, v in wv["ParamArmLA"])
        assert max_wv_ra > max_wv_rb + 25.0, f"{style} Wave must be shoulder-led (anti-kink): RA={max_wv_ra}, RB={max_wv_rb}"
        assert max_wv_la >= 14.0, f"{style} Wave opposite arm must counterbalance (not frozen): LA={max_wv_la}"
        ch = _curve_map(by_name["Cheer"])
        max_ch_ra = max(v for _, v in ch["ParamArmRA"])
        max_ch_rb = max(v for _, v in ch["ParamArmRB"])
        assert max_ch_ra > max_ch_rb + 25.0, f"{style} Cheer must be shoulder-led (anti-kink): RA={max_ch_ra}, RB={max_ch_rb}"
        if style == "gentle":
            assert max_wv_rb <= 22.0 and max_ch_rb <= 22.0, f"gentle elbow crease risk: wv_rb={max_wv_rb}, ch_rb={max_ch_rb}"

        # 4. True Hip-Hinge Crouch assertions (torso forward pitch, head counter-pitch, NO frog bow!)
        cr = _curve_map(by_name["Crouch"])
        by_mid = _eval_linear(cr["ParamBodyAngleY"], 1.10)
        hy_mid = _eval_linear(cr["ParamAngleY"], 1.16)
        max_leg_a = max(max(v for _, v in cr["ParamLegRA"]), max(v for _, v in cr["ParamLegLA"]))
        assert by_mid < -6.0, f"{style} Crouch BodyAngleY must pitch forward strongly: {by_mid}"
        assert hy_mid > 5.0, f"{style} Crouch AngleY must counter-pitch upward: {hy_mid}"
        assert max_leg_a <= 3.5, f"{style} Crouch frog-leg bow detected: max LegA={max_leg_a}"

        # 5. Living Idle natural blink assertion (min EyeOpen == 0.0!)
        idl = _curve_map(by_name["Idle"])
        min_eye_l = min(v for _, v in idl["ParamEyeLOpen"])
        min_eye_r = min(v for _, v in idl["ParamEyeROpen"])
        assert min_eye_l == 0.0 and min_eye_r == 0.0, f"{style} Idle must close eyes cleanly to 0.0"

        # 6. Calibrated 7-expression presets + WebGL overrides assertions
        presets = build_expressive_presets(avail, ranges, style=style)
        overrides = build_webgl_expression_overrides(avail, ranges, style=style)
        expected_exprs = {"smile", "angry", "sleepy", "sad", "shy", "surprised", "gloom"}
        assert set(presets.keys()) == expected_exprs
        assert set(overrides.keys()) == expected_exprs
        # Check sleepy sealed eyes & zero EyeForm distortion
        assert overrides["sleepy"]["ParamEyeLOpen"] == 0.0
        assert overrides["sleepy"]["ParamEyeROpen"] == 0.0
        assert overrides["sleepy"]["ParamEyeLForm"] == 0.0
        # Check angry calibrated bright eyes (no 3/4 rim over-stretch, crisp fierce brows & pout)
        assert 1.20 <= overrides["angry"]["ParamEyeLOpen"] <= 1.28
        assert overrides["angry"]["ParamEyeLForm"] == 0.0
        assert overrides["angry"]["ParamBrowLAngle"] <= -0.95
        assert overrides["angry"]["ParamMouthOpenY"] >= 0.16
        # Check Cheer vertical impulse stays gentle for live XPBD hair stability
        ch = _curve_map(by_name["Cheer"])
        assert max(abs(v) for _, v in ch["ParamSkelHop"]) == 0.0
        assert max(v for _, v in ch["ParamBodyAngleY"]) <= 4.3
        assert min(v for _, v in ch["ParamBodyAngleY"]) >= -2.5
        # Check smile distinctly joyful & open vs Neutral
        assert overrides["smile"]["ParamMouthForm"] >= 0.95
        assert overrides["smile"]["ParamMouthOpenY"] >= 0.25
        assert overrides["smile"]["ParamEyeLSmile"] >= 0.75
        assert overrides["smile"]["ParamCheek"] >= 0.95
        # Check every override inside true param_ranges
        for eid, ov in overrides.items():
            for pid, val in ov.items():
                pmin, _pdef, pmax = ranges[pid]
                assert pmin - 1e-4 <= val <= pmax + 1e-4, f"{style}/{eid}/{pid}={val} out of [{pmin},{pmax}]"

        print(
            f"[PASS] style={style:8s} | 8 clips (loops <1e-3, bounds OK) | "
            f"Contrapposto(lb={lb_v:+.2f}, ub={ub_v:+.2f}, bz={bz_v:+.2f}, hz={hz_v:+.2f}) | "
            f"WaveLag(ArmRA={t_ra:.2f}s < ArmRB={t_rb:.2f}s < HandR={t_hd:.2f}s) | "
            f"Crouch(BodyY={by_mid:+.2f}, HeadY={hy_mid:+.2f}, maxLegA={max_leg_a:.2f}) | "
            f"7 exprs OK"
        )


if __name__ == "__main__":
    _run_self_test()
