"""Decoupled sports-science physiological core for Chasqui.

Separates published endurance & trail physiological models (Layer 1) from
Chasqui's 0-100 ability score mapping, Kalman evolution, and coaching text (Layer 2).

Included peer-reviewed / industry-standard models:
  Road:
    - Daniels & Gilbert (1979 / 2014): VO2 kinetics & VDOT race-time solver
    - Emig & Peltonen (Nature Communications, 2020): dual-parameter aerobic power + logarithmic endurance decay
    - Runalyze Effective VO2max + Marathon Shape: convex volume/long-run readiness scaling
    - Vickers & Vertosick (BMC, 2016) / Smyth (MSSE, 2020): recreational volume-adjusted marathon conversion
    - 2-Parameter Critical Speed (CS / D') from longitudinal MMP curves (GoldenCheetah / intervals.icu)
  Trail:
    - ITRA Effort-Distance (km + D+/100) & piecewise ultra fatigue curves (TRAP / ITRA 2018)
    - Emig-Peltonen logarithmic endurance extended to mountain ITRA effort-distance
    - Runalyze-style Climb Shape mountain readiness model
"""

from __future__ import annotations

import itertools
import math
from datetime import date

from chasqui.fit.features import (
    estimate_vdot,
    sustainable_vo2_fraction,
    vo2_from_speed_m_per_min,
)

# ---------------------------------------------------------------------------
# Fundamental conversions & Daniels-Gilbert (1979/2014) solver
# ---------------------------------------------------------------------------


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def ability_to_vdot(score: float) -> float:
    """Inverse of vdot_to_ability_score piecewise-linear curve."""
    knots = (
        (5.0, 15.0),
        (20.0, 25.0),
        (40.0, 35.0),
        (60.0, 45.0),
        (70.0, 50.0),
        (80.0, 55.0),
        (90.0, 62.0),
        (98.0, 72.0),
        (100.0, 85.0),
    )
    if score <= knots[0][0]:
        return knots[0][1]
    for (x0, y0), (x1, y1) in itertools.pairwise(knots):
        if score <= x1:
            t = (score - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return 85.0


def solve_daniels_race_seconds(vdot: float, distance_m: float) -> float:
    """Solve VO2(distance_m / t) = vdot * F(t) via bisection for finish time in seconds."""
    vdot = clamp(vdot, 18.0, 85.0)
    low_min = distance_m / 450.0
    high_min = distance_m / 65.0
    for _ in range(42):
        mid = 0.5 * (low_min + high_min)
        vel = distance_m / mid
        req = vo2_from_speed_m_per_min(vel) / sustainable_vo2_fraction(mid)
        if req > vdot:
            low_min = mid
        else:
            high_min = mid
    return 0.5 * (low_min + high_min) * 60.0


def daniels_speed_at_duration(vdot: float, duration_s: float) -> float:
    """Maximal sustainable speed (m/s) predicted by Daniels-Gilbert for duration_s."""
    minutes = max(1.0, duration_s / 60.0)
    target_vo2 = clamp(vdot, 18.0, 85.0) * sustainable_vo2_fraction(minutes)
    # Invert quadratic: 0.000104 v^2 + 0.182258 v - (target_vo2 + 4.60) = 0
    a = 0.000104
    b = 0.182258
    c = -(target_vo2 + 4.60)
    disc = max(0.0, b * b - 4.0 * a * c)
    vel_m_per_min = (-b + math.sqrt(disc)) / (2.0 * a)
    return max(1.2, vel_m_per_min / 60.0)


# ---------------------------------------------------------------------------
# 2-Parameter Critical Speed (CS / D') from longitudinal MMP curve
# ---------------------------------------------------------------------------


def fit_critical_speed(mmp_speed_by_s: dict[str | int, float]) -> dict | None:
    """Fit linear distance-time Critical Speed model: d(t) = CS * t + D'.

    Requires >= 3 valid maximal mean GAP speed windows spanning >= 300s range
    (typically 180s, 300s, 600s, 1200s, 1800s, 2700s).
    """
    pts: list[tuple[float, float]] = []
    for raw_t, spd in (mmp_speed_by_s or {}).items():
        try:
            t_s = float(raw_t)
            v = float(spd)
        except (TypeError, ValueError):
            continue
        if 180.0 <= t_s <= 3600.0 and 1.6 <= v <= 7.0:
            pts.append((t_s, v * t_s))
    if len(pts) < 3:
        return None
    pts.sort()
    if pts[-1][0] - pts[0][0] < 300.0:
        return None

    # Enforce monotonic envelope on distance and decreasing speed (reject noisy submax shorter windows)
    cleaned: list[tuple[float, float]] = []
    for t_s, dist in pts:
        if cleaned and dist <= cleaned[-1][1]:
            continue
        cleaned.append((t_s, dist))
    if len(cleaned) < 3:
        return None

    n = float(len(cleaned))
    mt = sum(t for t, _ in cleaned) / n
    md = sum(d for _, d in cleaned) / n
    s_tt = sum((t - mt) ** 2 for t, _ in cleaned)
    if s_tt <= 1e-6:
        return None
    cs = sum((t - mt) * (d - md) for t, d in cleaned) / s_tt
    d_prime = md - cs * mt

    # Physiological sanity bounds (Jones et al. 2019: CS 1.8..6.2 m/s, D' 40..450 m)
    if not (1.8 <= cs <= 6.2 and 30.0 <= d_prime <= 480.0):
        return None
    ss_tot = sum((d - md) ** 2 for _, d in cleaned)
    ss_res = sum((d - (cs * t + d_prime)) ** 2 for t, d in cleaned)
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-6 else 0.0
    if r2 < 0.96:
        return None

    # CS approximates ~35-45 min threshold speed -> convert 40 min @ CS to VDOT anchor
    cs_vdot = estimate_vdot(cs * 2400.0, 2400.0)
    return {
        "cs_m_s": round(cs, 3),
        "d_prime_m": round(d_prime, 1),
        "r2": round(r2, 4),
        "cs_vdot": round(cs_vdot, 2) if cs_vdot is not None else None,
    }


# ---------------------------------------------------------------------------
# Road Race Prediction Models (Midpoint Finish Seconds: 5k / 10k / HM / FM)
# ---------------------------------------------------------------------------


def _road_readiness(
    weekly_km: float | None,
    longest_km: float | None,
    endurance_score: float,
) -> tuple[float, float]:
    """Compute half-marathon and marathon readiness ratios in [0.25, 1.05]."""
    if weekly_km is not None and longest_km is not None and (weekly_km > 0 or longest_km > 0):
        hm_r = clamp(
            0.55 * clamp(weekly_km / 45.0, 0.30, 1.05) + 0.45 * clamp(longest_km / 20.0, 0.30, 1.05),
            0.30,
            1.05,
        )
        fm_r = clamp(
            0.55 * clamp(weekly_km / 70.0, 0.25, 1.05) + 0.45 * clamp(longest_km / 30.0, 0.25, 1.05),
            0.25,
            1.05,
        )
    elif weekly_km is not None and weekly_km > 0:
        hm_r = clamp(weekly_km / 45.0, 0.30, 1.05)
        fm_r = clamp(weekly_km / 70.0, 0.25, 1.05)
    else:
        hm_r = clamp(0.35 + (endurance_score / 100.0) * 0.70, 0.35, 1.02)
        fm_r = clamp(0.28 + (endurance_score / 100.0) * 0.72, 0.28, 1.02)
    return hm_r, fm_r


def predict_road_chasqui_v2(
    base_vdot: float,
    *,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    endurance_score: float = 65.0,
) -> dict[str, float]:
    """Calibrated Chasqui v2.0 road durability model (benchmarked on Vickers 2016)."""
    hm_r, fm_r = _road_readiness(weekly_km, longest_km, endurance_score)
    # Sublinear (sqrt) penalty at low readiness prevents extreme >20 min over-penalty for <40 km/w runners
    hm_deficit = max(0.0, 1.0 - hm_r)
    fm_deficit = max(0.0, 1.0 - fm_r)
    decay_mult = {
        "5k": 1.000,
        "10k": 1.004 + hm_deficit * 0.020,
        "half_marathon": 1.008 + (hm_deficit**0.90) * 0.062,
        "marathon": 1.040 + (fm_deficit**0.85) * 0.135,
    }
    return {
        "5k": solve_daniels_race_seconds(base_vdot, 5000.0) * decay_mult["5k"],
        "10k": solve_daniels_race_seconds(base_vdot, 10000.0) * decay_mult["10k"],
        "half_marathon": solve_daniels_race_seconds(base_vdot, 21097.5) * decay_mult["half_marathon"],
        "marathon": solve_daniels_race_seconds(base_vdot, 42195.0) * decay_mult["marathon"],
    }


def solve_emig_peltonen_seconds(v_c: float, gamma_l: float, distance_m: float, t_c_s: float = 360.0) -> float:
    """Solve Emig & Peltonen (Nature Communications, 2020) power-duration equation for t > t_c.

    v(t) = v_c * (1 - gamma_l * ln(t / t_c)), solving d(t) = v(t) * t = distance_m via bisection.
    Since d(t) is strictly increasing on [t_c, t_peak] where t_peak = t_c * exp(1/gamma_l - 1),
    bisecting up to t_peak guarantees exact convergence without hitting an artificial ceiling.
    """
    gamma_l = clamp(gamma_l, 0.035, 0.115)
    v_c = max(1.8, v_c)
    low_s = max(t_c_s * 1.01, distance_m / (v_c * 1.05))
    t_peak = t_c_s * math.exp((1.0 / gamma_l) - 1.0)
    max_reachable = v_c * gamma_l * t_peak
    if distance_m >= max_reachable * 0.995:
        return distance_m / max(0.8, v_c * gamma_l)
    high_s = max(low_s * 1.5, min(t_peak, distance_m / max(0.6, v_c * gamma_l)))
    for _ in range(48):
        mid = 0.5 * (low_s + high_s)
        frac = max(gamma_l, 1.0 - gamma_l * math.log(mid / t_c_s))
        pred_dist = v_c * frac * mid
        if pred_dist < distance_m:
            low_s = mid
        else:
            high_s = mid
    return 0.5 * (low_s + high_s)


def predict_road_emig_peltonen(
    base_vdot: float,
    *,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    endurance_score: float = 65.0,
) -> dict[str, float]:
    """v2.1: Emig & Peltonen (Nature Comms 2020) dual-parameter logarithmic endurance model.

    Anchors v_c at t_c=6 min (vVO2max) from base_vdot, and maps training readiness to
    Emig-Peltonen's logarithmic decay parameter gamma_l (0.056 well-trained -> 0.075 low-volume).
    """
    _, fm_r = _road_readiness(weekly_km, longest_km, endurance_score)
    # Anchor v_c directly from Daniels 5K speed so 5K prediction matches base_vdot cleanly
    t_5k = solve_daniels_race_seconds(base_vdot, 5000.0)
    v_5k = 5000.0 / t_5k
    # Emig-Peltonen (Nature Comms 2020) Table 1 / Fig. 2: E_l in [2.8, 5.5] => gamma_l = 0.1/ln(E_l) in [0.059, 0.088]
    gamma_l = clamp(0.063 + max(0.0, 1.0 - fm_r) * 0.024 - max(0.0, fm_r - 1.0) * 0.03, 0.059, 0.088)
    # Invert v_5k = v_c * (1 - gamma_l * ln(t_5k / 360)) so short-distance anchor is exact
    denom = max(0.45, 1.0 - gamma_l * math.log(max(1.05, t_5k / 360.0)))
    v_c = v_5k / denom

    return {
        "5k": t_5k,
        "10k": solve_emig_peltonen_seconds(v_c, gamma_l, 10000.0),
        "half_marathon": solve_emig_peltonen_seconds(v_c, gamma_l, 21097.5),
        "marathon": solve_emig_peltonen_seconds(v_c, gamma_l, 42195.0),
    }


def predict_road_runalyze_shape(
    base_vdot: float,
    *,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    endurance_score: float = 65.0,
) -> dict[str, float]:
    """v2.2: Runalyze-inspired Marathon Shape model (2/3 weekly volume + 1/3 long-run shape).

    Target weekly volume scales smoothly with runner VDOT (Runalyze uses ~50-95 km/w depending on VDOT),
    and marathon/HM fatigue exponent shifts smoothly via Riegel conversion from 5K/10K physiological base.
    """
    # Runalyze target weekly km for 100% marathon shape scales modestly with VDOT (~55 km at VDOT 38 -> ~95 km at VDOT 62)
    target_weekly_km = clamp(25.0 + base_vdot * 1.10, 48.0, 105.0)
    target_long_km = 30.0
    if weekly_km is not None and weekly_km > 0:
        vol_comp = clamp(weekly_km / target_weekly_km, 0.20, 1.05)
        long_comp = (
            clamp(longest_km / target_long_km, 0.25, 1.05)
            if longest_km is not None and longest_km > 0
            else vol_comp
        )
        shape = clamp((2.0 / 3.0) * vol_comp + (1.0 / 3.0) * long_comp, 0.22, 1.05)
    else:
        shape = clamp(0.30 + (endurance_score / 100.0) * 0.70, 0.30, 1.02)

    t_5k = solve_daniels_race_seconds(base_vdot, 5000.0)
    t_10k_dan = solve_daniels_race_seconds(base_vdot, 10000.0)
    t_hm_dan = solve_daniels_race_seconds(base_vdot, 21097.5)
    t_fm_dan = solve_daniels_race_seconds(base_vdot, 42195.0)

    # Smooth convex shape correction on top of Daniels (at shape=1.0, ~+3% marathon buffer; at shape=0.35, ~+13%)
    deficit = max(0.0, 1.0 - shape)
    return {
        "5k": t_5k,
        "10k": t_10k_dan * (1.003 + deficit * 0.022),
        "half_marathon": t_hm_dan * (1.010 + deficit * 0.068),
        "marathon": t_fm_dan * (1.035 + (deficit**1.05) * 0.155),
    }


def predict_road_vickers_smyth(
    base_vdot: float,
    *,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    endurance_score: float = 65.0,
) -> dict[str, float]:
    """v2.3: Vickers & Vertosick (2016) / Smyth (2020) empirical recreational conversion.

    Incorporates Vickers' empirical finding that recreational fatigue scaling depends on
    BOTH weekly volume (miles/week) AND baseline speed (faster runners degrade less per km).
    """
    t_5k = solve_daniels_race_seconds(base_vdot, 5000.0)
    t_10k = solve_daniels_race_seconds(base_vdot, 10000.0)
    t_hm = solve_daniels_race_seconds(base_vdot, 21097.5)
    t_fm = solve_daniels_race_seconds(base_vdot, 42195.0)

    # Effective weekly km (fallback to endurance-implied volume when missing)
    w_km = weekly_km if (weekly_km is not None and weekly_km > 0) else (20.0 + endurance_score * 0.65)
    # Published recreational Riegel exponent (Smyth & Muniz-Pumares MSSE 2020: mean ~1.077, trained ~1.066, low-vol ~1.115)
    vol_norm = clamp((w_km - 25.0) / 65.0, 0.0, 1.15)
    speed_bonus = clamp((base_vdot - 45.0) / 80.0, -0.012, 0.012)
    exp_eff = clamp(1.115 - 0.044 * vol_norm - speed_bonus, 1.066, 1.122)

    # Blend Daniels curvature (40%) with volume-calibrated Riegel scaling (60%)
    hm_riegel = t_5k * ((21097.5 / 5000.0) ** (exp_eff - 0.020))
    fm_riegel = t_5k * ((42195.0 / 5000.0) ** exp_eff)
    return {
        "5k": t_5k,
        "10k": 0.60 * t_10k + 0.40 * (t_5k * (2.0 ** (exp_eff - 0.028))),
        "half_marathon": 0.45 * t_hm + 0.55 * hm_riegel,
        "marathon": 0.35 * (t_fm * 1.035) + 0.65 * fm_riegel,
    }


def predict_road_ensemble(
    base_vdot: float,
    *,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    endurance_score: float = 65.0,
    cs_vdot: float | None = None,
) -> dict[str, float]:
    """v2.4: Physics + Shape Ensemble (Runalyze Shape 40% + Emig-Peltonen 35% + Vickers-Smyth 25%).

    When a high-R2 90-day Critical Speed (CS) VDOT is available from wearable MMP curves,
    gently fuses it into the effective aerobic anchor before prediction.
    """
    eff_vdot = clamp(0.75 * base_vdot + 0.25 * cs_vdot, 18.0, 84.0) if cs_vdot is not None else base_vdot
    p_emig = predict_road_emig_peltonen(
        eff_vdot, weekly_km=weekly_km, longest_km=longest_km, endurance_score=endurance_score
    )
    p_runalyze = predict_road_runalyze_shape(
        eff_vdot, weekly_km=weekly_km, longest_km=longest_km, endurance_score=endurance_score
    )
    p_vickers = predict_road_vickers_smyth(
        eff_vdot, weekly_km=weekly_km, longest_km=longest_km, endurance_score=endurance_score
    )
    return {
        k: 0.35 * p_emig[k] + 0.40 * p_runalyze[k] + 0.25 * p_vickers[k]
        for k in ("5k", "10k", "half_marathon", "marathon")
    }


def predict_road_hybrid_v24_plus(
    base_vdot: float,
    *,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    endurance_score: float = 65.0,
    cs_vdot: float | None = None,
) -> dict[str, float]:
    """v2.4+: Hybrid Optimal Road Engine (production default).

    - Fuses high-R2 90-day Critical Speed (CS/D') VDOT (25%) into the aerobic anchor when available.
    - Short-to-medium (5K/10K/HM): 55% Calibrated v2.0 + 45% Runalyze Shape (avoids Emig's short-distance
      10K->HM conservatism while preserving Runalyze's VDOT-adaptive volume scaling).
    - Marathon (FM): 30% v2.0 + 30% Runalyze Shape + 25% Emig-Peltonen + 15% Vickers-Smyth
      (optimal accuracy across <40 km/w, 40-80+ km/w, Sub-3:15, and >4:45 cohorts).
    """
    eff_vdot = clamp(0.75 * base_vdot + 0.25 * cs_vdot, 18.0, 84.0) if cs_vdot is not None else base_vdot
    p_v20 = predict_road_chasqui_v2(
        eff_vdot, weekly_km=weekly_km, longest_km=longest_km, endurance_score=endurance_score
    )
    p_emig = predict_road_emig_peltonen(
        eff_vdot, weekly_km=weekly_km, longest_km=longest_km, endurance_score=endurance_score
    )
    p_run = predict_road_runalyze_shape(
        eff_vdot, weekly_km=weekly_km, longest_km=longest_km, endurance_score=endurance_score
    )
    p_vic = predict_road_vickers_smyth(
        eff_vdot, weekly_km=weekly_km, longest_km=longest_km, endurance_score=endurance_score
    )
    return {
        "5k": 0.55 * p_v20["5k"] + 0.45 * p_run["5k"],
        "10k": 0.55 * p_v20["10k"] + 0.45 * p_run["10k"],
        "half_marathon": 0.55 * p_v20["half_marathon"] + 0.45 * p_run["half_marathon"],
        "marathon": (
            0.30 * p_v20["marathon"]
            + 0.30 * p_run["marathon"]
            + 0.25 * p_emig["marathon"]
            + 0.15 * p_vic["marathon"]
        ),
    }


# ---------------------------------------------------------------------------
# Trail Ultra Prediction Models (Midpoint Finish Seconds: 20k / 30k / 50k / 100k)
# Standard ITRA brackets: 30 / 45 / 75 / 150 km-eq
# ---------------------------------------------------------------------------


def _trail_readiness(
    weekly_climb: float | None,
    longest_itra_eq_km: float | None,
    mtn_endur: float,
) -> tuple[float, float, float]:
    if weekly_climb is not None and longest_itra_eq_km is not None and (weekly_climb > 0 or longest_itra_eq_km > 0):
        r_30 = clamp(
            0.45 * clamp(weekly_climb / 800.0, 0.35, 1.05)
            + 0.55 * clamp(longest_itra_eq_km / 30.0, 0.35, 1.05),
            0.35,
            1.05,
        )
        r_50 = clamp(
            0.50 * clamp(weekly_climb / 1500.0, 0.30, 1.05)
            + 0.50 * clamp(longest_itra_eq_km / 45.0, 0.30, 1.05),
            0.30,
            1.05,
        )
        r_100 = clamp(
            0.55 * clamp(weekly_climb / 2400.0, 0.25, 1.05)
            + 0.45 * clamp(longest_itra_eq_km / 65.0, 0.25, 1.05),
            0.25,
            1.05,
        )
    else:
        r_30 = clamp(0.40 + (mtn_endur / 100.0) * 0.65, 0.40, 1.02)
        r_50 = clamp(0.32 + (mtn_endur / 100.0) * 0.68, 0.32, 1.02)
        r_100 = clamp(0.25 + (mtn_endur / 100.0) * 0.72, 0.25, 1.02)
    return r_30, r_50, r_100


def predict_trail_chasqui_v2(
    trail_vdot: float,
    tech_factor: float,
    *,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    mtn_endur: float = 65.0,
) -> dict[str, float]:
    """Calibrated Chasqui v2.0 trail ITRA model (aligned to TRAP 32k-finish empirical decay)."""
    r_30, r_50, r_100 = _trail_readiness(weekly_climb, longest_itra_eq_km, mtn_endur)
    t_30k_base = solve_daniels_race_seconds(trail_vdot, 30000.0) * tech_factor
    pace_30 = t_30k_base / 30.0
    # Empirical ITRA km-effort pace ratios vs 30 km-eq (TRAP 2018): 30K ~1.065, 50K ~1.12, 100K ~1.37
    return {
        "20k": pace_30 * 30.0 * (1.00 + max(0.0, 1.0 - r_30) * 0.12),
        "30k": pace_30 * 45.0 * (1.065 + max(0.0, 1.0 - r_30) * 0.15),
        "50k": pace_30 * 75.0 * (1.125 + max(0.0, 1.0 - r_50) * 0.20),
        "100k": pace_30 * 150.0 * (1.370 + max(0.0, 1.0 - r_100) * 0.26),
    }


def predict_trail_emig_itra(
    trail_vdot: float,
    tech_factor: float,
    *,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    mtn_endur: float = 65.0,
) -> dict[str, float]:
    """v2.1: Emig-Peltonen logarithmic endurance law extended to ITRA effort-distance + ultra night decay."""
    r_30, r_50, r_100 = _trail_readiness(weekly_climb, longest_itra_eq_km, mtn_endur)
    t_30_anchor = solve_daniels_race_seconds(trail_vdot, 30000.0) * tech_factor * (1.00 + max(0.0, 1.0 - r_30) * 0.11)
    v_30 = 30000.0 / t_30_anchor
    # Logarithmic decay fitted to mountain ultra readiness (r_50/r_100 control ultra resilience)
    gamma_t = clamp(0.080 + max(0.0, 1.0 - r_50) * 0.020, 0.075, 0.102)
    denom = max(0.40, 1.0 - gamma_t * math.log(max(1.1, t_30_anchor / 360.0)))
    v_c = v_30 / denom

    t_45 = solve_emig_peltonen_seconds(v_c, gamma_t, 45000.0)
    t_75 = solve_emig_peltonen_seconds(v_c, gamma_t, 75000.0)
    # Above ~100 km-eq, overnight sleep deprivation & cumulative eccentric damage add extra ultra penalty
    t_150 = solve_emig_peltonen_seconds(v_c, gamma_t, 150000.0) * (1.085 + max(0.0, 1.0 - r_100) * 0.14)
    return {"20k": t_30_anchor, "30k": t_45, "50k": t_75, "100k": t_150}


def predict_trail_runalyze_climb(
    trail_vdot: float,
    tech_factor: float,
    *,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    mtn_endur: float = 65.0,
) -> dict[str, float]:
    """v2.2: Runalyze-style Climb Shape (2/3 weekly climb + 1/3 longest ITRA) driving continuous Riegel exponent."""
    if weekly_climb is not None and weekly_climb > 0:
        c_vol = clamp(weekly_climb / 2000.0, 0.20, 1.05)
        c_long = (
            clamp(longest_itra_eq_km / 65.0, 0.25, 1.05)
            if longest_itra_eq_km is not None and longest_itra_eq_km > 0
            else c_vol
        )
        climb_shape = clamp((2.0 / 3.0) * c_vol + (1.0 / 3.0) * c_long, 0.22, 1.05)
    else:
        climb_shape = clamp(0.30 + (mtn_endur / 100.0) * 0.70, 0.30, 1.02)

    t_30 = solve_daniels_race_seconds(trail_vdot, 30000.0) * tech_factor * (1.00 + max(0.0, 1.0 - climb_shape) * 0.10)
    deficit = max(0.0, 1.0 - climb_shape)
    exp_mid = 1.135 + deficit * 0.065
    exp_ultra = 1.195 + deficit * 0.085
    return {
        "20k": t_30,
        "30k": t_30 * ((45.0 / 30.0) ** (exp_mid - 0.015)),
        "50k": t_30 * ((75.0 / 30.0) ** exp_mid),
        "100k": t_30 * ((150.0 / 30.0) ** exp_ultra),
    }


def predict_trail_trap_piecewise(
    trail_vdot: float,
    tech_factor: float,
    *,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    mtn_endur: float = 65.0,
) -> dict[str, float]:
    """v2.3: TRAP / ITRA piecewise two-regime ultra curve (gentle <= 75 km-eq, steeper > 75 km-eq)."""
    r_30, r_50, r_100 = _trail_readiness(weekly_climb, longest_itra_eq_km, mtn_endur)
    t_30 = solve_daniels_race_seconds(trail_vdot, 30000.0) * tech_factor * (1.00 + max(0.0, 1.0 - r_30) * 0.11)
    # Regime 1 (sub-ultra / daytime 30 -> 75 km-eq): empirical exponent ~1.13
    t_45 = t_30 * ((45.0 / 30.0) ** (1.145 + max(0.0, 1.0 - r_30) * 0.04))
    t_75 = t_30 * ((75.0 / 30.0) ** (1.125 + max(0.0, 1.0 - r_50) * 0.06))
    # Regime 2 (ultra 75 -> 150 km-eq): empirical TRAP step ratio ~1.22x pace slowdown -> exponent ~1.29
    t_150 = t_75 * ((150.0 / 75.0) ** (1.285 + max(0.0, 1.0 - r_100) * 0.08))
    return {"20k": t_30, "30k": t_45, "50k": t_75, "100k": t_150}


def predict_trail_ensemble(
    trail_vdot: float,
    tech_factor: float,
    *,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    mtn_endur: float = 65.0,
) -> dict[str, float]:
    """v2.4: Trail Ensemble (TRAP Piecewise 50% + Emig-ITRA 30% + Runalyze Climb 20%)."""
    p_trap = predict_trail_trap_piecewise(
        trail_vdot, tech_factor, weekly_climb=weekly_climb, longest_itra_eq_km=longest_itra_eq_km, mtn_endur=mtn_endur
    )
    p_emig = predict_trail_emig_itra(
        trail_vdot, tech_factor, weekly_climb=weekly_climb, longest_itra_eq_km=longest_itra_eq_km, mtn_endur=mtn_endur
    )
    p_run = predict_trail_runalyze_climb(
        trail_vdot, tech_factor, weekly_climb=weekly_climb, longest_itra_eq_km=longest_itra_eq_km, mtn_endur=mtn_endur
    )
    return {
        k: 0.50 * p_trap[k] + 0.30 * p_emig[k] + 0.20 * p_run[k]
        for k in ("20k", "30k", "50k", "100k")
    }


def predict_trail_hybrid_v24_plus(
    trail_vdot: float,
    tech_factor: float,
    *,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    mtn_endur: float = 65.0,
) -> dict[str, float]:
    """v2.4+: Hybrid Optimal Trail Engine (55% TRAP Two-Regime Piecewise + 45% Emig-ITRA).

    Combines TRAP's daytime-vs-overnight regime split (strongest 20K-50K accuracy) with
    Emig-ITRA's duration-dependent logarithmic ultra curve (lowest 50K->100K bias).
    """
    p_trap = predict_trail_trap_piecewise(
        trail_vdot, tech_factor, weekly_climb=weekly_climb, longest_itra_eq_km=longest_itra_eq_km, mtn_endur=mtn_endur
    )
    p_emig = predict_trail_emig_itra(
        trail_vdot, tech_factor, weekly_climb=weekly_climb, longest_itra_eq_km=longest_itra_eq_km, mtn_endur=mtn_endur
    )
    return {
        k: 0.55 * p_trap[k] + 0.45 * p_emig[k]
        for k in ("20k", "30k", "50k", "100k")
    }


# ---------------------------------------------------------------------------
# ITRA Performance Index (PI, 0-1000) & Race Category Points (0-6)
# Three selectable reference models:
#   - wr_v2 (default): World Athletics + IAU flat World Record curve scaled by
#     ITRA's ~0.92 theoretical human ceiling, with asymmetric descent weighting
#     (0.85*D+ + 0.15*D-) when elevation loss is available (exact loop equivalence).
#   - course_refit_v1: Empirical power-law fitted on CTRA China course catalog +
#     7 official scored editions (preserved for A/B comparison & refit_itra.py).
#   - legacy: Original v1 Daniels VDOT=85.0 + UTMB Best-5 ultra knots + steepness
#     compensation (preserved for historical comparison only; overestimates ~+50..90).
# ---------------------------------------------------------------------------

DEFAULT_ITRA_SCORE_MODEL = "wr_v2"

# Official World Athletics & IAU flat World Record knots: (distance_km, pace_s_per_km)
# 5K (12:35), 10K (26:11), HM (57:30), FM (2:00:35), 50K (2:38:43),
# 100K (6:05:35), 100mi (10:51:39), 24h (319.614 km).
ITRA_WR_KNOTS: tuple[tuple[float, float], ...] = (
    (5.0, 755.0 / 5.0),
    (10.0, 1571.0 / 10.0),
    (21.0975, 3450.0 / 21.0975),
    (42.195, 7235.0 / 42.195),
    (50.0, 9523.0 / 50.0),
    (100.0, 21935.0 / 100.0),
    (160.9344, 39099.0 / 160.9344),
    (319.614, 86400.0 / 319.614),
)
ITRA_WR_CEILING_FACTOR = 0.92  # ITRA 1000-pt theoretical human ceiling (~8% faster than flat WRs)
ITRA_WR_GAIN_WEIGHT = 0.85
ITRA_WR_LOSS_WEIGHT = 0.15
ITRA_SINGLE_UNCERTAINTY_RATIO = 0.08  # Blind ±8% interval covering ITRA post-race K_c & GPS-vs-GPX variance
ITRA_SINGLE_UNCERTAINTY_MIN_PTS = 25

# Legacy v1 log-linear ultra pace knots (s / effective-km) above marathon (42.195 km, VDOT=85.0)
ITRA_ULTRA_KNOTS: tuple[tuple[float, float], ...] = (
    (75.0, 192.0),
    (115.0, 208.0),
    (175.0, 238.0),
    (240.0, 255.0),
    (270.0, 263.0),
)
ITRA_EXCESS_STEEP_THRESHOLD = 35.0  # m/km climb density
ITRA_EXCESS_STEEP_SLOPE = 0.0022
ITRA_EXCESS_STEEP_CAP = 0.16
ITRA_RANK_WEIGHTS: tuple[float, ...] = (5.0, 4.0, 3.0, 2.0, 1.0)


def itra_km_effort(distance_km: float, elev_gain_m: float = 0.0) -> float:
    """Official ITRA race km-effort = distance(km) + elevation_gain(m) / 100."""
    return max(0.0, float(distance_km)) + max(0.0, float(elev_gain_m)) / 100.0


def itra_category_and_points(km_effort: float) -> tuple[str, int]:
    """Official ITRA distance category (XXS-XXL) and points (0-6)."""
    e = max(0.0, float(km_effort))
    if e < 25.0:
        return "XXS", 0
    if e < 45.0:
        return "XS", 1
    if e < 75.0:
        return "S", 2
    if e < 115.0:
        return "M", 3
    if e < 155.0:
        return "L", 4
    if e < 210.0:
        return "XL", 5
    return "XXL", 6


def itra_tier_label_zh(score: float) -> str:
    """Map 0-1000 ITRA Performance Index to concise Chinese skill tier."""
    s = float(score)
    if s >= 900:
        return "世界级精英"
    if s >= 800:
        return "精英级"
    if s >= 700:
        return "地区前列"
    if s >= 600:
        return "进阶高手"
    if s >= 500:
        return "扎实中坚"
    if s >= 400:
        return "大众完赛"
    return "越野入门"


def itra_wr_flat_seconds(effort_km: float) -> float:
    """Log-log pace interpolation across official World Athletics & IAU flat World Records."""
    e = max(1.0, float(effort_km))
    if e <= ITRA_WR_KNOTS[0][0]:
        (e0, p0), (e1, p1) = ITRA_WR_KNOTS[0], ITRA_WR_KNOTS[1]
        slope = math.log(p1 / p0) / math.log(e1 / e0)
        return e * p0 * ((e / e0) ** slope)
    if e >= ITRA_WR_KNOTS[-1][0]:
        (e0, p0), (e1, p1) = ITRA_WR_KNOTS[-2], ITRA_WR_KNOTS[-1]
        slope = math.log(p1 / p0) / math.log(e1 / e0)
        return e * p1 * ((e / e1) ** slope)
    for (e0, p0), (e1, p1) in itertools.pairwise(ITRA_WR_KNOTS):
        if e <= e1:
            t = math.log(e / e0) / math.log(e1 / e0)
            return e * math.exp(math.log(p0) + t * (math.log(p1) - math.log(p0)))
    return e * ITRA_WR_KNOTS[-1][1]


def itra_wr_reference_seconds(
    distance_km: float,
    elev_gain_m: float = 0.0,
    elev_loss_m: float | None = None,
) -> float:
    """World-Record-anchored ITRA 1000-point benchmark time T_1000(d, D+, D-) in seconds.

    Uses ITRA's theoretical human ceiling (~0.92 * WR_flat) over official km-effort.
    When descent D- is observed (e.g., wearable FIT), applies asymmetric vertical weighting
    (0.85 * D+ + 0.15 * D-) which is identical to D+ on loops while correcting pure uphills/VKs.
    """
    d_km = max(0.0, float(distance_km))
    gain_m = max(0.0, float(elev_gain_m))
    if elev_loss_m is not None and float(elev_loss_m) >= 0.0:
        eff_vert = ITRA_WR_GAIN_WEIGHT * gain_m + ITRA_WR_LOSS_WEIGHT * float(elev_loss_m)
    else:
        eff_vert = gain_m
    eq = max(1.0, d_km + eff_vert / 100.0)
    return ITRA_WR_CEILING_FACTOR * itra_wr_flat_seconds(eq)


def itra_effective_effort(distance_km: float, elev_gain_m: float = 0.0) -> float:
    """Legacy v1 effort distance with empirical steepness compensation above 35 m/km."""
    d_km = max(0.0, float(distance_km))
    gain_m = max(0.0, float(elev_gain_m))
    eq = d_km + gain_m / 100.0
    if d_km <= 0.0:
        return eq
    dens = gain_m / d_km
    extra = clamp((dens - ITRA_EXCESS_STEEP_THRESHOLD) * ITRA_EXCESS_STEEP_SLOPE, 0.0, ITRA_EXCESS_STEEP_CAP)
    return eq * (1.0 + extra)


def itra_reference_time_seconds(distance_km: float, elev_gain_m: float = 0.0) -> float:
    """Legacy v1 1000-point benchmark finish time T_1000(d, D+) in seconds."""
    e = max(5.0, itra_effective_effort(distance_km, elev_gain_m))
    if e <= 42.195:
        return solve_daniels_race_seconds(85.0, e * 1000.0)
    p_fm = solve_daniels_race_seconds(85.0, 42195.0) / 42.195
    pts: tuple[tuple[float, float], ...] = ((42.195, p_fm), *ITRA_ULTRA_KNOTS)
    if e >= pts[-1][0]:
        (e0, p0), (e1, p1) = pts[-2], pts[-1]
        slope = clamp(math.log(p1 / p0) / math.log(e1 / e0), 0.05, 0.30)
        return e * p1 * ((e / e1) ** slope)
    for (e0, p0), (e1, p1) in itertools.pairwise(pts):
        if e <= e1:
            t = math.log(e / e0) / math.log(e1 / e0)
            return e * math.exp(math.log(p0) + t * (math.log(p1) - math.log(p0)))
    return e * pts[-1][1]


# Reproduced by benchmarks/refit_itra.py. Natural logs, time in seconds, distance in km.
ITRA_REFIT_COEFFICIENTS = (8.31846874688514, 1.2270834181433792, 1.464397371025945)


def itra_refit_reference_seconds(distance_km: float, ascent_m: float, coefficients=ITRA_REFIT_COEFFICIENTS) -> float:
    intercept, distance_power, climbing_power = coefficients
    return math.exp(
        intercept
        + distance_power * math.log(distance_km / 30.0)
        + climbing_power * math.log1p(ascent_m / (100.0 * distance_km))
    )


def _resolve_itra_reference_seconds(
    distance_km: float,
    elev_gain_m: float = 0.0,
    *,
    elev_loss_m: float | None = None,
    score_model: str = DEFAULT_ITRA_SCORE_MODEL,
) -> tuple[float, str]:
    d_km = max(0.0, float(distance_km))
    gain_m = max(0.0, float(elev_gain_m))
    if score_model == "course_refit_v1":
        if 5.0 <= d_km <= 180.0 and gain_m <= min(15000.0, d_km * 250.0):
            return itra_refit_reference_seconds(d_km, gain_m), "course_refit_v1"
        return itra_reference_time_seconds(d_km, gain_m), "legacy"
    if score_model == "legacy":
        return itra_reference_time_seconds(d_km, gain_m), "legacy"
    return itra_wr_reference_seconds(d_km, gain_m, elev_loss_m), "wr_v2"


def itra_score_from_time(
    distance_km: float,
    elev_gain_m: float,
    duration_s: float,
    *,
    elev_loss_m: float | None = None,
    score_model: str = DEFAULT_ITRA_SCORE_MODEL,
) -> int:
    """Compute estimated 0-1000 ITRA Performance Index from finish time (alpha = 1.0)."""
    dur = max(1.0, float(duration_s))
    ref_s, _ = _resolve_itra_reference_seconds(
        distance_km, elev_gain_m, elev_loss_m=elev_loss_m, score_model=score_model
    )
    return round(clamp(1000.0 * (ref_s / dur), 50.0, 1000.0))


def select_itra_duration_basis(
    moving_duration_s: float,
    elapsed_duration_s: float | None = None,
    *,
    is_race: bool = False,
) -> tuple[float, str]:
    """Select race-faithful elapsed duration unless non-race training paused > 15%."""
    moving = max(0.0, float(moving_duration_s or 0.0))
    elapsed = float(elapsed_duration_s) if elapsed_duration_s and elapsed_duration_s > 0 else None
    if elapsed is None or elapsed < moving:
        return moving, "moving"
    if is_race:
        return elapsed, "elapsed"
    pause_ratio = (elapsed - moving) / elapsed
    if pause_ratio <= 0.15:
        return elapsed, "elapsed"
    return moving, "moving"


def predict_single_itra_score(
    distance_m: float,
    elev_gain_m: float,
    moving_duration_s: float,
    *,
    elev_loss_m: float | None = None,
    elapsed_duration_s: float | None = None,
    is_race: bool = False,
    hrr_pct: float | None = None,
    score_model: str = DEFAULT_ITRA_SCORE_MODEL,
) -> dict | None:
    """Estimate a single-run ITRA race score (realized + blind range + optional HRR potential)."""
    dist_km = max(0.0, float(distance_m or 0.0)) / 1000.0
    elev_m = max(0.0, float(elev_gain_m or 0.0))
    km_eff = itra_km_effort(dist_km, elev_m)
    if dist_km < 5.0 or km_eff < 8.0 or moving_duration_s <= 0:
        return None
    eff_dur, basis = select_itra_duration_basis(
        moving_duration_s,
        elapsed_duration_s,
        is_race=is_race,
    )
    if eff_dur <= 0:
        return None
    ref_s, method = _resolve_itra_reference_seconds(
        dist_km, elev_m, elev_loss_m=elev_loss_m, score_model=score_model
    )
    realized = round(clamp(1000.0 * (ref_s / eff_dur), 50.0, 1000.0))
    half_w = max(ITRA_SINGLE_UNCERTAINTY_MIN_PTS, round(realized * ITRA_SINGLE_UNCERTAINTY_RATIO))
    range_low = int(max(50, realized - half_w))
    range_high = int(min(1000, realized + half_w))
    category, points = itra_category_and_points(km_eff)

    potential: int | None = None
    if not is_race and hrr_pct is not None and 45.0 <= float(hrr_pct) < 82.0:
        # Target sustainable %HRR drops logarithmically with event duration (1h~91%, 3h~85%, 8h~80%)
        target_hrr = clamp(91.0 - 5.2 * math.log(max(1.0, eff_dur / 3600.0)), 74.0, 93.0)
        effort_ratio = clamp(float(hrr_pct) / target_hrr, 0.72, 1.0)
        scale = clamp((1.0 / effort_ratio) ** 0.85, 1.0, 1.32)
        cand = round(clamp(realized * scale, 50.0, 1000.0))
        if cand >= realized + 15:
            potential = cand

    return {
        "estimate_method": method,
        "realized_score": realized,
        "range_low": range_low,
        "range_high": range_high,
        "potential_score": potential,
        "km_effort": round(km_eff, 1),
        "category": category,
        "itra_points": points,
        "duration_basis": basis,
    }


def _itra_recency_weight(days_ago: int) -> float:
    if days_ago <= 365:
        return 1.00
    if days_ago <= 730:
        return 0.85
    return 0.70


def predict_overall_itra_index(
    trail_mid_seconds: dict[str, float],
    *,
    trail_history_36m: list[dict] | None = None,
    as_of_date: str | None = None,
    longest_itra_eq_km_6w: float | None = None,
    score_model: str = DEFAULT_ITRA_SCORE_MODEL,
) -> dict:
    """Compute overall estimated ITRA PI by fusing v2.4+ model curves with 36m best-5 history."""
    bracket_specs = (
        ("20k", 20.0, 1000.0),
        ("30k", 30.0, 1500.0),
        ("50k", 50.0, 2500.0),
        ("100k", 100.0, 5000.0),
    )
    resolved_method = score_model if score_model in {"wr_v2", "course_refit_v1", "legacy"} else DEFAULT_ITRA_SCORE_MODEL
    category_scores = {
        key: itra_score_from_time(
            d_km, gain_m, float(trail_mid_seconds[key]), elev_loss_m=gain_m, score_model=resolved_method
        )
        for key, d_km, gain_m in bracket_specs
        if trail_mid_seconds.get(key)
    }

    eq_ref = float(longest_itra_eq_km_6w or 0.0)
    if eq_ref >= 100.0:
        weights = {"20k": 0.15, "30k": 0.25, "50k": 0.35, "100k": 0.25}
    elif eq_ref >= 55.0:
        weights = {"20k": 0.25, "30k": 0.30, "50k": 0.35, "100k": 0.10}
    elif eq_ref >= 32.0:
        weights = {"20k": 0.35, "30k": 0.35, "50k": 0.25, "100k": 0.05}
    else:
        weights = {"20k": 0.45, "30k": 0.30, "50k": 0.20, "100k": 0.05}

    w_sum = sum(weights[k] for k in category_scores) or 1.0
    model_score = round(clamp(sum(category_scores[k] * weights[k] for k in category_scores) / w_sum, 50.0, 1000.0))

    ref_day: date | None = None
    if as_of_date:
        try:
            ref_day = date.fromisoformat(as_of_date[:10])
        except ValueError:
            ref_day = None

    scored_hist: list[tuple[float, int, float]] = []  # (weighted_rank_key, raw_score, recency_w)
    qual_count = 0
    for rec in trail_history_36m or []:
        dist_m = float(rec.get("distance_m") or 0.0)
        elev_m = float(rec.get("elevation_gain_m") or 0.0)
        loss_m = rec.get("elevation_loss_m")
        mov_s = float(rec.get("moving_duration_s") or rec.get("duration_s") or 0.0)
        elap_s = rec.get("elapsed_duration_s")
        dist_km = dist_m / 1000.0
        km_eff = itra_km_effort(dist_km, elev_m)
        if dist_km < 5.0 or km_eff < 15.0 or mov_s <= 0:
            continue
        days_ago = 0
        rec_date = rec.get("date")
        if ref_day and rec_date:
            try:
                days_ago = (ref_day - date.fromisoformat(str(rec_date)[:10])).days
            except ValueError:
                days_ago = 0
            if days_ago > 1095 or days_ago < 0:
                continue
        is_race = bool(rec.get("is_race")) or rec.get("run_type") == "trail_race"
        is_long = rec.get("run_type") == "long_trail"
        hrr = rec.get("hr_reserve_pct")
        eff_dur, _ = select_itra_duration_basis(mov_s, elap_s, is_race=is_race)
        if eff_dur <= 0:
            continue
        sc = itra_score_from_time(
            dist_km,
            elev_m,
            eff_dur,
            elev_loss_m=float(loss_m) if loss_m is not None else None,
            score_model=resolved_method,
        )
        rec_w = _itra_recency_weight(days_ago)
        scored_hist.append((sc * rec_w, sc, rec_w))
        if km_eff >= 18.0 and (
            is_race
            or is_long
            or (hrr is not None and float(hrr) >= 74.0)
            or (hrr is None and eff_dur >= 5400.0)
        ):
            qual_count += 1

    history_best5: int | None = None
    if scored_hist:
        scored_hist.sort(key=lambda t: t[0], reverse=True)
        top5 = scored_hist[:5]
        num = sum(sc * rec_w * ITRA_RANK_WEIGHTS[i] for i, (_, sc, rec_w) in enumerate(top5))
        den = sum(rec_w * ITRA_RANK_WEIGHTS[i] for i, (_, _, rec_w) in enumerate(top5))
        if den > 0:
            history_best5 = round(clamp(num / den, 50.0, 1000.0))

    if history_best5 is None or qual_count == 0:
        final_score = model_score
        half_w = 45
        source = "model_only"
    elif qual_count < 5:
        w_hist = min(0.70, 0.20 + 0.12 * qual_count)
        blended = w_hist * history_best5 + (1.0 - w_hist) * model_score
        if history_best5 > model_score:
            blended = max(blended, 0.85 * history_best5 + 0.15 * model_score)
        final_score = round(clamp(blended, 50.0, 1000.0))
        half_w = round(42 - 3 * qual_count)
        source = "hybrid"
    else:
        blended = 0.70 * history_best5 + 0.30 * model_score
        if history_best5 > model_score:
            blended = max(blended, 0.85 * history_best5 + 0.15 * model_score)
        final_score = round(clamp(blended, 50.0, 1000.0))
        half_w = 25
        source = "race_anchored"

    return {
        "estimate_method": resolved_method,
        "score": final_score,
        "range_low": int(max(50, final_score - half_w)),
        "range_high": int(min(1000, final_score + half_w)),
        "tier_label_zh": itra_tier_label_zh(final_score),
        "model_score": model_score,
        "history_best5_score": history_best5,
        "sample_count_36m": len(scored_hist),
        "source": source,
        "category_scores": category_scores,
    }


# ---------------------------------------------------------------------------
# Continuous Custom-Goal Predictors (Exact at Standard Anchors)
# ---------------------------------------------------------------------------


def _interp_log_x(x: float, knots: tuple[tuple[float, float], ...]) -> float:
    """Piecewise-linear interpolation of y in log(x) space across sorted positive knots."""
    val = max(1e-6, float(x))
    if val <= knots[0][0]:
        return knots[0][1]
    if val >= knots[-1][0]:
        return knots[-1][1]
    for (x0, y0), (x1, y1) in itertools.pairwise(knots):
        if val <= x1:
            t = math.log(val / x0) / math.log(x1 / x0)
            return y0 + t * (y1 - y0)
    return knots[-1][1]


def predict_road_custom_seconds(
    base_vdot: float,
    distance_km: float,
    *,
    elevation_m: float = 0.0,
    weekly_km: float | None = None,
    longest_km: float | None = None,
    endurance_score: float = 65.0,
    cs_vdot: float | None = None,
) -> dict[str, float]:
    """Predict finish time (seconds) for an arbitrary road distance (1..320 km).

    Matches `predict_road_hybrid_v24_plus` exactly at 5K / 10K / HM / FM anchors,
    interpolates fatigue ratios smoothly via Daniels curvature for intermediate distances,
    and extends smoothly into road ultras (> 42.195 km) and hilly road courses.
    """
    d_km = clamp(float(distance_km), 1.0, 320.0)
    elev = max(0.0, float(elevation_m or 0.0))
    eff_vdot = clamp(0.75 * base_vdot + 0.25 * cs_vdot, 18.0, 84.0) if cs_vdot is not None else clamp(base_vdot, 18.0, 84.0)

    anchors = predict_road_hybrid_v24_plus(
        base_vdot,
        weekly_km=weekly_km,
        longest_km=longest_km,
        endurance_score=endurance_score,
        cs_vdot=cs_vdot,
    )
    anchor_dists = (
        (5.0, anchors["5k"]),
        (10.0, anchors["10k"]),
        (21.0975, anchors["half_marathon"]),
        (42.195, anchors["marathon"]),
    )
    mult_knots = tuple(
        (dk, t_sec / max(1.0, solve_daniels_race_seconds(eff_vdot, dk * 1000.0)))
        for dk, t_sec in anchor_dists
    )

    _, fm_r = _road_readiness(weekly_km, longest_km, endurance_score)
    if d_km <= 42.195:
        mult = _interp_log_x(d_km, mult_knots)
        mid_s = solve_daniels_race_seconds(eff_vdot, d_km * 1000.0) * mult
    else:
        exp_ultra = 1.105 + max(0.0, 1.0 - fm_r) * 0.075
        mid_s = anchors["marathon"] * ((d_km / 42.195) ** exp_ultra)

    # Paved-road hill cost: ~0.70 km flat effort per +100 m climb on rolling/hilly road courses
    if elev >= 50.0:
        climb_density = elev / d_km
        if climb_density >= 5.0:
            mid_s *= 1.0 + clamp(0.70 * (elev / 100.0) / d_km, 0.0, 0.35)

    half_band_base = _interp_log_x(
        d_km,
        ((5.0, 0.024), (10.0, 0.030), (21.0975, 0.042), (42.195, 0.055), (100.0, 0.085)),
    )

    # Distance-specific training volume & long-run targets for readiness diagnosis
    target_weekly_km = _interp_log_x(
        d_km,
        ((5.0, 22.0), (10.0, 30.0), (21.0975, 45.0), (42.195, 70.0), (100.0, 100.0)),
    )
    target_longest_km = _interp_log_x(
        d_km,
        ((5.0, 8.0), (10.0, 12.0), (21.0975, 20.0), (42.195, 30.0), (100.0, 45.0)),
    )
    if weekly_km is not None and longest_km is not None and (weekly_km > 0 or longest_km > 0):
        readiness = clamp(
            0.55 * clamp(weekly_km / target_weekly_km, 0.15, 1.05)
            + 0.45 * clamp(longest_km / target_longest_km, 0.15, 1.05),
            0.15,
            1.0,
        )
    elif weekly_km is not None and weekly_km > 0:
        readiness = clamp(weekly_km / target_weekly_km, 0.15, 1.0)
    else:
        readiness = clamp(0.30 + (endurance_score / 100.0) * 0.68, 0.25, 1.0)

    return {
        "mid_s": mid_s,
        "half_band_base": half_band_base,
        "readiness_ratio": readiness,
        "target_weekly_km": round(target_weekly_km, 1),
        "target_longest_km": round(target_longest_km, 1),
    }


def predict_trail_custom_seconds(
    trail_vdot: float,
    tech_factor: float,
    distance_km: float,
    elevation_m: float = 0.0,
    *,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
    mtn_endur: float = 65.0,
) -> dict[str, float]:
    """Predict finish time (seconds) for an arbitrary trail race (distance_km + elevation_m).

    Matches `predict_trail_hybrid_v24_plus` exactly at the four ITRA standard brackets
    (20K/+1k, 30K/+1.5k, 50K/+2.5k, 100K/+5k), interpolates effort-pace continuously across
    arbitrary km-effort, and applies a bounded climb-density adjustment relative to 50 m/km.
    """
    d_km = clamp(float(distance_km), 1.0, 350.0)
    elev = max(0.0, float(elevation_m or 0.0))
    km_eff = max(1.0, itra_km_effort(d_km, elev))

    anchors = predict_trail_hybrid_v24_plus(
        trail_vdot,
        tech_factor,
        weekly_climb=weekly_climb,
        longest_itra_eq_km=longest_itra_eq_km,
        mtn_endur=mtn_endur,
    )
    eff_knots = (
        (30.0, anchors["20k"] / 30.0),
        (45.0, anchors["30k"] / 45.0),
        (75.0, anchors["50k"] / 75.0),
        (150.0, anchors["100k"] / 150.0),
    )

    if km_eff < 30.0:
        t_dan_e = solve_daniels_race_seconds(trail_vdot, km_eff * 1000.0)
        t_dan_30 = max(1.0, solve_daniels_race_seconds(trail_vdot, 30000.0))
        mid_s = anchors["20k"] * (t_dan_e / t_dan_30)
    elif km_eff <= 150.0:
        log_pace = _interp_log_x(
            km_eff,
            tuple((ek, math.log(max(1.0, pk))) for ek, pk in eff_knots),
        )
        mid_s = km_eff * math.exp(log_pace)
    else:
        # Continue Regime-2 ultra slope smoothly above 150 km-eq
        p_75, p_150 = eff_knots[2][1], eff_knots[3][1]
        slope = clamp(math.log(p_150 / max(1.0, p_75)) / math.log(150.0 / 75.0), 0.22, 0.34)
        mid_s = anchors["100k"] * ((km_eff / 150.0) ** (1.0 + slope))

    # Steepness adjustment relative to standard 50 m/km trail bracket (exact 1.0 at 50 m/km)
    climb_density = elev / d_km
    steep_mult = clamp(1.0 + (climb_density - 50.0) * 0.0012, 0.94, 1.08)
    mid_s *= steep_mult

    half_band = _interp_log_x(
        km_eff,
        ((15.0, 0.075), (30.0, 0.085), (45.0, 0.095), (75.0, 0.110), (150.0, 0.130), (260.0, 0.145)),
    )

    target_weekly_climb = clamp(km_eff * 18.0, 400.0, 3200.0)
    target_longest_eq = clamp(km_eff * 0.58, 15.0, 95.0)
    if weekly_climb is not None and longest_itra_eq_km is not None and (weekly_climb > 0 or longest_itra_eq_km > 0):
        readiness = clamp(
            0.50 * clamp(weekly_climb / target_weekly_climb, 0.15, 1.05)
            + 0.50 * clamp(longest_itra_eq_km / target_longest_eq, 0.15, 1.05),
            0.15,
            1.0,
        )
    else:
        readiness = clamp(0.28 + (mtn_endur / 100.0) * 0.68, 0.22, 1.0)

    return {
        "mid_s": mid_s,
        "half_band": half_band,
        "km_effort": round(km_eff, 1),
        "readiness_ratio": readiness,
        "target_weekly_climb": round(target_weekly_climb, 0),
        "target_longest_eq": round(target_longest_eq, 1),
    }
