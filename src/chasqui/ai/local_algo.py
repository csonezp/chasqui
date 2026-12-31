"""Professional sports-science local scoring algorithm provider (`local_algo` v2).

Grounded in peer-reviewed running physiology & training science literature:
- Jack Daniels & Jimmy Gilbert (1979/2014): VO2 kinetics, VDOT & inverse race prediction
- Swain & Leutholtz (1997) / Cunha (2011) & Firstbeat: Steady-state submaximal upright-HRR VO2max estimation
- Strava Engineering (2017): Empirical HR-based Grade Adjusted Pace (accounting for downhill eccentric braking)
- Smyth & Muniz-Pumares (MSSE 2020) & Vickers & Vertosick (2016): Training MMP/CS & recreational marathon durability
- Maunder (2021) & Jones (2024): Physiological durability & regularized effort-aligned cardiac drift
- Banister (1991), Foster (1998) & Impellizzeri (2020): Exponential TRIMP, ATL/CTL/TSB & training monotony
- Stephen Seiler (2010, IJSPP): Polarized intensity zones & structured-lap training intent classification
- Heiderscheit (2011) & Moore (2016, Sports Med.): Speed-adjusted running economy & biomechanics norms
"""

import itertools
import json
import math
import re

from chasqui.ai.physiology import (
    DEFAULT_ITRA_SCORE_MODEL,
    ability_to_vdot,
    fit_critical_speed,
    itra_category_and_points,
    itra_score_from_time,
    predict_overall_itra_index,
    predict_road_chasqui_v2,
    predict_road_custom_seconds,
    predict_road_emig_peltonen,
    predict_road_ensemble,
    predict_road_hybrid_v24_plus,
    predict_road_runalyze_shape,
    predict_road_vickers_smyth,
    predict_single_itra_score,
    predict_trail_chasqui_v2,
    predict_trail_custom_seconds,
    predict_trail_emig_itra,
    predict_trail_ensemble,
    predict_trail_hybrid_v24_plus,
    predict_trail_runalyze_climb,
    predict_trail_trap_piecewise,
    solve_daniels_race_seconds,
)
from chasqui.ai.schemas import (
    BaselineReportOutput,
    PeriodicReportOutput,
    SingleEvaluationOutput,
    WindowBatchEvaluationOutput,
    normalize_trail_breakdown,
)
from chasqui.fit.features import (
    estimate_submax_vdot,
    estimate_vdot,
    vdot_to_ability_score,
)

# Decoupled Layer-1 physiological model registry (default: calibrated v2.0 baseline)
PHYSIOLOGY_VARIANTS = {
    "v2.0": {
        "label": "Chasqui v2.0 标定基线（Daniels + 亚线性耐久 + TRAP-ITRA）",
        "road": predict_road_chasqui_v2,
        "trail": predict_trail_chasqui_v2,
        "use_cs": False,
    },
    "v2.1": {
        "label": "v2.1 Emig-Peltonen 对数耐力 + Emig-ITRA",
        "road": predict_road_emig_peltonen,
        "trail": predict_trail_emig_itra,
        "use_cs": False,
    },
    "v2.2": {
        "label": "v2.2 Runalyze Marathon Shape + Climb Shape",
        "road": predict_road_runalyze_shape,
        "trail": predict_trail_runalyze_climb,
        "use_cs": False,
    },
    "v2.3": {
        "label": "v2.3 Vickers-Smyth 速度跑量转换 + TRAP 两段式超马",
        "road": predict_road_vickers_smyth,
        "trail": predict_trail_trap_piecewise,
        "use_cs": False,
    },
    "v2.4": {
        "label": "v2.4 90d Critical Speed (CS/D') 融合 + 多模型集成",
        "road": predict_road_ensemble,
        "trail": predict_trail_ensemble,
        "use_cs": True,
    },
    "v2.4+": {
        "label": "v2.4+ 混合最优引擎（90d CS/D' + 分距路跑集成 + TRAP/Emig-ITRA）",
        "road": predict_road_hybrid_v24_plus,
        "trail": predict_trail_hybrid_v24_plus,
        "use_cs": True,
    },
}
DEFAULT_PHYSIOLOGY_VARIANT = "v2.4+"

PRESETS = {
    "balanced_v1": {
        "label": "综合标准模型",
        "road_weights": {
            "endurance": 0.25,
            "speed": 0.25,
            "aerobic_efficiency": 0.25,
            "running_economy": 0.10,
            "consistency": 0.15,
        },
        "trail_weights": {
            "aerobic_base": 0.35,
            "climbing": 0.20,
            "trail_gap_efficiency": 0.15,
            "mountain_endurance": 0.20,
            "downhill_control": 0.10,
        },
        "lr_scale": 1.0,
    },
    "endurance_focus": {
        "label": "耐力与长距离导向",
        "road_weights": {
            "endurance": 0.30,
            "speed": 0.20,
            "aerobic_efficiency": 0.25,
            "running_economy": 0.10,
            "consistency": 0.15,
        },
        "trail_weights": {
            "aerobic_base": 0.35,
            "climbing": 0.15,
            "trail_gap_efficiency": 0.15,
            "mountain_endurance": 0.25,
            "downhill_control": 0.10,
        },
        "lr_scale": 0.95,
    },
    "speed_focus": {
        "label": "速度与阈值导向",
        "road_weights": {
            "endurance": 0.20,
            "speed": 0.32,
            "aerobic_efficiency": 0.23,
            "running_economy": 0.12,
            "consistency": 0.13,
        },
        "trail_weights": {
            "aerobic_base": 0.40,
            "climbing": 0.20,
            "trail_gap_efficiency": 0.15,
            "mountain_endurance": 0.15,
            "downhill_control": 0.10,
        },
        "lr_scale": 1.08,
    },
    "trail_focus": {
        "label": "越野与爬升导向",
        "road_weights": {
            "endurance": 0.25,
            "speed": 0.22,
            "aerobic_efficiency": 0.25,
            "running_economy": 0.13,
            "consistency": 0.15,
        },
        "trail_weights": {
            "aerobic_base": 0.30,
            "climbing": 0.25,
            "trail_gap_efficiency": 0.15,
            "mountain_endurance": 0.20,
            "downhill_control": 0.10,
        },
        "lr_scale": 1.0,
    },
}

CRITICAL_RUN_TYPES = {"race", "test", "time_trial", "trail_race", "long_trail"}
RECOVERY_RUN_TYPES = {"recovery_run", "easy_run"}

RUN_TYPE_LABELS = {
    "race": "比赛 / 能力测试",
    "trail_race": "越野赛 / 高强度越野测试",
    "long_trail": "长距离越野拉练",
    "trail_run": "山野越野拉练",
    "interval_run": "间歇速度训练",
    "tempo_run": "乳酸阈值节奏跑",
    "progression_run": "渐加速有氧节奏跑",
    "long_run": "长距离耐力跑（LSD）",
    "aerobic_base": "有氧基础巡航跑",
    "easy_run": "轻松有氧跑",
    "recovery_run": "轻松恢复跑",
}


def _clamp(value, low=0.0, high=100.0):
    return max(low, min(high, value))


def _r1(value):
    return round(float(value), 1)


def _fmt_pace(sec_per_km):
    if not sec_per_km or sec_per_km <= 0:
        return "—"
    rounded = round(sec_per_km)
    return f"{rounded // 60}:{rounded % 60:02d}/km"


def _fmt_race_clock(total_seconds):
    sec = max(60, round(total_seconds))
    hours, rem = divmod(sec, 3600)
    minutes, secs = divmod(rem, 60)
    secs = int(round(secs / 5.0) * 5)
    if secs == 60:
        minutes += 1
        secs = 0
    if minutes == 60:
        hours += 1
        minutes = 0
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


_ability_to_vdot = ability_to_vdot
_solve_daniels_race_seconds = solve_daniels_race_seconds


def _fmt_trail_clock(total_seconds, step_min=5):
    """Format multi-hour trail finish time cleanly as e.g. `2h35m`."""
    mins = max(30, int(round((total_seconds / 60.0) / step_min) * step_min))
    hours, rem = divmod(mins, 60)
    return f"{hours}h{rem:02d}m"


def _predict_trail_mid_seconds(
    trail_score,
    trail_breakdown=None,
    weekly_climb=None,
    longest_itra_eq_km=None,
    variant=DEFAULT_PHYSIOLOGY_VARIANT,
):
    tb = normalize_trail_breakdown(trail_breakdown) or {}
    aero = float(tb.get("aerobic_base", trail_score))
    climb = float(tb.get("climbing", trail_score))
    gap_eff = float(tb.get("trail_gap_efficiency", trail_score))
    mtn_endur = float(tb.get("mountain_endurance", trail_score))
    downhill = float(tb.get("downhill_control", trail_score))

    engine_score = _clamp(
        0.42 * aero + 0.23 * climb + 0.20 * gap_eff + 0.15 * downhill,
        15.0,
        98.0,
    )
    trail_vdot = _clamp(_ability_to_vdot(engine_score), 20.0, 82.0)
    tech_skill = (0.55 * climb + 0.45 * downhill) / 100.0
    tech_factor = _clamp(1.24 - 0.14 * tech_skill, 1.10, 1.24)

    spec_cfg = PHYSIOLOGY_VARIANTS.get(variant) or PHYSIOLOGY_VARIANTS[DEFAULT_PHYSIOLOGY_VARIANT]
    return spec_cfg["trail"](
        trail_vdot,
        tech_factor,
        weekly_climb=weekly_climb,
        longest_itra_eq_km=longest_itra_eq_km,
        mtn_endur=mtn_endur,
    )


def estimate_trail_times(
    trail_score,
    trail_breakdown=None,
    weekly_climb=None,
    longest_itra_eq_km=None,
    variant=DEFAULT_PHYSIOLOGY_VARIANT,
):
    """Generate realistic ITRA-standard 20K/30K/50K/100K trail finish time ranges.

    Delegates midpoint physiological prediction to Layer 1 (`chasqui.ai.physiology`),
    then applies empirically calibrated mountain variance intervals.

    Reference technical courses (moderate mountain trail difficulty):
    - 20K (+1000m) = 30 km-eq
    - 30K (+1500m) = 45 km-eq
    - 50K (+2500m) = 75 km-eq
    - 100K (+5000m) = 150 km-eq
    """
    mids = _predict_trail_mid_seconds(
        trail_score,
        trail_breakdown,
        weekly_climb=weekly_climb,
        longest_itra_eq_km=longest_itra_eq_km,
        variant=variant,
    )
    # Empirically calibrated mountain course variance intervals (TRAP 32k ITRA finishes)
    bands = [("20k", 0.085, 5), ("30k", 0.095, 5), ("50k", 0.110, 5), ("100k", 0.130, 10)]
    out = {}
    for key, half_band, step_m in bands:
        mid_s = mids[key]
        out[key] = f"{_fmt_trail_clock(mid_s * (1.0 - half_band), step_m)} - {_fmt_trail_clock(mid_s * (1.0 + half_band), step_m)}"
    return out


def _estimate_race_times(
    road_score,
    aerobic_score,
    endurance_score,
    speed_score,
    consistency_score,
    weekly_km=None,
    longest_km=None,
    variant=DEFAULT_PHYSIOLOGY_VARIANT,
    cs_vdot=None,
):
    """Generate realistic 5K/10K/HM/FM race time ranges via decoupled Layer 1 physiology.

    Anchors aerobic speed directly from physiological aerobic+speed VDOT, delegates
    distance-durability conversion to `chasqui.ai.physiology`, and wraps midpoint times
    in consistency-scaled prediction intervals calibrated to recreational race variance.
    """
    vdot_aero = _ability_to_vdot(aerobic_score)
    vdot_spd = _ability_to_vdot(speed_score)
    base_vdot = _clamp(0.55 * vdot_aero + 0.45 * vdot_spd, 18.0, 84.0)

    spec_cfg = PHYSIOLOGY_VARIANTS.get(variant) or PHYSIOLOGY_VARIANTS[DEFAULT_PHYSIOLOGY_VARIANT]
    road_fn = spec_cfg["road"]
    kwargs = {
        "weekly_km": weekly_km,
        "longest_km": longest_km,
        "endurance_score": endurance_score,
    }
    if spec_cfg.get("use_cs"):
        kwargs["cs_vdot"] = cs_vdot
    mids = road_fn(base_vdot, **kwargs)

    # Calibrated recreational race-day variance bands (Vickers 2016 target ~55-65% empirical hit-rate)
    specs = [
        ("5k", 0.024),
        ("10k", 0.030),
        ("half_marathon", 0.042),
        ("marathon", 0.055),
    ]
    band_scale = _clamp(1.18 - (consistency_score / 260.0), 0.82, 1.18)
    out = {}
    for key, half_band in specs:
        mid_s = mids[key]
        spread = half_band * band_scale
        out[key] = f"{_fmt_race_clock(mid_s * (1.0 - spread))} - {_fmt_race_clock(mid_s * (1.0 + spread))}"
    return out


def parse_target_duration_seconds(raw_target: str | None, reference_s: float) -> float | None:
    """Parse common Chinese/international race target strings into seconds.

    Handles `H:MM:SS`, `MM:SS` / `H:MM` (disambiguated against reference_s),
    `6h30m`, `6小时30分`, `6.5h`, `破4`, `破330`, `破145`, `sub 40`, etc.
    Returns None safely for free-form text or implausible values.
    """
    if not raw_target or not isinstance(raw_target, str):
        return None
    text = raw_target.strip()
    if not text:
        return None
    cleaned = re.sub(r"[（(].*?[）)]", "", text).strip()
    had_sub_prefix = bool(re.match(r"^(?:破|跑进|sub|under|<|≤)\s*", cleaned, flags=re.IGNORECASE))
    cleaned = re.sub(r"^(?:目标|争取|预计|约|大约|控制在|跑进|sub|under|<|≤)\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*(?:以内|左右|内|完赛|上下)$", "", cleaned).strip()
    if not cleaned:
        return None

    candidate: float | None = None

    # 1. H:MM:SS (e.g. 1:35:00, 3:29:59, 12:30:00)
    m = re.fullmatch(r"(\d{1,2})[:：](\d{1,2})[:：](\d{1,2})", cleaned)
    if m:
        h, mins, secs = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if mins < 60 and secs < 60:
            candidate = h * 3600 + mins * 60 + secs

    # 2. A:B (disambiguate H:MM vs MM:SS using reference_s)
    if candidate is None:
        m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", cleaned)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if b < 60:
                as_hm = a * 3600 + b * 60
                as_ms = a * 60 + b
                if reference_s > 0:
                    ratio_hm = abs(math.log(max(1.0, as_hm) / reference_s))
                    ratio_ms = abs(math.log(max(1.0, as_ms) / reference_s))
                    candidate = as_hm if ratio_hm <= ratio_ms else as_ms
                else:
                    candidate = as_ms if a >= 12 else as_hm

    # 3. XhYmZs / X小时Y分 / X小时半 / X.Xh / Xm
    if candidate is None:
        m = re.fullmatch(r"(\d{1,2})\s*(?:个?半\s*小时|小时半)", cleaned)
        if m:
            candidate = int(m.group(1)) * 3600 + 1800
    if candidate is None:
        m = re.fullmatch(
            r"(\d{1,2})\s*(?:h|hr|hrs|小时|时)\s*(\d{1,2})?\s*(?:m|min|分钟|分)?(?:\s*(\d{1,2})\s*(?:s|sec|秒))?",
            cleaned,
            flags=re.IGNORECASE,
        )
        if m:
            h = int(m.group(1))
            mins = int(m.group(2) or 0)
            secs = int(m.group(3) or 0)
            if mins < 60 and secs < 60:
                candidate = h * 3600 + mins * 60 + secs
    if candidate is None:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|小时)", cleaned, flags=re.IGNORECASE)
        if m:
            candidate = float(m.group(1)) * 3600.0
    if candidate is None:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:m|min|分钟|分)", cleaned, flags=re.IGNORECASE)
        if m:
            candidate = float(m.group(1)) * 60.0

    # 4. Chinese/English runner shorthand: 破4 / sub 4 / 破330 / 破145 / sub 40
    if candidate is None:
        m = re.fullmatch(r"(?:破\s*)?(\d)(\d{2})", cleaned)
        if m:
            h, mins = int(m.group(1)), int(m.group(2))
            if mins < 60 and h >= 1:
                candidate = h * 3600 + mins * 60
    if candidate is None:
        m = re.fullmatch(r"(?:破\s*)?(\d{1,2})(?:\s*(?:小时|h))?", cleaned, flags=re.IGNORECASE)
        if m and (had_sub_prefix or cleaned.startswith("破")):
            n = int(m.group(1))
            if n <= 24 and reference_s >= 3000:
                candidate = n * 3600.0
            elif n >= 12:
                candidate = n * 60.0

    if candidate is None or candidate <= 0:
        return None
    if reference_s > 0 and not (0.25 * reference_s <= candidate <= 4.0 * reference_s):
        return None
    return float(candidate)


def _fmt_gap_duration_zh(abs_seconds: float) -> str:
    mins = max(1, round(abs_seconds / 60.0))
    if mins >= 60:
        h, m = divmod(mins, 60)
        return f"{h}小时{m}分钟" if m else f"{h}小时"
    return f"{mins}分钟"


def estimate_goal_prediction(
    goal: dict,
    snapshot: dict | None,
    *,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    cs_vdot: float | None = None,
    itra_score_model: str = DEFAULT_ITRA_SCORE_MODEL,
) -> dict | None:
    """Compute live pure-local finish-time prediction, target gap, and readiness for a custom race goal."""
    if not isinstance(snapshot, dict) or not isinstance(goal, dict):
        return None
    try:
        d_km = float(goal.get("distance_km") or 0.0)
        elev_m = max(0.0, float(goal.get("elevation_m") or 0.0))
    except (TypeError, ValueError):
        return None
    if d_km < 1.0 or d_km > 350.0:
        return None

    g_type = "trail" if goal.get("type") == "trail" else "road"
    km_eff = round(d_km + elev_m / 100.0, 1)

    if g_type == "trail":
        trail_score = float(snapshot.get("trail_ability_score") or snapshot.get("road_ability_score") or 50.0)
        tb = normalize_trail_breakdown(snapshot.get("trail_breakdown")) or {}
        aero = float(tb.get("aerobic_base", trail_score))
        climb = float(tb.get("climbing", trail_score))
        gap_eff = float(tb.get("trail_gap_efficiency", trail_score))
        mtn_endur = float(tb.get("mountain_endurance", trail_score))
        downhill = float(tb.get("downhill_control", trail_score))

        engine_score = _clamp(0.42 * aero + 0.23 * climb + 0.20 * gap_eff + 0.15 * downhill, 15.0, 98.0)
        trail_vdot = _clamp(_ability_to_vdot(engine_score), 20.0, 82.0)
        tech_skill = (0.55 * climb + 0.45 * downhill) / 100.0
        tech_factor = _clamp(1.24 - 0.14 * tech_skill, 1.10, 1.24)

        pred = predict_trail_custom_seconds(
            trail_vdot,
            tech_factor,
            d_km,
            elev_m,
            weekly_climb=weekly_climb,
            longest_itra_eq_km=longest_itra_eq_km,
            mtn_endur=mtn_endur,
        )
        mid_s = pred["mid_s"]
        spread = pred["half_band"]
        low_s = mid_s * (1.0 - spread)
        high_s = mid_s * (1.0 + spread)
        step_m = 5 if km_eff <= 100.0 else 10
        estimated_range = f"{_fmt_trail_clock(low_s, step_m)} - {_fmt_trail_clock(high_s, step_m)}"
        confidence = str(snapshot.get("trail_confidence") or "low")
        readiness_pct = round(_clamp(pred["readiness_ratio"] * 100.0, 0.0, 100.0))
        if readiness_pct >= 80:
            readiness_level = "high"
            readiness_note = "近6周爬升量与长距离拉练准备度扎实"
        elif readiness_pct >= 55:
            readiness_level = "moderate"
            if weekly_climb is not None and longest_itra_eq_km is not None:
                readiness_note = (
                    f"近6周周爬升 {round(weekly_climb)}m / 最长 {longest_itra_eq_km:.0f} km-eq，"
                    f"稳步补强爬升耐力可进一步提速"
                )
            else:
                readiness_note = "山地耐力处于稳步积累期，建议按赛程补足长距离爬升拉练"
        else:
            readiness_level = "low"
            if weekly_climb is not None and longest_itra_eq_km is not None:
                readiness_note = (
                    f"近6周周爬升({round(weekly_climb)}m)或单次最长({longest_itra_eq_km:.0f} km-eq)明显偏低，"
                    f"后半程掉速风险较高"
                )
            else:
                readiness_note = "近期越野爬升样本偏少，建议循序增加连续爬升拉练"

        itra_cat, itra_pts = itra_category_and_points(km_eff)
        expected_itra = (
            itra_score_from_time(d_km, elev_m, mid_s, score_model=itra_score_model)
            if d_km >= 5.0 and km_eff >= 8.0
            else None
        )
    else:
        road_score = float(snapshot.get("road_ability_score") or 50.0)
        dims = snapshot.get("road_five_dimensions") or {}
        aerobic = float(dims.get("aerobic_efficiency", road_score))
        endurance = float(dims.get("endurance", road_score))
        speed = float(dims.get("speed", road_score))
        consistency = float(dims.get("consistency", road_score))
        base_vdot = _clamp(0.55 * _ability_to_vdot(aerobic) + 0.45 * _ability_to_vdot(speed), 18.0, 84.0)

        pred = predict_road_custom_seconds(
            base_vdot,
            d_km,
            elevation_m=elev_m,
            weekly_km=weekly_km,
            longest_km=longest_km,
            endurance_score=endurance,
            cs_vdot=cs_vdot,
        )
        mid_s = pred["mid_s"]
        band_scale = _clamp(1.18 - (consistency / 260.0), 0.82, 1.18)
        spread = pred["half_band_base"] * band_scale
        low_s = mid_s * (1.0 - spread)
        high_s = mid_s * (1.0 + spread)
        estimated_range = f"{_fmt_race_clock(low_s)} - {_fmt_race_clock(high_s)}"
        confidence = str(snapshot.get("road_confidence") or "medium")
        readiness_pct = round(_clamp(pred["readiness_ratio"] * 100.0, 0.0, 100.0))
        if readiness_pct >= 80:
            readiness_level = "high"
            readiness_note = "近6周跑量与长距离基础扎实，当前距离耐久度良好"
        elif readiness_pct >= 55:
            readiness_level = "moderate"
            if weekly_km is not None and longest_km is not None:
                readiness_note = (
                    f"近6周周跑量 {weekly_km:.0f}km / 最长 {longest_km:.0f}km，"
                    f"稳步拉长单次有氧距离有助于后半程稳配速"
                )
            else:
                readiness_note = "耐力底座稳步提升中，建议保持规律周跑量与长距离拉练"
        else:
            readiness_level = "low"
            if weekly_km is not None and longest_km is not None:
                readiness_note = (
                    f"近6周周跑量({weekly_km:.0f}km)与最长单次({longest_km:.0f}km)低于目标赛程建议，"
                    f"补足耐力跑量可显著压缩完赛时间"
                )
            else:
                readiness_note = "当前跑量储备偏低，建议先夯实有氧跑量再冲击目标成绩"
        if weekly_km is None:
            readiness_note = "近期周跑量未知，准备度按当前耐力水平估算"

        itra_cat, itra_pts, expected_itra = None, None, None

    avg_pace_s = mid_s / d_km
    target_s = parse_target_duration_seconds(goal.get("target"), mid_s)
    target_formatted = None
    target_delta_s = None
    target_status = None
    target_status_label = None
    target_gap_label = None
    if target_s is not None:
        target_formatted = _fmt_trail_clock(target_s, 1) if (g_type == "trail" and target_s >= 7200) else _fmt_race_clock(target_s)
        target_delta_s = round(mid_s - target_s)
        if target_s >= high_s:
            target_status = "achievable"
            target_status_label = "当前能力大概率达标"
        elif target_s >= mid_s:
            target_status = "on_track"
            target_status_label = "当前能力基本覆盖"
        elif target_s >= low_s:
            target_status = "stretch"
            target_status_label = "发挥良好有望达成"
        elif target_s >= low_s * 0.92:
            target_status = "challenging"
            target_status_label = "有一定挑战"
        else:
            target_status = "ambitious"
            target_status_label = "差距较大 · 建议阶梯备赛"

        if abs(target_delta_s) < 60:
            target_gap_label = "与目标基本吻合"
        elif target_delta_s < 0:
            target_gap_label = f"预估快于目标约 {_fmt_gap_duration_zh(-target_delta_s)}"
        else:
            target_gap_label = f"距目标还差约 {_fmt_gap_duration_zh(target_delta_s)}"

    return {
        "type": g_type,
        "distance_km": round(d_km, 2),
        "elevation_m": round(elev_m, 0),
        "km_effort": km_eff,
        "estimated_range": estimated_range,
        "mid_seconds": round(mid_s),
        "low_seconds": round(low_s),
        "high_seconds": round(high_s),
        "avg_pace_s_per_km": round(avg_pace_s, 1),
        "avg_pace_fmt": _fmt_pace(avg_pace_s),
        "confidence": confidence,
        "readiness_pct": readiness_pct,
        "readiness_level": readiness_level,
        "readiness_note": readiness_note,
        "target_seconds": round(target_s) if target_s is not None else None,
        "target_formatted": target_formatted,
        "target_delta_s": target_delta_s,
        "target_status": target_status,
        "target_status_label_zh": target_status_label,
        "target_gap_label_zh": target_gap_label,
        "itra_category": itra_cat,
        "itra_points": itra_pts,
        "expected_itra_score": expected_itra,
    }


def _zone_shares(metrics):
    zones = metrics.get("hr_zones_s")
    if not zones or not isinstance(zones, list) or len(zones) != 5:
        return None
    total = sum(zones)
    if total <= 0:
        return None
    return [z / total for z in zones]


def _kalman_update(prior_val, obs_val, prior_sd, obs_sd, lr_scale=1.0, low=5.0, high=99.5):
    """Scalar Kalman update returning updated posterior value."""
    if obs_val is None or obs_sd is None:
        return _clamp(prior_val, low, high)
    p_var = (prior_sd**2) * lr_scale
    r_var = max(1e-3, obs_sd**2)
    gain = p_var / (p_var + r_var)
    return _clamp(prior_val + gain * (obs_val - prior_val), low, high)


def _infer_training_type(subtype, distance_m, duration_s, metrics, lthr, rest_hr, max_hr):
    """Structured-lap-aware + multi-signal Seiler/Daniels training intent classifier."""
    hrr = metrics.get("hr_reserve_pct")
    avg_hr = metrics.get("avg_hr")
    shares = _zone_shares(metrics)
    z12 = (shares[0] + shares[1]) if shares else None
    z34 = (shares[2] + shares[3]) if shares else None
    z45 = (shares[3] + shares[4]) if shares else None
    pace_cv = metrics.get("pace_cv")
    late_fade = metrics.get("late_fade_pct")
    elev = metrics.get("elevation_gain_m") or 0.0
    if_val = metrics.get("intensity_factor")
    vi_val = metrics.get("variability_index")
    anaer_te = metrics.get("anaerobic_training_effect") or 0.0
    aero_te = metrics.get("aerobic_training_effect") or 0.0
    lthr_ratio = (avg_hr / lthr) if avg_hr and lthr and lthr > 0 else None
    avg_speed = distance_m / max(1.0, duration_s)

    if subtype == "trail_run":
        eq_km = (distance_m / 1000.0) + (elev / 100.0)
        if distance_m >= 15000 and ((hrr is not None and hrr >= 82) or (avg_hr is None and if_val and if_val >= 0.90)):
            return "trail_race", RUN_TYPE_LABELS["trail_race"]
        if distance_m >= 18000 or duration_s >= 7200 or elev >= 800 or eq_km >= 24.0:
            return "long_trail", RUN_TYPE_LABELS["long_trail"]
        return "trail_run", RUN_TYPE_LABELS["trail_run"]

    # Guard short recovery jog / post-race cooldown walk from being misclassified as interval_run
    if duration_s < 1200 and distance_m < 3200 and (avg_speed < 2.6 or (hrr is not None and hrr < 68.0)):
        return "recovery_run", RUN_TYPE_LABELS["recovery_run"]

    # Inspect structured workout lap blocks first (separates work phase from warmup/cooldown!)
    blocks = metrics.get("workout_blocks") or []
    if blocks:
        span = max(30.0, float(max_hr - rest_hr))
        work_blocks = []
        for b in blocks:
            if b.get("intensity") in {"interval", "active"} and (b.get("duration_s") or 0) >= 90:
                b_hr = b.get("avg_hr")
                b_lthr = (b_hr / lthr) if (b_hr and lthr and lthr > 0) else None
                b_hrr = ((b_hr - rest_hr) / span) if b_hr else None
                # Verify the work block was genuinely executed at threshold/hard effort
                is_hard = (b_lthr is not None and b_lthr >= 0.89) or (b_hrr is not None and b_hrr >= 0.74)
                if is_hard:
                    work_blocks.append((b["duration_s"], b_hr, b_lthr))
        if work_blocks:
            total_work_s = sum(d for d, _, _ in work_blocks)
            avg_block_s = total_work_s / len(work_blocks)
            peak_lthr = max((lr for _, _, lr in work_blocks if lr is not None), default=0.95)
            # Sustained or cruise threshold reps (>= 5 min/block, total >= 10 min, <= 102% LTHR) -> tempo_run
            if avg_block_s >= 300 and total_work_s >= 600 and peak_lthr <= 1.02:
                return "tempo_run", RUN_TYPE_LABELS["tempo_run"]
            if len(work_blocks) >= 2:
                return "interval_run", RUN_TYPE_LABELS["interval_run"]

    # Race / time trial check (rely on HR when available; only fall back to IF when HR is missing)
    if distance_m >= 3000 and duration_s >= 600:
        high_hr = (hrr is not None and hrr >= 87.0) or (lthr_ratio is not None and lthr_ratio >= 1.015)
        high_pwr = avg_hr is None and if_val is not None and if_val >= 1.03 and (vi_val is None or vi_val <= 1.06)
        if high_hr or high_pwr:
            return "race", RUN_TYPE_LABELS["race"]

    # Unstructured interval workout check (requires genuine running intensity, never slow-walk CV)
    segments = metrics.get("segments") or []
    interval_segs = [s for s in segments if s.get("type") == "interval"]
    interval_dur = sum(s.get("duration_s", 0) for s in interval_segs)
    interval_ratio = interval_dur / max(1.0, duration_s)
    active_intensity = avg_speed >= 2.4 and (hrr is None or hrr >= 65.0)
    if active_intensity and (
        (len(interval_segs) >= 2 and interval_ratio >= 0.15 and (z45 is None or z45 >= 0.12 or anaer_te >= 1.5))
        or anaer_te >= 2.0
        or (
            pace_cv is not None
            and pace_cv >= 0.11
            and ((vi_val is not None and vi_val >= 1.07) or (z45 is not None and z45 >= 0.22))
        )
    ):
        return "interval_run", RUN_TYPE_LABELS["interval_run"]

    # Long Slow Distance (LSD)
    if distance_m >= 16000 or duration_s >= 5100:
        return "long_run", RUN_TYPE_LABELS["long_run"]

    # Progressive negative-split aerobic/tempo run
    if (
        late_fade is not None
        and late_fade <= -3.5
        and duration_s >= 1500
        and (pace_cv is None or pace_cv < 0.095)
        and (hrr is None or 65.0 <= hrr <= 86.0)
    ):
        return "progression_run", RUN_TYPE_LABELS["progression_run"]

    # Lactate threshold / tempo run
    if duration_s >= 1200 and (pace_cv is None or pace_cv < 0.085):
        near_lt = (
            (hrr is not None and 78.0 <= hrr < 87.0)
            or (lthr_ratio is not None and 0.94 <= lthr_ratio < 1.015)
            or (avg_hr is None and if_val is not None and 0.93 <= if_val < 1.03)
            or (aero_te >= 3.8 and (z34 is not None and z34 >= 0.60))
        )
        if near_lt:
            return "tempo_run", RUN_TYPE_LABELS["tempo_run"]

    # Recovery / easy run
    if (hrr is not None and hrr < 65.0) or (z12 is not None and z12 >= 0.78 and duration_s <= 3600):
        return "recovery_run", RUN_TYPE_LABELS["recovery_run"]
    if (hrr is not None and hrr < 72.0) or (z12 is not None and z12 >= 0.60):
        return "easy_run", RUN_TYPE_LABELS["easy_run"]

    return "aerobic_base", RUN_TYPE_LABELS["aerobic_base"]


def _score_hr_control(run_type, metrics, lthr):
    hrr = metrics.get("hr_reserve_pct")
    max_hr = metrics.get("max_hr")
    shares = _zone_shares(metrics)
    if hrr is None and shares is None:
        return 80.0
    z12 = (shares[0] + shares[1]) if shares else None
    z23 = (shares[1] + shares[2]) if shares else None
    z34 = (shares[2] + shares[3]) if shares else None
    z45 = (shares[3] + shares[4]) if shares else None

    if run_type in {"recovery_run", "easy_run"}:
        score = 84.0
        if z12 is not None:
            score = 56.0 + 34.0 * _clamp(z12 / 0.88, 0.0, 1.0)
        if z45 is not None and z45 > 0.04:
            score -= min(28.0, (z45 - 0.04) * 120.0)
        if hrr is not None and hrr > 70.0:
            score -= min(20.0, (hrr - 70.0) * 1.8)
        return _clamp(score, 38.0, 94.0)

    if run_type in {"aerobic_base", "long_run"}:
        score = 82.0
        if z23 is not None:
            score = 60.0 + 29.0 * _clamp(z23 / 0.82, 0.0, 1.0)
        if shares and shares[4] > 0.05:
            score -= min(20.0, (shares[4] - 0.05) * 130.0)
        return _clamp(score, 42.0, 94.0)

    if run_type in {"tempo_run", "progression_run"}:
        score = 82.0
        if z34 is not None:
            score = 66.0 + 24.0 * _clamp(z34 / 0.78, 0.0, 1.0)
        if lthr and max_hr:
            overshoot = (max_hr - lthr) / lthr
            if overshoot <= 0.03:
                score += 2.5
            elif overshoot > 0.07:
                score -= min(16.0, (overshoot - 0.07) * 150.0)
        elif shares and shares[4] > 0.14:
            score -= min(16.0, (shares[4] - 0.14) * 85.0)
        return _clamp(score, 45.0, 95.0)

    if run_type in {"interval_run", "race", "trail_race"}:
        score = 80.0
        if z45 is not None and z45 >= 0.16:
            score += min(11.0, (z45 - 0.16) * 28.0)
        if hrr is not None and hrr >= 76.0:
            score += 2.5
        return _clamp(score, 50.0, 95.0)

    # Trail runs: reward staying controlled below sustained Z5 redline
    score = 82.0
    if shares and shares[4] > 0.15:
        score -= min(20.0, (shares[4] - 0.15) * 90.0)
    return _clamp(score, 48.0, 93.0)


def _score_pacing_stability(run_type, subtype, metrics):
    pace_cv = metrics.get("pace_cv")
    vi = metrics.get("variability_index")
    late_fade = metrics.get("late_fade_pct")
    decoupling = metrics.get("aerobic_decoupling_pct")
    score = 78.0

    if subtype == "trail_run":
        # On technical trails, evaluate effort sustainability rather than raw flat-speed split ratio
        score = 82.0
        if decoupling is not None:
            if decoupling <= 4.0:
                score += 4.0
            elif decoupling > 6.5:
                score -= min(20.0, (decoupling - 6.5) * 3.0)
        if vi is not None and vi <= 1.08:
            score += 2.5
        return _clamp(score, 48.0, 93.0)

    if run_type in {"interval_run", "tempo_run"} and metrics.get("workout_blocks"):
        # Structured workouts intentionally vary pace across warmup/work/cooldown; score late fade of work blocks
        score = 83.0
        if late_fade is not None:
            if late_fade <= 2.5:
                score += 4.0
            elif late_fade > 5.0:
                score -= min(20.0, (late_fade - 5.0) * 2.5)
        return _clamp(score, 48.0, 94.0)

    if run_type == "interval_run":
        score = 81.0
        if late_fade is not None:
            if late_fade <= 4.0:
                score += 5.0
            elif late_fade > 8.0:
                score -= min(18.0, (late_fade - 8.0) * 2.2)
        return _clamp(score, 48.0, 93.0)

    if pace_cv is not None:
        if pace_cv <= 0.03:
            score = 91.0
        elif pace_cv <= 0.055:
            score = 91.0 - ((pace_cv - 0.03) / 0.025) * 10.0
        elif pace_cv <= 0.095:
            score = 81.0 - ((pace_cv - 0.055) / 0.04) * 16.0
        else:
            score = max(44.0, 65.0 - (pace_cv - 0.095) * 150.0)

    if vi is not None:
        if vi <= 1.02:
            score = min(95.0, score + 3.0)
        elif vi > 1.07:
            score -= min(12.0, (vi - 1.07) * 95.0)

    if late_fade is not None:
        if -7.0 <= late_fade <= 1.5:
            score = min(95.0, score + 3.0)
        elif late_fade > 3.5:
            score -= min(24.0, (late_fade - 3.5) * 2.8)
        elif late_fade < -12.0:
            score -= 3.5
    return _clamp(score, 40.0, 95.0)


def _score_aerobic_decoupling(metrics, duration_s):
    decoupling = metrics.get("aerobic_decoupling_pct")
    if decoupling is None:
        return 74.0 if duration_s < 1500 else 78.0
    if decoupling <= 1.5:
        raw = 93.0
    elif decoupling <= 3.5:
        raw = 93.0 - ((decoupling - 1.5) / 2.0) * 7.0
    elif decoupling <= 5.5:
        raw = 86.0 - ((decoupling - 3.5) / 2.0) * 9.0
    elif decoupling <= 8.5:
        raw = 77.0 - ((decoupling - 5.5) / 3.0) * 14.0
    elif decoupling <= 12.0:
        raw = 63.0 - ((decoupling - 8.5) / 3.5) * 14.0
    else:
        raw = max(38.0, 49.0 - (decoupling - 12.0) * 2.0)

    if duration_s < 1500:
        weight = _clamp(duration_s / 1500.0, 0.30, 1.0)
        raw = weight * raw + (1.0 - weight) * 75.0
    return _clamp(raw, 38.0, 95.0)


def _score_running_form(metrics, distance_m, duration_s):
    """Speed-adjusted biomechanics & economy score with graceful renormalization on missing sensors."""
    speed = (distance_m / duration_s) if distance_m and duration_s else 3.0
    parts = []

    cadence = metrics.get("avg_cadence")
    if cadence is not None and cadence > 100:
        target_spm = _clamp(168.0 + 4.5 * (speed - 2.5), 166.0, 184.0)
        diff = abs(cadence - target_spm)
        cad_score = 90.0 if diff <= 4.5 else max(52.0, 90.0 - (diff - 4.5) * 2.4)
        cad_cv = metrics.get("cadence_cv")
        if cad_cv is not None:
            if cad_cv <= 0.035:
                cad_score = min(94.0, cad_score + 2.0)
            elif cad_cv > 0.06:
                cad_score -= min(14.0, (cad_cv - 0.06) * 160.0)
        parts.append((cad_score, 0.35))

    gct = metrics.get("gct_ms")
    if gct is not None and 140 <= gct <= 400:
        expected_gct = _clamp(260.0 - 28.0 * (speed - 3.0), 195.0, 290.0)
        delta_ms = gct - expected_gct
        gct_score = 84.0 - delta_ms * 0.45
        parts.append((_clamp(gct_score, 48.0, 95.0), 0.25))

    vr = metrics.get("vertical_ratio_pct")
    if vr is not None and 3.0 <= vr <= 16.0:
        if vr <= 6.5:
            vr_score = 94.0
        elif vr <= 8.0:
            vr_score = 94.0 - ((vr - 6.5) / 1.5) * 11.0
        elif vr <= 9.8:
            vr_score = 83.0 - ((vr - 8.0) / 1.8) * 15.0
        else:
            vr_score = max(48.0, 68.0 - (vr - 9.8) * 6.0)
        parts.append((vr_score, 0.25))

    vo = metrics.get("vertical_oscillation_cm")
    if vo is not None and 4.0 <= vo <= 16.0:
        if vo <= 7.5:
            vo_score = 93.0
        elif vo <= 9.2:
            vo_score = 93.0 - ((vo - 7.5) / 1.7) * 11.0
        elif vo <= 11.0:
            vo_score = 82.0 - ((vo - 9.2) / 1.8) * 15.0
        else:
            vo_score = max(50.0, 67.0 - (vo - 11.0) * 6.0)
        parts.append((vo_score, 0.15))

    if not parts:
        return 78.0
    total_w = sum(w for _, w in parts)
    return _clamp(sum(s * w for s, w in parts) / total_w, 45.0, 95.0)


def _score_training_fit(run_type, duration_s, metrics, history_summary, profile):
    score = 80.0
    # Duration sufficiency (avoid awarding high quality to <15 min cooldown jogs)
    if 1800 <= duration_s <= 7800:
        score += 4.5
    elif duration_s < 900:
        score -= 16.0
    elif duration_s < 1500:
        score -= 6.0

    # Aerobic TE alignment (Firstbeat 1.5 - 4.8)
    aero_te = metrics.get("aerobic_training_effect")
    if aero_te is not None:
        if run_type in RECOVERY_RUN_TYPES:
            score += 4.0 if 1.5 <= aero_te <= 3.0 else (-6.0 if aero_te > 3.8 else 0.5)
        else:
            score += 5.0 if 3.0 <= aero_te <= 4.8 else (1.5 if 2.0 <= aero_te < 3.0 else -3.5)

    # Load / Fatigue alignment (Banister TSB & Foster training monotony; ACWR demoted per Impellizzeri 2020)
    tsb = metrics.get("tsb_snapshot")
    monotony = history_summary.get("training_monotony_14d") if history_summary else None
    high_stress = run_type in {"tempo_run", "interval_run", "race", "trail_race", "long_trail"}
    if tsb is not None:
        if tsb < -18 and high_stress:
            score -= 10.0
        elif tsb < -14 and run_type in RECOVERY_RUN_TYPES:
            score += 5.0
        elif -12 <= tsb <= 10:
            score += 2.5
    if monotony is not None and monotony > 2.2 and high_stress:
        score -= 5.0

    # Taper alignment if race goal shared
    if profile and profile.get("goals"):
        upcoming = [
            g.get("days_to_race")
            for g in profile["goals"]
            if isinstance(g.get("days_to_race"), int) and 0 < g["days_to_race"] <= 10
        ]
        if upcoming and run_type in {"long_run", "long_trail"} and duration_s > 5400:
            score -= 8.0

    return _clamp(score, 44.0, 95.0)


def _extract_effective_vdot(distance_m, duration_s, metrics, reference_anchor, rest_hr, max_hr):
    eff = metrics.get("effective_vdot")
    if eff is not None and eff > 10:
        return float(eff)
    ss_v = metrics.get("steady_state_vdot")
    if ss_v is not None and ss_v > 10:
        return float(ss_v)
    race_v = metrics.get("estimated_vdot") or estimate_vdot(distance_m, duration_s)
    hrr = metrics.get("hr_reserve_pct")
    avg_hr = metrics.get("avg_hr")
    if hrr is None and avg_hr:
        hrr = 100.0 * (avg_hr - rest_hr) / max(30.0, float(max_hr - rest_hr))
    speed = (distance_m / duration_s) if distance_m and duration_s else None
    sub_v = estimate_submax_vdot(speed, hrr, duration_s, race_v) if speed else None
    if sub_v is not None and race_v is not None:
        return max(sub_v, race_v) if (hrr or 70.0) < 84.0 else (0.5 * sub_v + 0.5 * race_v)
    if sub_v is not None:
        return float(sub_v)
    if race_v is not None:
        return float(race_v)
    if reference_anchor is not None:
        return _ability_to_vdot(float(reference_anchor))
    return 40.0


def _trail_aerobic_evidence(metrics, climb_score, base_road_ability, duration_s):
    """Bidirectional physiological aerobic engine estimate from a trail run.

    Combines HR-normalized uphill metabolic VAM (reliable VO2max proxy on steep terrain)
    with steady-state runnable GAP windows when available, enabling pure-trail athletes
    to build an accurate cardiopulmonary base with zero road runs.
    """
    decoupling = metrics.get("aerobic_decoupling_pct")
    drift_adj = _clamp((5.0 - decoupling) * 0.7, -4.0, 4.0) if (decoupling is not None and duration_s >= 1800) else 0.0

    vam = metrics.get("climbing_vam_m_per_h")
    climb_aero = _clamp(climb_score + drift_adj * 0.7, 18.0, 98.0) if (vam is not None and vam > 100) else None

    ss_vdot = metrics.get("steady_state_vdot")
    ss_win = int(metrics.get("steady_state_windows") or 0)
    ss_aero = None
    if ss_vdot is not None and ss_vdot >= 24.0 and ss_win >= 2:
        ss_sc = vdot_to_ability_score(ss_vdot)
        if ss_sc is not None:
            ss_aero = _clamp(ss_sc + drift_adj, 18.0, 98.0)

    if climb_aero is not None and ss_aero is not None:
        # Rocky singletrack footing can depress steady-state speed; never let it drag down proven climbing VO2
        return _clamp(max(climb_aero, 0.65 * climb_aero + 0.35 * ss_aero), 18.0, 98.0), 6.0
    if climb_aero is not None:
        return climb_aero, 6.5
    if ss_aero is not None:
        return ss_aero, 7.5
    if base_road_ability is not None and base_road_ability >= 25.0:
        return _clamp(base_road_ability + drift_adj, 18.0, 98.0), 9.0
    return None, None


def _downhill_control_score(distance_m, metrics):
    """Downhill technical fluency & eccentric durability score (returns None on flat/VK climbs < 80m loss)."""
    elev_loss = metrics.get("elevation_loss_m")
    if elev_loss is None or elev_loss < 80.0:
        return None

    desc_vam = metrics.get("descending_vam_m_per_h")
    terrain = metrics.get("terrain_pace_s_km") or {}
    down_pace = terrain.get("downhill")
    flat_pace = terrain.get("flat")
    dist_km = max(1.0, distance_m / 1000.0)
    loss_density = elev_loss / dist_km

    eff_desc_vam = None
    if desc_vam is not None and desc_vam > 100.0:
        eff_desc_vam = float(desc_vam)
    elif down_pace is not None and down_pace > 120.0:
        # Grade-compensated vertical descent proxy for legacy metrics without descending_vam_m_per_h
        down_speed = 1000.0 / float(down_pace)
        est_grade = _clamp(loss_density / 500.0, 0.06, 0.24)
        eff_desc_vam = down_speed * est_grade * 3600.0

    vam_knots = [(250.0, 34.0), (550.0, 56.0), (850.0, 70.0), (1150.0, 81.0), (1550.0, 91.0), (2000.0, 97.0)]
    if eff_desc_vam is None:
        fluency_sc = 64.0
    elif eff_desc_vam <= vam_knots[0][0]:
        fluency_sc = vam_knots[0][1]
    else:
        fluency_sc = 97.0
        for (x0, y0), (x1, y1) in itertools.pairwise(vam_knots):
            if eff_desc_vam <= x1:
                fluency_sc = y0 + ((eff_desc_vam - x0) / (x1 - x0)) * (y1 - y0)
                break

    loss_knots = [(80.0, 44.0), (400.0, 58.0), (800.0, 70.0), (1300.0, 80.0), (2000.0, 90.0), (3000.0, 96.0)]
    if elev_loss <= loss_knots[0][0]:
        ecc_base = loss_knots[0][1]
    else:
        ecc_base = 96.0
        for (x0, y0), (x1, y1) in itertools.pairwise(loss_knots):
            if elev_loss <= x1:
                ecc_base = y0 + ((elev_loss - x0) / (x1 - x0)) * (y1 - y0)
                break
    dec = metrics.get("aerobic_decoupling_pct")
    dec_adj = _clamp((5.5 - dec) * 1.1, -6.0, 5.0) if dec is not None else 0.0
    eccentric_sc = _clamp(ecc_base + dec_adj, 28.0, 97.0)

    ratio_bonus = 0.0
    if flat_pace and down_pace and down_pace > 0:
        speed_ratio = float(flat_pace) / float(down_pace)
        if speed_ratio >= 1.10:
            ratio_bonus = 2.5
        elif speed_ratio < 0.85:
            ratio_bonus = -3.0

    return _clamp(0.55 * fluency_sc + 0.45 * eccentric_sc + ratio_bonus, 25.0, 98.0)


def _climbing_score(metrics, base_road_score, rest_hr, max_hr):
    """Effort-normalized climbing VAM score (rewards strong VAM at controlled aerobic HR)."""
    vam = metrics.get("climbing_vam_m_per_h")
    if vam is None or vam <= 0:
        return _clamp(base_road_score * 0.88, 20.0, 95.0)
    hrr = metrics.get("hr_reserve_pct")
    if hrr is None and metrics.get("avg_hr"):
        hrr = 100.0 * (metrics["avg_hr"] - rest_hr) / max(30.0, float(max_hr - rest_hr))
    # Normalize VAM to 78% HRR reference effort so aerobic climbing is not penalized vs redlining
    eff_vam = vam * _clamp(78.0 / max(55.0, float(hrr)), 0.80, 1.30) if hrr else vam
    knots = [(150.0, 28.0), (350.0, 48.0), (600.0, 66.0), (900.0, 82.0), (1250.0, 94.0), (1650.0, 99.0)]
    if eff_vam <= knots[0][0]:
        score = knots[0][1]
    else:
        score = 99.0
        for (x0, y0), (x1, y1) in itertools.pairwise(knots):
            if eff_vam <= x1:
                score = y0 + ((eff_vam - x0) / (x1 - x0)) * (y1 - y0)
                break
    return _clamp(score, 22.0, 99.0)


def _mountain_endurance_score(distance_m, duration_s, metrics, weekly_climb):
    """ITRA equivalent distance (km + gain/100) + duration + cardiac drift resilience."""
    elev = metrics.get("elevation_gain_m") or 0.0
    eq_km = (distance_m / 1000.0) + (elev / 100.0)
    # ITRA km-effort calibration: 12 -> 50, 20 -> 62, 30 -> 74, 42 -> 85, 60 -> 94
    knots = [(5.0, 34.0), (12.0, 50.0), (20.0, 62.0), (30.0, 74.0), (42.0, 85.0), (65.0, 95.0)]
    if eq_km <= knots[0][0]:
        base = knots[0][1]
    else:
        base = 95.0
        for (x0, y0), (x1, y1) in itertools.pairwise(knots):
            if eq_km <= x1:
                base = y0 + ((eq_km - x0) / (x1 - x0)) * (y1 - y0)
                break
    dec = metrics.get("aerobic_decoupling_pct")
    drift_adj = _clamp((5.5 - dec) * 0.9, -5.0, 4.0) if dec is not None else 0.0
    climb_vol_adj = _clamp(weekly_climb / 300.0, 0.0, 4.0)
    dur_bonus = 2.0 if duration_s >= 7200 else 0.0
    return _clamp(base + drift_adj + climb_vol_adj + dur_bonus, 25.0, 97.0)


def _build_coach_review(
    run_type,
    run_type_label,
    subtype,
    distance_m,
    duration_s,
    metrics,
    single_ability,
    quality_score,
    quality_breakdown,
    road_score,
    road_delta,
    trail_score,
    trail_delta,
    history_summary,
    profile,
    itra_score=None,
    itra_index=None,
):
    dist_km = distance_m / 1000.0
    avg_pace = _fmt_pace(metrics.get("avg_pace_s_per_km") or (duration_s * 1000 / distance_m if distance_m else None))
    gap_pace = _fmt_pace(metrics.get("avg_gap_s_per_km"))
    avg_hr = metrics.get("avg_hr")
    max_hr = metrics.get("max_hr")
    decoupling = metrics.get("aerobic_decoupling_pct")
    drift_bpm_h = metrics.get("cardiac_drift_bpm_per_h")
    late_fade = metrics.get("late_fade_pct")
    ef = metrics.get("efficiency_factor")
    np_w = metrics.get("normalized_power_w")
    if_val = metrics.get("intensity_factor")
    vi_val = metrics.get("variability_index")
    aero_te = metrics.get("aerobic_training_effect")
    gct = metrics.get("gct_ms")
    vr = metrics.get("vertical_ratio_pct")
    cadence = metrics.get("avg_cadence")
    tsb = metrics.get("tsb_snapshot")
    monotony = history_summary.get("training_monotony_14d") if history_summary else None
    hr_cleaned = metrics.get("hr_cleaned_ratio") or 0.0
    rpe = metrics.get("workout_rpe")

    if quality_score >= 86:
        headline = f"执行度出色的{run_type_label}（{dist_km:.2f} km · {avg_pace}）"
    elif quality_score >= 76:
        headline = f"节奏与强度控制良好的{run_type_label}（{dist_km:.2f} km · {avg_pace}）"
    elif quality_score >= 66:
        headline = f"完成训练刺激但仍有细节可优化的{run_type_label}"
    else:
        headline = f"强度或节奏波动偏大的{run_type_label}，建议关注恢复与控速"

    summary_parts = [
        f"本次{run_type_label}完成 {dist_km:.2f} km，均配速 {avg_pace}"
        + (f"（GAP {gap_pace}）" if gap_pace != "—" and gap_pace != avg_pace else "")
        + "。"
    ]
    if avg_hr is not None:
        summary_parts.append(
            f"校准后均心率 {avg_hr:.0f} bpm"
            + (f"（最高 {max_hr:.0f} bpm）" if max_hr is not None else "")
            + (f"，效率因子 EF {ef:.2f}" if ef is not None else "")
            + "。"
        )
    if np_w is not None:
        summary_parts.append(
            f"跑步功率标准化输出 {np_w:.0f} W"
            + (f"（强度系数 IF {if_val:.2f}，波动指数 VI {vi_val:.2f}）" if if_val and vi_val else "")
            + "。"
        )
    if aero_te is not None:
        summary_parts.append(f"有氧训练效果达到 {aero_te:.1f}。")
    summary_parts.append(
        f"单次能力表现 {single_ability:.1f} 分，执行质量 {quality_score:.1f} 分；"
        f"路跑综合分更新为 {road_score:.1f}（{road_delta:+.1f}），越野综合分更新为 {trail_score:.1f}（{trail_delta:+.1f}）。"
    )
    if itra_score is not None:
        range_part = (
            f"（盲估区间 {itra_score['range_low']}–{itra_score['range_high']}）"
            if itra_score.get("range_low") is not None and itra_score.get("range_high") is not None
            else ""
        )
        pot_part = f"（同等全力推算约 {itra_score['potential_score']}）" if itra_score.get("potential_score") else ""
        idx_part = (
            f"，综合 ITRA 预估 {itra_index['score']}（{itra_index['tier_label_zh']}）"
            if itra_index is not None
            else ""
        )
        summary_parts.append(
            f"本场 ITRA 估算 {itra_score['realized_score']} 分{range_part}{pot_part}"
            f"（{itra_score['category']} 组 · {itra_score['itra_points']} 积分 · {itra_score['km_effort']:.1f} km-eq）{idx_part}。"
        )

    highlights = []
    issues = []

    if late_fade is not None and late_fade <= -2.5 and subtype != "trail_run":
        highlights.append(f"出色的负劈配速策略：后半程比前半程提速 {abs(late_fade):.1f}%，体能分配成熟")
    elif quality_breakdown["pacing_stability"] >= 85:
        highlights.append(f"全程节奏非常稳定（配速稳定项 {quality_breakdown['pacing_stability']:.0f} 分）")
    elif late_fade is not None and late_fade >= 6.0 and subtype != "trail_run":
        issues.append(f"后半程掉速 {late_fade:.1f}%，建议前半程起跑更克制或补强有氧耐力")

    if decoupling is not None:
        drift_note = f"（约 {drift_bpm_h:+.1f} bpm/h）" if drift_bpm_h is not None else ""
        if decoupling <= 3.5:
            highlights.append(f"同负荷心率漂移仅 {decoupling:.1f}%{drift_note}，有氧底座与抗漂移能力扎实")
        elif decoupling > 6.5:
            issues.append(f"同负荷心率漂移达 {decoupling:.1f}%{drift_note}，中后程心血管漂移偏明显")

    if quality_breakdown["heart_rate_control"] >= 85:
        highlights.append(f"心率区间落点贴合{run_type_label}训练意图（心率控制 {quality_breakdown['heart_rate_control']:.0f} 分）")
    elif quality_breakdown["heart_rate_control"] < 70:
        issues.append(f"心率控制偏离目标区间（{quality_breakdown['heart_rate_control']:.0f} 分），存在贪快顶心率或强度偏差")

    if gct is not None and vr is not None:
        if vr <= 7.8 and gct <= 255:
            highlights.append(f"跑姿经济性良好：触地 {gct:.0f} ms、垂直步幅比 {vr:.2f}%、步频 {cadence:.0f} spm")
        elif vr > 9.0:
            issues.append(f"垂直步幅比偏高（{vr:.2f}%），可尝试略微提高步频减少上下弹跳耗能")
    elif cadence is not None and cadence >= 172:
        highlights.append(f"平均步频 {cadence:.0f} spm 处于高效跑姿区间")

    if hr_cleaned >= 0.06:
        issues.append(
            f"开跑或局部时段检测到 {hr_cleaned * 100:.1f}% 心率漂移/锁步频已自动修复或剔除，建议冬季跑前湿润电极或扣紧表带"
        )
    if rpe is not None and rpe <= 35 and if_val is not None and if_val >= 0.96:
        issues.append(f"主观体感较轻松（RPE {rpe / 10:.0f}）但功率 IF 达 {if_val:.2f}，提示手表跑步阈值功率（FTP）可能偏低")

    if not highlights:
        highlights.append("顺利完成本次训练课并稳定积累有效跑量")
    if not issues:
        issues.append("整体执行无明显短板，注意保持课前热身与课后拉伸")

    has_trail_goal = False
    race_hint = ""
    if profile and profile.get("goals"):
        upcoming = sorted(
            [g for g in profile["goals"] if isinstance(g.get("days_to_race"), int) and g["days_to_race"] >= 0],
            key=lambda g: g["days_to_race"],
        )
        if upcoming:
            g = upcoming[0]
            has_trail_goal = g.get("type") == "trail"
            race_hint = f"（距目标赛「{g.get('name') or '备赛'}」还有 {g['days_to_race']} 天）"

    if (tsb is not None and tsb < -14) or (monotony is not None and monotony > 2.2):
        next_workout = f"明日建议安排 35–45 分钟 Z1–Z2 轻松恢复跑或完全休息，严格控心率{race_hint}。"
        recovery_tip = (
            f"当前疲劳负荷较高（TSB {tsb:.1f}），重点补充碳水与蛋白质，做好小腿与髋屈肌放松。"
            if tsb is not None
            else "近期训练负荷偏单调或累积较快，建议增加休整日并保证充足睡眠。"
        )
    elif run_type in {"tempo_run", "progression_run", "interval_run", "race", "long_run", "long_trail", "trail_race"}:
        next_workout = f"下一堂课建议衔接 40–50 分钟 Z2 轻松有氧恢复跑（遵循 Seiler 80/20 原则），待心率回稳后再安排质量课{race_hint}。"
        recovery_tip = (
            "本次山地升降对股四头肌与小腿离心负荷较充分，建议跑后 30 分钟内补充碳水+电解质，做好大腿前侧与跟腱放松。"
            if subtype == "trail_run"
            else "本次有氧/肌肉刺激较充分，建议跑后 30 分钟内补充碳水+电解质，睡前拉伸股四头肌与跟腱。"
        )
    elif subtype == "trail_run" or has_trail_goal:
        next_workout = f"当前体能底座稳步巩固，下次可按周期安排 1 次持续爬坡拉练（+500–800 m 爬升，控在 Z2–Z3）或有氧阈值跑巩固心肺引擎{race_hint}。"
        recovery_tip = (
            f"训练负荷处于良性平衡区（TSB {tsb:.1f}），保持规律睡眠与下肢离心力量/核心激活即可。"
            if tsb is not None
            else "保持规律训练频次，兼顾平路有氧效率与山野升降力量积累。"
        )
    else:
        next_workout = f"当前体能底座稳步巩固，下次可按周期计划安排 1 次 6–8 km 乳酸阈值节奏跑或渐加速跑{race_hint}。"
        recovery_tip = (
            f"训练负荷处于良性平衡区（TSB {tsb:.1f}），保持规律睡眠与轻度力量/核心激活即可。"
            if tsb is not None
            else "保持规律训练频次，注意高低强度交替以提升长期适应。"
        )

    return {
        "headline": headline,
        "summary": "".join(summary_parts),
        "highlights": highlights[:4],
        "issues": issues[:3],
        "next_workout_suggestion": next_workout,
        "recovery_tip": recovery_tip,
    }


def _evaluate_activity(
    packet,
    prior_override,
    preset_name,
    physiology_variant=DEFAULT_PHYSIOLOGY_VARIANT,
    itra_score_model=DEFAULT_ITRA_SCORE_MODEL,
):
    preset = PRESETS.get(preset_name) or PRESETS["balanced_v1"]
    var_cfg = PHYSIOLOGY_VARIANTS.get(physiology_variant) or PHYSIOLOGY_VARIANTS[DEFAULT_PHYSIOLOGY_VARIANT]
    subtype = packet.get("subtype") or "road_run"
    distance_m = float(packet.get("distance_m") or 0.0)
    duration_s = float(packet.get("duration_s") or 0.0)
    metrics = dict(packet.get("metrics") or {})
    if "avg_hr" not in metrics and packet.get("avg_hr") is not None:
        metrics["avg_hr"] = packet["avg_hr"]
    if "reference_anchor" not in metrics and packet.get("reference_anchor") is not None:
        metrics["reference_anchor"] = packet["reference_anchor"]

    prior = prior_override if prior_override is not None else packet.get("prior")
    trail_count_90d = int(packet.get("trail_count_90d") or 0)
    road_count_90d = (
        int(packet["road_count_90d"])
        if packet.get("road_count_90d") is not None
        else (0 if subtype == "trail_run" else 1)
    )
    history_summary = packet.get("recent_history_summary") or {}
    profile = packet.get("profile") or {}
    device_profile = metrics.get("device_profile") or {}

    if "road_runs_prior" in history_summary:
        has_road_history = int(history_summary["road_runs_prior"] or 0) > 0 or subtype != "trail_run"
    elif packet.get("road_count_90d") is not None:
        has_road_history = road_count_90d > 0 or subtype != "trail_run"
    else:
        has_road_history = (prior is not None) or (subtype != "trail_run")

    if "trail_runs_prior" in history_summary:
        has_trail_history = int(history_summary["trail_runs_prior"] or 0) > 0 or subtype == "trail_run"
    else:
        has_trail_history = trail_count_90d > 0 or subtype == "trail_run"

    max_hr = metrics.get("effective_max_hr") or profile.get("max_hr") or device_profile.get("max_hr") or 190
    rest_hr = metrics.get("effective_rest_hr") or device_profile.get("rest_hr") or profile.get("rest_hr") or 60
    lthr = metrics.get("effective_lthr") or profile.get("threshold_hr") or device_profile.get("threshold_hr")

    run_type, run_type_label = _infer_training_type(subtype, distance_m, duration_s, metrics, lthr, rest_hr, max_hr)

    # 1. Single-run ability score (independent & symmetric for Road vs Trail)
    eff_vdot = _extract_effective_vdot(
        distance_m, duration_s, metrics, metrics.get("reference_anchor"), rest_hr, max_hr
    )
    base_road_ability = vdot_to_ability_score(eff_vdot) or 50.0
    decoupling = metrics.get("aerobic_decoupling_pct")
    if subtype != "trail_run":
        if distance_m >= 10000 and decoupling is not None and decoupling <= 4.0:
            base_road_ability = _clamp(base_road_ability + 0.8, 5.0, 99.5)
        elif distance_m < 3000:
            base_road_ability = _clamp(base_road_ability - 1.0, 5.0, 99.5)
        if subtype == "treadmill_run":
            base_road_ability = _clamp(base_road_ability - 0.8, 5.0, 99.5)

    road_equiv = _r1(base_road_ability)
    weekly_climb = history_summary.get("weekly_climb_6w") or 0.0
    longest_itra_eq_km = history_summary.get("longest_itra_eq_km_6w")
    climb_score = _climbing_score(metrics, base_road_ability, rest_hr, max_hr)
    mtn_endur_score = _mountain_endurance_score(distance_m, duration_s, metrics, weekly_climb)
    downhill_score = _downhill_control_score(distance_m, metrics)
    ev_trail_aero, obs_sd_trail_aero = _trail_aerobic_evidence(metrics, climb_score, base_road_ability, duration_s)

    p_trail_norm = normalize_trail_breakdown(prior.get("trail_breakdown")) if prior else None
    if subtype == "trail_run":
        prior_aero = (
            float(p_trail_norm["aerobic_base"])
            if p_trail_norm and p_trail_norm.get("aerobic_base") is not None
            else (float(prior["road_ability_score"]) if prior and has_road_history else None)
        )
        if ev_trail_aero is not None and prior_aero is not None:
            aero_anchor = 0.55 * max(ev_trail_aero, prior_aero * 0.94) + 0.45 * prior_aero
        else:
            aero_anchor = ev_trail_aero if ev_trail_aero is not None else (prior_aero or max(climb_score, mtn_endur_score))
        drift_bonus = _clamp((5.0 - decoupling) * 0.9, -4.5, 4.0) if decoupling is not None else 0.0
        trail_cruise = _clamp(aero_anchor + drift_bonus, 18.0, 98.0)
        if downhill_score is not None:
            single_ability = _r1(
                _clamp(
                    0.30 * trail_cruise + 0.30 * climb_score + 0.28 * mtn_endur_score + 0.12 * downhill_score,
                    10.0,
                    99.5,
                )
            )
        else:
            single_ability = _r1(
                _clamp(0.35 * trail_cruise + 0.35 * climb_score + 0.30 * mtn_endur_score, 10.0, 99.5)
            )
    else:
        single_ability = road_equiv

    # 2. Single-run execution quality + 5-item breakdown (de-saturated)
    q_hr = _r1(_score_hr_control(run_type, metrics, lthr))
    q_pace = _r1(_score_pacing_stability(run_type, subtype, metrics))
    q_dec = _r1(_score_aerobic_decoupling(metrics, duration_s))
    q_form = _r1(_score_running_form(metrics, distance_m, duration_s))
    q_fit = _r1(_score_training_fit(run_type, duration_s, metrics, history_summary, profile))
    quality_breakdown = {
        "heart_rate_control": q_hr,
        "pacing_stability": q_pace,
        "aerobic_decoupling": q_dec,
        "running_form": q_form,
        "training_fit": q_fit,
    }
    if run_type in RECOVERY_RUN_TYPES:
        q_weights = (0.34, 0.20, 0.16, 0.14, 0.16)
    elif run_type in {"long_run", "long_trail"}:
        q_weights = (0.22, 0.22, 0.28, 0.12, 0.16)
    elif run_type in {"tempo_run", "progression_run", "race", "trail_race"}:
        q_weights = (0.26, 0.28, 0.20, 0.12, 0.14)
    else:
        q_weights = (0.25, 0.24, 0.20, 0.15, 0.16)
    quality_score = _r1(
        q_hr * q_weights[0]
        + q_pace * q_weights[1]
        + q_dec * q_weights[2]
        + q_form * q_weights[3]
        + q_fit * q_weights[4]
    )

    # 3. Decoupled Road Five Dimensions evidence & per-dimension observation SDs
    weekly_km = history_summary.get("weekly_km_6w")
    longest_km = history_summary.get("longest_run_km_6w")
    active_weeks_ratio = history_summary.get("active_weeks_ratio_6w")
    runs_6w = history_summary.get("runs_6w")
    rolling_mmp_vdot = history_summary.get("rolling_90d_best_mmp_vdot")
    cs_vdot = history_summary.get("cs_vdot_90d")
    if cs_vdot is None and history_summary.get("rolling_90d_mmp_gap_speed_m_s"):
        cs_fit = fit_critical_speed(history_summary["rolling_90d_mmp_gap_speed_m_s"])
        if cs_fit and cs_fit.get("cs_vdot") is not None:
            cs_vdot = float(cs_fit["cs_vdot"])
    single_mmp_vdot = metrics.get("best_mmp_vdot") if subtype != "trail_run" else None
    days_since_last = int(history_summary.get("days_since_last_run") or 0)
    prior_runs = int(history_summary.get("prior_run_count") or (5 if prior else 0))

    avg_speed = distance_m / max(1.0, duration_s)
    is_short_cooldown = subtype != "trail_run" and duration_s < 1200 and distance_m < 3000 and (
        run_type in RECOVERY_RUN_TYPES or avg_speed < 2.3
    )

    # 3a. Aerobic Efficiency evidence (steady-state VDOT + drift resilience; immune to technical trail & short walks)
    drift_adj = _clamp((4.5 - decoupling) * 0.7, -4.0, 4.0) if (decoupling is not None and duration_s >= 1800) else 0.0
    ev_aerobic = _clamp(base_road_ability + drift_adj, 10.0, 99.0)
    ss_sd = metrics.get("steady_state_vdot_sd")
    tread_sd_mult = 1.8 if subtype in {"treadmill_run", "other_run"} else 1.0
    if subtype == "trail_run" or is_short_cooldown:
        obs_sd_aero = None  # No road aerobic contamination from hiking trails or cooldown walks
    elif ss_sd is not None:
        obs_sd_aero = float(ss_sd) * 2.1 * tread_sd_mult
    else:
        obs_sd_aero = (7.5 if subtype == "road_run" else 11.0) * tread_sd_mult

    # 3b. Speed / Threshold evidence (driven by quality sessions + proven MMP/CS floor; easy runs do not drag down)
    cs_anchor_vdot = cs_vdot if (var_cfg.get("use_cs") and cs_vdot is not None) else None
    proven_vdot = max((v for v in (single_mmp_vdot, rolling_mmp_vdot, cs_anchor_vdot) if v), default=None)
    proven_speed_sc = vdot_to_ability_score(proven_vdot) if proven_vdot else None
    if subtype == "trail_run" or is_short_cooldown:
        ev_speed = None
        obs_sd_speed = None
    elif run_type in {"race", "tempo_run", "interval_run", "progression_run"}:
        if proven_speed_sc is not None:
            ev_speed = _clamp(max(proven_speed_sc, 0.70 * base_road_ability + 0.30 * proven_speed_sc), 10.0, 99.0)
        else:
            ev_speed = _clamp(base_road_ability + 1.5, 10.0, 99.0)
        obs_sd_speed = (4.5 if run_type == "race" else 6.0) * tread_sd_mult
    elif proven_speed_sc is not None and (
        prior is None or proven_speed_sc > float((prior.get("road_five_dimensions") or {}).get("speed", 0.0))
    ):
        ev_speed = _clamp(proven_speed_sc, 10.0, 99.0)
        obs_sd_speed = 7.0 * tread_sd_mult
    else:
        ev_speed = _clamp(base_road_ability * 0.96, 10.0, 99.0)
        obs_sd_speed = 18.0
        # A timed road effort establishes a speed floor even in a summary-only import.
        # Keep the weak observation variance: the runner may have been jogging.
        if (
            subtype == "road_run"
            and proven_speed_sc is None
            and duration_s >= 300
            and distance_m > 0
            and metrics.get("avg_hr") is None
            and metrics.get("hr_reserve_pct") is None
        ):
            gap_pace = metrics.get("avg_gap_s_per_km")
            flat_distance = 1000.0 * duration_s / gap_pace if gap_pace and gap_pace > 0 else distance_m
            elapsed_s = max(duration_s, float(packet.get("elapsed_duration_s") or 0.0))
            achieved_score = vdot_to_ability_score(estimate_vdot(flat_distance, elapsed_s))
            ev_speed = max(ev_speed, _clamp(achieved_score, 10.0, 99.0))

    # 3c. Endurance evidence (aerobic base + 6w volume + longest run + long-run durability)
    hist_maturity = _clamp(prior_runs / 4.0, 0.0, 1.0)
    dur_bonus = (
        _clamp((5.5 - decoupling) * 1.4, -6.0, 6.0)
        if (duration_s >= 2700 and decoupling is not None)
        else 0.0
    )
    aero_ref = (
        float((prior.get("road_five_dimensions") or {}).get("aerobic_efficiency", base_road_ability))
        if prior
        else base_road_ability
    )
    dist_bonus = _clamp(((distance_m / 1000.0) - 8.0) * 0.55, -4.0, 8.0)
    cold_endurance = _clamp(base_road_ability + dist_bonus + dur_bonus, 12.0, 98.0)
    if weekly_km is not None and longest_km is not None and hist_maturity > 0.0:
        vol_sc = _clamp(32.0 + weekly_km * 0.78, 30.0, 94.0)
        long_sc = _clamp(30.0 + longest_km * 1.75, 30.0, 94.0)
        mature_endurance = _clamp(0.45 * aero_ref + 0.30 * vol_sc + 0.25 * long_sc + dur_bonus, 12.0, 98.0)
        ev_endurance = hist_maturity * mature_endurance + (1.0 - hist_maturity) * cold_endurance
        obs_sd_endur = 5.5 if (distance_m >= 14000 or duration_s >= 4500) else (None if is_short_cooldown else 11.5)
    else:
        ev_endurance = cold_endurance
        obs_sd_endur = None if (subtype == "trail_run" or is_short_cooldown) else 9.0

    # 3d. Running Economy evidence (speed-adjusted biomechanics anchored gently to ability band)
    if subtype == "trail_run" or is_short_cooldown or avg_speed < 2.2:
        ev_economy = None
        obs_sd_econ = None
    else:
        ev_economy = _clamp(0.45 * aero_ref + 0.55 * q_form, 15.0, 97.0)
        obs_sd_econ = 8.0

    # 3e. Consistency evidence (calibrated so 3-4 runs/wk ≈ 76-82, 6+ runs/wk ≈ 90+; cold-start smoothed)
    cold_consistency = _clamp(base_road_ability * 0.80 + q_fit * 0.20, 20.0, 94.0)
    if runs_6w is not None and active_weeks_ratio is not None and hist_maturity > 0.0:
        freq_sc = _clamp(32.0 + min(runs_6w, 36) * 1.75, 32.0, 95.0)
        week_sc = _clamp(30.0 + active_weeks_ratio * 60.0, 30.0, 92.0)
        monotony = history_summary.get("training_monotony_14d")
        mono_pen = -3.0 if (monotony is not None and monotony > 2.3) else 0.0
        mature_consistency = _clamp(0.55 * freq_sc + 0.45 * week_sc + mono_pen, 20.0, 96.0)
        ev_consistency = hist_maturity * mature_consistency + (1.0 - hist_maturity) * cold_consistency
    else:
        ev_consistency = cold_consistency

    rw = preset["road_weights"]
    tw = preset["trail_weights"]
    drift_adj_gap = _clamp((5.0 - decoupling) * 1.1, -6.0, 5.0) if decoupling is not None else 0.0

    if prior is None:
        if subtype == "trail_run":
            # Pure-trail cold start: initialize aerobic_base directly from trail physiological signals
            t_aero = _r1(
                ev_trail_aero
                if ev_trail_aero is not None
                else _clamp(0.55 * climb_score + 0.45 * mtn_endur_score, 20.0, 96.0)
            )
            t_climb = _r1(climb_score)
            t_gap = _r1(_clamp(t_aero + drift_adj_gap, 18.0, 97.0))
            t_endur = _r1(mtn_endur_score)
            t_down = _r1(
                downhill_score if downhill_score is not None else _clamp(0.50 * t_climb + 0.50 * t_endur, 25.0, 95.0)
            )
            trail_breakdown = {
                "aerobic_base": t_aero,
                "climbing": t_climb,
                "trail_gap_efficiency": t_gap,
                "mountain_endurance": t_endur,
                "downhill_control": t_down,
            }
            trail_score = _r1(sum(trail_breakdown[k] * tw[k] for k in tw))
            trail_delta = 0.0

            # Placeholder road baseline anchored to shared cardiopulmonary engine (never 15 from steep hiking VDOT!)
            road_placeholder = _clamp(t_aero * 0.95, 20.0, 95.0)
            dims = {
                "endurance": _r1(_clamp(0.50 * road_placeholder + 0.50 * t_endur, 20.0, 96.0)),
                "speed": _r1(_clamp(road_placeholder * 0.96, 20.0, 95.0)),
                "aerobic_efficiency": _r1(road_placeholder),
                "running_economy": _r1(_clamp(0.55 * road_placeholder + 0.45 * q_form, 20.0, 95.0)),
                "consistency": _r1(_clamp(0.75 * road_placeholder + 0.25 * q_fit, 20.0, 94.0)),
            }
            road_score = _r1(sum(dims[k] * rw[k] for k in rw))
            road_delta = 0.0
            eq_km = (distance_m / 1000.0) + ((metrics.get("elevation_gain_m") or 0.0) / 100.0)
            reasoning = (
                f"首次建立越野能力基线（{preset['label']} · ITRA 等强 {eq_km:.1f} km）："
                f"基于爬坡代谢有氧底座 {t_aero:.1f}、爬坡 VAM 与山地耐力，初始化越野综合分 {trail_score:.1f}。"
            )
        else:
            dims = {
                "endurance": _r1(ev_endurance),
                "speed": _r1(ev_speed if ev_speed is not None else base_road_ability),
                "aerobic_efficiency": _r1(ev_aerobic),
                "running_economy": _r1(ev_economy if ev_economy is not None else (0.50 * base_road_ability + 0.50 * q_form)),
                "consistency": _r1(ev_consistency),
            }
            road_score = _r1(sum(dims[k] * rw[k] for k in rw))
            road_delta = 0.0

            shared_aerobic = _clamp(
                0.45 * dims["aerobic_efficiency"] + 0.30 * dims["endurance"] + 0.25 * dims["speed"],
                15.0,
                98.0,
            )
            t_aero = _r1(shared_aerobic)
            t_climb = _r1(_clamp(shared_aerobic * 0.94, 15.0, 95.0))
            t_gap = _r1(_clamp(shared_aerobic * 0.95, 15.0, 95.0))
            t_endur = _r1(_clamp(dims["endurance"] * 0.94, 15.0, 95.0))
            t_down = _r1(_clamp(shared_aerobic * 0.94, 15.0, 95.0))
            trail_breakdown = {
                "aerobic_base": t_aero,
                "climbing": t_climb,
                "trail_gap_efficiency": t_gap,
                "mountain_endurance": t_endur,
                "downhill_control": t_down,
            }
            trail_score = _r1(sum(trail_breakdown[k] * tw[k] for k in tw))
            trail_delta = 0.0
            reasoning = (
                f"首次建立能力基线（{preset['label']}）：结合稳态有效跑力 VDOT {eff_vdot:.1f}、"
                f"执行质量 {quality_score:.1f} 与客观生理特征，初始化路跑综合分 {road_score:.1f}、越野综合分 {trail_score:.1f}。"
            )
    else:
        prior_road = float(prior["road_ability_score"])
        prior_trail = float(prior["trail_ability_score"])
        p_dims = prior.get("road_five_dimensions") or {k: prior_road for k in rw}
        p_trail = p_trail_norm or {
            "aerobic_base": prior_trail,
            "climbing": prior_trail,
            "trail_gap_efficiency": prior_trail,
            "mountain_endurance": prior_trail,
            "downhill_control": prior_trail,
        }

        # Time-aware Kalman prior uncertainty: higher on cold-start & grows with rest days
        cold_boost = max(0.0, (6 - prior_runs) * 0.7)
        gap_boost = min(5.0, days_since_last * 0.25)
        prior_sd_base = 3.2 + cold_boost + gap_boost

        # Gentle detraining decay only after prolonged break (> 14 days without running)
        detrain = 1.0 - min(0.06, max(0, days_since_last - 14) * 0.002)

        p_endur = float(p_dims.get("endurance", prior_road)) * detrain
        p_speed = float(p_dims.get("speed", prior_road)) * detrain
        p_aero = float(p_dims.get("aerobic_efficiency", prior_road)) * detrain
        p_econ = float(p_dims.get("running_economy", prior_road))
        p_cons = float(p_dims.get("consistency", prior_road))

        lr_scale = preset["lr_scale"]
        lower, upper = (-2.0, 3.0) if run_type in CRITICAL_RUN_TYPES else (-1.5, 1.5)

        if is_short_cooldown:
            dims = {
                "endurance": _r1(p_endur),
                "speed": _r1(p_speed),
                "aerobic_efficiency": _r1(p_aero),
                "running_economy": _r1(p_econ),
                "consistency": _r1(p_cons),
            }
        else:
            dims = {
                "endurance": _r1(_kalman_update(p_endur, ev_endurance, prior_sd_base, obs_sd_endur, lr_scale)),
                "speed": _r1(_kalman_update(p_speed, ev_speed, prior_sd_base, obs_sd_speed, lr_scale)),
                "aerobic_efficiency": _r1(_kalman_update(p_aero, ev_aerobic, prior_sd_base, obs_sd_aero, lr_scale)),
                "running_economy": _r1(_kalman_update(p_econ, ev_economy, prior_sd_base * 0.9, obs_sd_econ, lr_scale)),
                "consistency": _r1(
                    _kalman_update(p_cons, ev_consistency, prior_sd_base * 0.9, 6.5 if runs_6w is not None else 12.0, lr_scale)
                ),
            }

        # Trail 5D Kalman update (bidirectional shared aerobic_base + 4 trail-specific dimensions)
        p_t_aero = float(p_trail.get("aerobic_base", prior_trail)) * detrain
        p_t_climb = float(p_trail.get("climbing", prior_trail))
        p_t_gap = float(p_trail.get("trail_gap_efficiency", prior_trail))
        p_t_endur = float(p_trail.get("mountain_endurance", prior_trail))
        p_t_down = float(p_trail.get("downhill_control", prior_trail))

        shared_road_aerobic = _clamp(
            0.45 * dims["aerobic_efficiency"] + 0.30 * dims["endurance"] + 0.25 * dims["speed"],
            15.0,
            98.0,
        )

        if subtype == "trail_run":
            trail_sd = 4.5 + cold_boost * 0.5 + gap_boost * 0.5
            if ev_trail_aero is not None:
                aero_target = max(ev_trail_aero, shared_road_aerobic * 0.95) if has_road_history else ev_trail_aero
                t_aero = _r1(_kalman_update(p_t_aero, aero_target, trail_sd, obs_sd_trail_aero or 6.5, lr_scale))
            else:
                aero_target = shared_road_aerobic if has_road_history else p_t_aero
                t_aero = _r1(p_t_aero)

            ev_gap_base = max(t_aero, aero_target)
            ev_t_gap = _clamp(ev_gap_base + drift_adj_gap, 18.0, 98.0)
            ss_vdot_val = metrics.get("steady_state_vdot")
            if ss_vdot_val and ss_vdot_val >= 28.0:
                ss_sc = vdot_to_ability_score(ss_vdot_val)
                if ss_sc and ss_sc > ev_t_gap:
                    ev_t_gap = _clamp(0.60 * ev_t_gap + 0.40 * ss_sc, 18.0, 98.0)

            t_climb = _r1(_kalman_update(p_t_climb, climb_score, trail_sd, 5.5, lr_scale))
            t_gap = _r1(_kalman_update(p_t_gap, ev_t_gap, trail_sd, 5.5, lr_scale))
            t_endur = _r1(_kalman_update(p_t_endur, mtn_endur_score, trail_sd, 5.0, lr_scale))
            t_down = (
                _r1(_kalman_update(p_t_down, downhill_score, trail_sd, 5.5, lr_scale))
                if downhill_score is not None
                else _r1(p_t_down)
            )

            # Pure-trail athletes: keep hidden road placeholder gently aligned with shared aerobic engine
            if not has_road_history:
                road_ref = _clamp(t_aero * 0.95, 20.0, 95.0)
                dims["aerobic_efficiency"] = _r1(_kalman_update(p_aero, road_ref, 3.0, 7.0, lr_scale))
                dims["speed"] = _r1(_kalman_update(p_speed, road_ref * 0.96, 3.0, 8.0, lr_scale))
        else:
            # Road days sync shared aerobic_base; before first trail run, keep trail placeholder aligned with current fitness
            if is_short_cooldown:
                t_aero = _r1(p_t_aero)
                t_climb = _r1(p_t_climb)
                t_gap = _r1(p_t_gap)
                t_endur = _r1(p_t_endur)
                t_down = _r1(p_t_down)
            elif not has_trail_history:
                sync_sd = 3.5 + cold_boost * 0.4
                t_aero = _r1(_kalman_update(p_t_aero, shared_road_aerobic, sync_sd, 5.0, lr_scale))
                t_climb = _r1(_kalman_update(p_t_climb, shared_road_aerobic * 0.94, sync_sd, 6.0, lr_scale))
                t_gap = _r1(_kalman_update(p_t_gap, shared_road_aerobic * 0.95, sync_sd, 5.5, lr_scale))
                t_endur = _r1(_kalman_update(p_t_endur, dims["endurance"] * 0.94, sync_sd, 6.0, lr_scale))
                t_down = _r1(_kalman_update(p_t_down, shared_road_aerobic * 0.94, sync_sd, 6.0, lr_scale))
            else:
                t_aero = _r1(_kalman_update(p_t_aero, shared_road_aerobic, 3.0 + cold_boost * 0.3, 5.5, lr_scale))
                t_climb = _r1(p_t_climb)
                t_gap = (
                    _r1(_kalman_update(p_t_gap, shared_road_aerobic * 0.96, 2.5, 10.0, lr_scale))
                    if shared_road_aerobic * 0.96 > p_t_gap
                    else _r1(p_t_gap)
                )
                t_endur = _r1(p_t_endur)
                t_down = _r1(p_t_down)

        # Compute guarded Road score & re-center 5D
        target_road = prior_road if is_short_cooldown else sum(dims[k] * rw[k] for k in rw)
        raw_delta = _clamp(target_road - prior_road, lower, upper)
        if subtype == "trail_run" and raw_delta < 0.0:
            raw_delta = 0.0
        if run_type in RECOVERY_RUN_TYPES and quality_score >= 75.0 and raw_delta < 0.0:
            raw_delta = 0.1 if quality_score >= 86.0 else 0.0

        road_score = _r1(_clamp(prior_road + raw_delta, 0.0, 100.0))
        road_delta = _r1(road_score - prior_road)
        dim_shift = road_score - sum(dims[k] * rw[k] for k in rw)
        dims = {k: _r1(_clamp(v + dim_shift, 0.0, 100.0)) for k, v in dims.items()}

        # Compute guarded Trail score & re-center 5D symmetrically
        trail_breakdown = {
            "aerobic_base": t_aero,
            "climbing": t_climb,
            "trail_gap_efficiency": t_gap,
            "mountain_endurance": t_endur,
            "downhill_control": t_down,
        }
        target_trail = prior_trail if is_short_cooldown else sum(trail_breakdown[k] * tw[k] for k in tw)
        raw_trail_delta = _clamp(target_trail - prior_trail, lower, upper)
        if run_type in RECOVERY_RUN_TYPES and quality_score >= 75.0 and raw_trail_delta < 0.0:
            raw_trail_delta = 0.0
        trail_score = _r1(_clamp(prior_trail + raw_trail_delta, 0.0, 100.0))
        trail_delta = _r1(trail_score - prior_trail)
        trail_shift = trail_score - sum(trail_breakdown[k] * tw[k] for k in tw)
        trail_breakdown = {k: _r1(_clamp(v + trail_shift, 0.0, 100.0)) for k, v in trail_breakdown.items()}

        if is_short_cooldown:
            reasoning = (
                f"短距离冷身/慢走（{distance_m / 1000.0:.2f} km）观测方差极高，不扰动长期能力总分，"
                f"路跑综合分维持 {road_score:.1f}（{road_delta:+.1f}），越野综合分维持 {trail_score:.1f}（{trail_delta:+.1f}）。"
            )
        elif subtype == "trail_run":
            eq_km = (distance_m / 1000.0) + ((metrics.get("elevation_gain_m") or 0.0) / 100.0)
            reasoning = (
                f"越野五维专项更新（ITRA 等强 {eq_km:.1f} km）：按爬坡代谢有氧、爬坡 VAM、起伏巡航、山地耐力与下坡控速"
                f"更新越野综合分至 {trail_score:.1f}（{trail_delta:+.1f}），路跑综合分不受技术山路拖累（{road_score:.1f}）。"
            )
        elif run_type in RECOVERY_RUN_TYPES and quality_score >= 75.0:
            reasoning = (
                f"优质{run_type_label}（执行分 {quality_score:.1f}）触发双侧恢复跑保护机制，不因慢配速扣减总分，"
                f"路跑综合分 {road_delta:+.1f} 至 {road_score:.1f}，越野综合分 {trail_delta:+.1f} 至 {trail_score:.1f}。"
            )
        else:
            reasoning = (
                f"基于稳态有效跑力 VDOT {eff_vdot:.1f}（单次能力 {single_ability:.1f}）与执行质量 {quality_score:.1f} "
                f"执行方差自适应更新：路跑综合分 {road_delta:+.1f} 至 {road_score:.1f}，越野综合分 {trail_delta:+.1f} 至 {trail_score:.1f}。"
            )

    road_confidence = "high" if road_count_90d >= 4 else "medium" if road_count_90d >= 2 else "low"
    trail_confidence = "high" if trail_count_90d >= 4 else "medium" if trail_count_90d >= 2 else "low"
    # The first imported activity cannot establish a six-week training volume.
    first_logged_run = history_summary.get("prior_run_count") == 0 and runs_6w == 1
    race_times = _estimate_race_times(
        road_score,
        dims["aerobic_efficiency"],
        dims["endurance"],
        dims["speed"],
        dims["consistency"],
        weekly_km=None if first_logged_run else weekly_km,
        longest_km=longest_km,
        variant=physiology_variant,
        cs_vdot=cs_vdot,
    )
    trail_mids = _predict_trail_mid_seconds(
        trail_score,
        trail_breakdown,
        weekly_climb=weekly_climb,
        longest_itra_eq_km=longest_itra_eq_km,
        variant=physiology_variant,
    )
    bands = [("20k", 0.085, 5), ("30k", 0.095, 5), ("50k", 0.110, 5), ("100k", 0.130, 10)]
    trail_times = {
        key: f"{_fmt_trail_clock(trail_mids[key] * (1.0 - half_band), step_m)} - {_fmt_trail_clock(trail_mids[key] * (1.0 + half_band), step_m)}"
        for key, half_band, step_m in bands
    }
    hrr_val = metrics.get("hr_reserve_pct")
    if hrr_val is None and metrics.get("avg_hr") is not None:
        hrr_val = 100.0 * (float(metrics["avg_hr"]) - rest_hr) / max(30.0, float(max_hr - rest_hr))
    itra_score = (
        predict_single_itra_score(
            distance_m,
            float(metrics.get("elevation_gain_m") or 0.0),
            duration_s,
            elev_loss_m=float(metrics["elevation_loss_m"]) if metrics.get("elevation_loss_m") is not None else None,
            elapsed_duration_s=packet.get("elapsed_duration_s"),
            is_race=(run_type == "trail_race"),
            hrr_pct=float(hrr_val) if hrr_val is not None else None,
            score_model=itra_score_model,
        )
        if subtype == "trail_run"
        else None
    )
    itra_index = predict_overall_itra_index(
        trail_mids,
        trail_history_36m=history_summary.get("trail_history_36m"),
        as_of_date=str(packet.get("start_time_local") or "")[:10] or None,
        longest_itra_eq_km_6w=longest_itra_eq_km,
        score_model=itra_score_model,
    )
    ai_review = _build_coach_review(
        run_type,
        run_type_label,
        subtype,
        distance_m,
        duration_s,
        metrics,
        single_ability,
        quality_score,
        quality_breakdown,
        road_score,
        road_delta,
        trail_score,
        trail_delta,
        history_summary,
        profile,
        itra_score=itra_score,
        itra_index=itra_index,
    )

    return SingleEvaluationOutput.model_validate(
        {
            "schema_version": "1.0",
            "run_type_inferred": run_type,
            "run_type_label_zh": run_type_label,
            "single_scores": {
                "ability_score": single_ability,
                "ability_score_road_equiv": road_equiv,
                "quality_score": quality_score,
                "quality_breakdown": quality_breakdown,
                "itra_score": itra_score,
            },
            "overall_scores_update": {
                "road_ability_score": road_score,
                "road_delta": road_delta,
                "road_confidence": road_confidence,
                "road_five_dimensions": dims,
                "estimated_race_times": race_times,
                "trail_ability_score": trail_score,
                "trail_delta": trail_delta,
                "trail_confidence": trail_confidence,
                "trail_breakdown": trail_breakdown,
                "estimated_trail_times": trail_times,
                "itra_index": itra_index,
                "update_reasoning": reasoning,
            },
            "ai_review": ai_review,
        }
    )


def _evaluate_baseline(data, preset_name):
    preset = PRESETS.get(preset_name) or PRESETS["balanced_v1"]
    count = int(data.get("count") or 0)
    latest = data.get("latest") or {}
    road = float(latest.get("road_ability_score") or 50.0)
    trail = float(latest.get("trail_ability_score") or 45.0)
    dims = latest.get("road_five_dimensions") or {}
    t_dims = normalize_trail_breakdown(latest.get("trail_breakdown")) or {}
    race = latest.get("estimated_race_times") or {}
    trail_race = latest.get("estimated_trail_times") or {}
    profile_mode = data.get("discipline_profile") or "dual"
    start_str = str(data.get("from") or "")[:10]
    end_str = str(data.get("to") or "")[:10]

    road_dim_names = {
        "endurance": "耐力",
        "speed": "速度与阈值",
        "aerobic_efficiency": "有氧效率",
        "running_economy": "跑姿经济",
        "consistency": "训练规律",
    }
    trail_dim_names = {
        "aerobic_base": "有氧底座",
        "climbing": "爬坡能力",
        "trail_gap_efficiency": "起伏巡航",
        "mountain_endurance": "山地耐力",
        "downhill_control": "下坡控速",
    }

    if profile_mode == "trail_only":
        headline = f"本地算法基线建立完成 · 越野综合分 {trail:.1f}"
        summary = (
            f"基于 {count} 条历史越野记录（{start_str} 至 {end_str}），"
            f"采用「{preset['label']}」（爬坡代谢有氧 + 心率归一化 VAM + ITRA 山地耐力 + 下坡控速）完成因果串行滚动标定。"
            f"当前越野综合能力 {trail:.1f} 分"
            + (f"，20K(+1000m) 预估参考 {trail_race['20k']}、50K(+2500m) {trail_race['50k']}。" if trail_race.get("20k") else "。")
        )
    elif profile_mode == "road_only":
        headline = f"本地算法基线建立完成 · 路跑综合分 {road:.1f}"
        summary = (
            f"基于 {count} 条历史路跑记录（{start_str} 至 {end_str}），"
            f"采用「{preset['label']}」（稳态段 VDOT + Strava 经验 GAP + 同负荷心率漂移 + 卡尔曼方差自适应更新）完成因果串行滚动标定。"
            f"当前路跑综合能力 {road:.1f} 分"
            + (f"，10K 预估参考 {race['10k']}、半马 {race['half_marathon']}。" if race.get("10k") else "。")
        )
    else:
        headline = f"本地算法基线建立完成 · 路跑 {road:.1f} / 越野 {trail:.1f}"
        summary = (
            f"基于 {count} 条历史训练记录（{start_str} 至 {end_str}），"
            f"采用「{preset['label']}」（双五维对称模型 + 双向共享有氧底座 + Strava GAP + 卡尔曼方差更新）完成因果串行滚动标定。"
            f"当前路跑综合能力 {road:.1f} 分、越野综合能力 {trail:.1f} 分"
            + (f"，10K 参考 {race['10k']}" if race.get("10k") else "")
            + (f"、越野 30K(+1500m) 参考 {trail_race['30k']}。" if trail_race.get("30k") else "。")
        )

    recs = []
    if profile_mode != "trail_only" and dims:
        strongest = max(dims, key=lambda k: dims[k])
        weakest = min(dims, key=lambda k: dims[k])
        if strongest != weakest:
            recs.append(
                f"路跑五维优势为「{road_dim_names.get(strongest, strongest)}」（{dims[strongest]:.1f} 分），建议优先补强「{road_dim_names.get(weakest, weakest)}」（{dims[weakest]:.1f} 分）。"
            )
    if profile_mode != "road_only" and t_dims:
        t_strong = max(t_dims, key=lambda k: t_dims[k])
        t_weak = min(t_dims, key=lambda k: t_dims[k])
        if t_strong != t_weak:
            recs.append(
                f"越野五维优势为「{trail_dim_names.get(t_strong, t_strong)}」（{t_dims[t_strong]:.1f} 分），可针对性打磨「{trail_dim_names.get(t_weak, t_weak)}」（{t_dims[t_weak]:.1f} 分）。"
            )
    recs.append("日常训练遵循 Seiler 80/20 极化分布：约 80% 时长保持 Z1–Z2 轻松有氧，20% 精准完成阈值/间歇或持续爬坡质量课。")
    if profile_mode == "dual" and latest.get("trail_confidence") == "low":
        recs.append("近 90 天越野实测样本较少，后续完成 2 次以上山野升降训练后越野五维将进一步精准收敛。")
    elif profile_mode == "dual" and latest.get("road_confidence") == "low":
        recs.append("近 90 天路跑实测样本较少，后续完成 2 次以上平路训练后路跑五维将进一步精准收敛。")
    else:
        recs.append("建议持续关注长距离同负荷心率漂移（目标 < 5%）与周负荷循序渐进，兼顾高低强度交替。")

    return BaselineReportOutput(headline=headline, summary=summary, recommendations=recs)


def _evaluate_periodic_report(data, preset_name):
    preset = PRESETS.get(preset_name) or PRESETS["balanced_v1"]
    rtype = "周报" if data.get("report_type") == "weekly" else "月报"
    period_start = data.get("period_start", "")
    period_end = data.get("period_end", "")
    partial_tag = "（截至当前）" if data.get("is_partial") else ""
    runs = int(data.get("run_count") or 0)
    dist_km = float(data.get("total_distance_km") or 0.0)
    elev_m = float(data.get("total_elevation_gain_m") or 0.0)
    dur_h = float(data.get("total_duration_s") or 0.0) / 3600.0
    vol_pct = data.get("volume_change_pct")
    seiler = data.get("seiler_80_20")
    hr_cov = float(data.get("hr_coverage_ratio") or 0.0)
    ability_end = data.get("ability_end") or {}
    road_delta = data.get("road_delta")
    trail_delta = data.get("trail_delta")
    load_end = data.get("load_end") or {}
    tsb = load_end.get("tsb")
    discipline_profile = data.get("discipline_profile") or "dual"

    headline = f"本地统计{rtype} · {dist_km:.1f} km / {runs} 次训练{partial_tag}"
    summary_parts = [
        f"本周期（{period_start} 至 {period_end}{partial_tag}）共完成 {runs} 次有效训练，累计跑量 {dist_km:.1f} km、耗时 {dur_h:.1f} 小时、爬升 {elev_m:.0f} m。"
    ]
    if vol_pct is not None:
        summary_parts.append(f"跑量较上一周期变化 {vol_pct:+.1f}%。")
    if ability_end.get("road_ability_score") is not None:
        r_str = f"{ability_end['road_ability_score']:.1f}" + (f"（{road_delta:+.1f}）" if road_delta is not None else "")
        t_str = f"{ability_end['trail_ability_score']:.1f}" + (f"（{trail_delta:+.1f}）" if trail_delta is not None else "")
        if discipline_profile == "trail_only":
            summary_parts.append(f"周期末越野综合分 {t_str}。")
        elif discipline_profile == "road_only":
            summary_parts.append(f"周期末路跑综合分 {r_str}。")
        else:
            summary_parts.append(f"周期末路跑综合分 {r_str}，越野综合分 {t_str}。")
    summary = "".join(summary_parts)

    highlights = []
    if runs >= 3 and dist_km >= 20:
        highlights.append(f"训练节奏稳定：本周期完成 {runs} 次有效训练，总跑量 {dist_km:.1f} km")
    if seiler and hr_cov >= 0.5:
        low_pct = seiler["low_pct"]
        if low_pct >= 72:
            highlights.append(f"有氧底座扎实：低强度（Z1–Z2）占比 {low_pct:.0f}%（心率覆盖率 {hr_cov * 100:.0f}%），契合 Seiler 80/20 原则")
        else:
            highlights.append(f"中高强度刺激充分：Z3–Z5 合计占比 {100.0 - low_pct:.0f}%（心率覆盖率 {hr_cov * 100:.0f}%）")
    if discipline_profile != "trail_only" and road_delta is not None and road_delta > 0:
        highlights.append(f"路跑综合能力分稳步提升 {road_delta:+.1f} 分")
    if discipline_profile != "road_only" and trail_delta is not None and trail_delta > 0:
        highlights.append(f"越野综合能力分稳步提升 {trail_delta:+.1f} 分")
    if elev_m >= 300:
        highlights.append(f"本周期累计爬升 {elev_m:.0f} m，持续强化山地爬坡与下坡耐受能力")
    if not highlights:
        highlights.append(f"顺利完成本周期 {runs} 次记录与自动校准归档")

    if tsb is not None and tsb < -18:
        fatigue = f"深度疲劳提示：周期末 TSB 为 {tsb:.1f}（ATL {load_end.get('atl', 0):.1f} / CTL {load_end.get('ctl', 0):.1f}），建议下周期降量 20%–30% 并以轻松恢复跑为主。"
    elif tsb is not None and tsb < -12:
        fatigue = f"疲劳累积提示：周期末 TSB 为 {tsb:.1f}，处于高负荷刺激期，需保证睡眠与补给，避免连续高强度堆砌。"
    elif vol_pct is not None and vol_pct > 20:
        fatigue = f"跑量增幅提醒：本周期跑量环比增长 {vol_pct:+.1f}%（高于 10%–15% 稳健增幅），下周期建议持平巩固以防软组织劳损。"
    elif tsb is not None:
        fatigue = f"负荷状态良好：周期末 ATL {load_end.get('atl', 0):.1f} / CTL {load_end.get('ctl', 0):.1f} / TSB {tsb:+.1f}，处于良性适应区间。"
    else:
        fatigue = "有效心率负荷样本较少，建议后续持续佩戴心率监测以完整追踪 ATL/CTL/TSB 趋势。"

    next_focus = []
    if seiler and hr_cov >= 0.5 and seiler["low_pct"] < 68:
        next_focus.append(f"优化强度极化分布：当前 Z1–Z2 占比 {seiler['low_pct']:.0f}% 偏低，下周期将轻松跑心率压回 Z2 以内，避免中强度垃圾疲劳。")
    else:
        next_focus.append("维持约 80% 低强度有氧底座 + 1–2 次精准阈值/间歇或山地持续爬坡质量课。")
    if tsb is not None and tsb < -16:
        next_focus.append("下周期优先安排减量恢复周（跑量下调约 20%），待 TSB 回升至 -5 以上再恢复强度课。")
    elif discipline_profile == "trail_only":
        next_focus.append("关注长距离高爬升后的同负荷心率漂移（目标 < 5%）与下坡股四头肌离心耐受控制。")
    else:
        next_focus.append("关注长距离后半程同负荷心率漂移（目标 < 5%）与跑姿/地形巡航经济性。")
    if data.get("upcoming_goals"):
        g = data["upcoming_goals"][0]
        pred = g.get("prediction") if isinstance(g.get("prediction"), dict) else None
        pred_hint = ""
        if pred and pred.get("estimated_range"):
            gap_part = f"，{pred['target_gap_label_zh']}" if pred.get("target_gap_label_zh") else ""
            pred_hint = f"（当前实时预估 {pred['estimated_range']}{gap_part}）"
        next_focus.append(
            f"备赛锚点：距「{g.get('name') or '目标赛事'}」还剩 {g.get('days_to_race')} 天{pred_hint}，按赛前周期节奏微调长距离与减量窗口。"
        )

    md_lines = [
        f"# {headline}",
        "",
        f"> 本报告由 **Chasqui 本地专业算法引擎（{preset['label']}）** 离线生成，基于确定性生理统计快照，不涉及外部模型联网。",
        "",
        "## 周期概览",
        "",
        summary,
        "",
        "## 关键指标与强度分布",
        "",
        f"- **有效训练**：{runs} 次｜**总跑量**：{dist_km:.1f} km｜**总时长**：{dur_h:.1f} 小时｜**累计爬升**：{elev_m:.0f} m",
    ]
    if seiler:
        md_lines.append(
            f"- **Seiler 强度分布（有效心率覆盖率 {hr_cov * 100:.0f}%）**：Z1–Z2 低强度 **{seiler['low_pct']:.1f}%** · Z3 节奏 **{seiler['mid_pct']:.1f}%** · Z4–Z5 高强度 **{seiler['high_pct']:.1f}%**"
        )
    else:
        md_lines.append("- **心率强度分布**：本周期缺少有效心率数据（严格不计入低强度分布）")
    if data.get("avg_ef") is not None:
        md_lines.append(
            f"- **有氧效率**：均效率因子 EF **{data['avg_ef']:.2f}**"
            + (f"｜均同负荷漂移 **{data['avg_decoupling_pct']:.1f}%**" if data.get("avg_decoupling_pct") is not None else "")
        )
    md_lines += [
        "",
        "## 本周期亮点",
        "",
        *[f"- {item}" for item in highlights],
        "",
        "## 疲劳负荷与风险评估",
        "",
        fatigue,
        "",
        "## 下一周期训练重点",
        "",
        *[f"1. {item}" for item in next_focus],
    ]

    return PeriodicReportOutput(
        headline=headline,
        summary=summary,
        highlights=highlights,
        fatigue_and_risk=fatigue,
        next_period_focus=next_focus,
        markdown_body="\n".join(md_lines),
    )


def score_local(prompt, config, schema):
    """Unified deterministic entry point matching Executor.call contract."""
    envelope = json.loads(prompt)
    data = envelope.get("data", envelope)
    preset_name = (config or {}).get("model") or "balanced_v1"
    physiology_variant = (config or {}).get("physiology_variant") or DEFAULT_PHYSIOLOGY_VARIANT
    itra_score_model = (config or {}).get("itra_score_model") or DEFAULT_ITRA_SCORE_MODEL

    if schema is BaselineReportOutput:
        return _evaluate_baseline(data, preset_name)

    if schema is PeriodicReportOutput:
        return _evaluate_periodic_report(data, preset_name)

    if schema is WindowBatchEvaluationOutput:
        ordered = data.get("ordered_activities") or []
        items = []
        carry_prior = None
        for entry in ordered:
            prior_arg = carry_prior if entry.get("carry_from") else entry.get("prior")
            ev = _evaluate_activity(entry, prior_arg, preset_name, physiology_variant, itra_score_model)
            carry_prior = ev.overall_scores_update.model_dump(by_alias=True)
            items.append({"activity_id": entry["activity_id"], "evaluation": ev})
        return WindowBatchEvaluationOutput.model_validate({"items": items})

    return _evaluate_activity(data, None, preset_name, physiology_variant, itra_score_model)
