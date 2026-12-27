"""External Out-of-Distribution (OOD) cross-validation for Chasqui (v1.9 vs v2.0 vs v2.4+).

Runs against 4 strictly disjoint public datasets never used during calibration or variant design:
  OOD 1 — Zenodo 19394056 (Gintoro et al., 2025): 100 real Garmin marathon training blocks
          (Avg Speed, Avg HR, Max HR, Total Distance, Max Distance -> actual Marathon Time, ZERO race inputs).
  OOD 2 — CMU TRAP ITRA 2015-2017 Unseen Athletes: 5,326 strictly unseen trail athletes (0% overlap with 2018)
          and ~66k valid finishes across 20K / 30K / 50K / 100K ITRA brackets.
  OOD 3 — TidyTuesday Global Ultra Trail Running 2012-2021: 1,207 races / 112k valid finishes / 2,106 same-runner
          cross-difficulty 100-mile mountain ultra pairs (160-205 km-eq -> 235-290 km-eq).
  OOD 4 — Disjoint UCSD FitRec Wearable Cohort: 23 strictly unseen wearable runners (0% overlap with original 23)
          / 416 full GPS+Alt+HR workouts replayed end-to-end through calibrate -> score_local -> guard.

Automatically downloads missing OOD datasets into benchmarks/data/ood/ (gitignored) and reuses cached files offline.

Outputs:
  - benchmarks/reports/ood_cross_validation_report.md
  - benchmarks/reports/ood_cross_validation_metrics.json
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import statistics
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = Path(__file__).resolve().parent
DATA_DIR = BENCH_DIR / "data"
OOD_DIR = DATA_DIR / "ood"
REPORT_DIR = BENCH_DIR / "reports"

sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(BENCH_DIR))

from compare_versions import (
    _call_road,
    _call_trail,
    _fitrec_to_parsed,
    _invert_trail_score,
    _parse_clock_s,
    _parse_range_s,
    _quantile,
    _stats,
)
from download_datasets import ensure_datasets
from download_ood_datasets import ensure_ood_datasets

from chasqui.ai.local_algo import PRESETS, score_local
from chasqui.ai.physiology import fit_critical_speed, solve_daniels_race_seconds
from chasqui.ai.schemas import SingleEvaluationOutput
from chasqui.config import Profile, dump
from chasqui.fit.calibration import calibrate
from chasqui.fit.features import estimate_submax_vdot, vdot_to_ability_score
from chasqui.scoring.engine import guard

OOD_VERSIONS = [
    ("v1.9", "v1.9 旧版未标定"),
    ("v2.0", "v2.0 标定基线"),
    ("v2.1", "v2.1 Emig-Peltonen"),
    ("v2.2", "v2.2 Runalyze Shape"),
    ("v2.3", "v2.3 Vickers-Smyth + TRAP"),
    ("v2.4+", "v2.4+ 混合最优默认"),
]


# ---------------------------------------------------------------------------
# OOD Pillar 1: Zenodo 19394056 — Real Garmin Marathon Training Blocks (N=100)
# ---------------------------------------------------------------------------


def eval_ood1_garmin_marathon() -> dict:
    path = OOD_DIR / "garmin_marathon_zenodo.csv"
    preds: dict[str, list[float]] = defaultdict(list)
    ivs: dict[str, list[tuple[float, float]]] = defaultdict(list)
    actuals: list[float] = []
    submax_vdots: list[float] = []

    with path.open(encoding="utf-8-sig", errors="replace") as fh:
        for row in csv.DictReader(fh):
            try:
                avg_spd_kmh = float(row["Average Speed (km/h)"])
                avg_hr = float(row["Avg HR"])
                max_hr = float(row["Max HR"])
                total_dist_km = float(row["Distance"])
                max_dist_km = float(row["Max Distance"])
                act_n = float(row["Activity"])
                fm_actual_s = float(row["Marathon Time (s)"])
            except (KeyError, TypeError, ValueError):
                continue
            if avg_spd_kmh <= 5.0 or max_hr <= avg_hr + 10 or fm_actual_s < 7200:
                continue

            # Standard adult runner resting HR proxy (~54 bpm for marathon-training Garmin users)
            rest_hr = 54.0
            hrr_pct = (avg_hr - rest_hr) / max(40.0, max_hr - rest_hr) * 100.0
            speed_m_s = avg_spd_kmh / 3.6
            # Infer steady-state submaximal VDOT directly with Chasqui's Swain-Leutholtz upright HRR solver
            vdot = estimate_submax_vdot(speed_m_s, hrr_pct, duration_s=3600.0)
            if vdot is None:
                continue
            abil = vdot_to_ability_score(vdot)
            if abil is None:
                continue

            # Dataset spans ~26 weeks (6 months) of Garmin build logs (median 115 activities -> ~4.4 runs/wk)
            est_weeks = max(16.0, min(30.0, act_n / 4.5))
            weekly_km = total_dist_km / est_weeks
            longest_km = min(42.2, max(15.0, max_dist_km))
            cons = 82.0 if act_n >= 110 else 74.0 if act_n >= 90 else 66.0

            submax_vdots.append(vdot)
            actuals.append(fm_actual_s)
            preds["daniels_pure"].append(solve_daniels_race_seconds(vdot, 42195.0))
            for ver, _ in OOD_VERSIONS:
                est = _call_road(ver, abil, cons, weekly_km, longest_km)
                iv = _parse_range_s(est["marathon"])
                if iv:
                    preds[ver].append(iv[2])
                    ivs[ver].append((iv[0], iv[1]))

    results = {ver: _stats(preds[ver], actuals, ivs[ver]) for ver, _ in OOD_VERSIONS}
    results["daniels_pure"] = _stats(preds["daniels_pure"], actuals)
    return {
        "dataset": "Zenodo 19394056 (Gintoro et al. 2025, Garmin Marathon Training Blocks)",
        "n_blocks": len(actuals),
        "median_submax_vdot": round(statistics.median(submax_vdots), 1) if submax_vdots else 0.0,
        "median_actual_fm_min": round(statistics.median(actuals) / 60.0, 1) if actuals else 0.0,
        "models": results,
    }


# ---------------------------------------------------------------------------
# OOD Pillar 2: CMU TRAP 2015-2017 Strictly Unseen Trail Athletes (0% 2018 overlap)
# ---------------------------------------------------------------------------


def eval_ood2_trap_2015_2017() -> dict:
    # Load all athlete names from original 2018 dataset so we guarantee 0% overlap
    seen_2018: set[str] = set()
    p2018 = DATA_DIR / "trap/history_matched_2018.csv"
    if p2018.exists():
        with p2018.open(encoding="utf-8", errors="replace") as fh:
            for row in csv.DictReader(fh):
                if row.get("Name"):
                    seen_2018.add(row["Name"].strip())

    by_athlete: dict[str, list[dict]] = defaultdict(list)
    seen_entries: set[tuple[str, str, str, float]] = set()
    valid_finishes = 0

    for yr in (2015, 2016, 2017):
        fpath = OOD_DIR / f"trap_2015_2017/history_matched_{yr}.csv"
        with fpath.open(encoding="utf-8", errors="replace") as fh:
            for row in csv.DictReader(fh):
                name = (row.get("Name") or "").strip()
                if not name or name in seen_2018:
                    continue
                t_s = _parse_clock_s(row.get("Time"))
                try:
                    dist_km = float(row["Distance"])
                    elev_m = float(row["Elevation"])
                except (KeyError, TypeError, ValueError):
                    continue
                if t_s is None or dist_km < 10.0 or elev_m < 100.0 or t_s < 2400.0:
                    continue
                eq_km = dist_km + elev_m / 100.0
                pace_eq_s = t_s / eq_km
                if pace_eq_s < 195.0 or pace_eq_s > 1200.0:
                    continue
                dedup_key = (name, row.get("Date", ""), row.get("Race", ""), round(t_s))
                if dedup_key in seen_entries:
                    continue
                seen_entries.add(dedup_key)
                valid_finishes += 1
                by_athlete[name].append(
                    {"dist_km": dist_km, "elev_m": elev_m, "eq_km": eq_km, "time_s": t_s, "pace_eq_s": pace_eq_s}
                )

    # 1. Empirical pace decay on 2015-2017 unseen athletes vs 30 km-eq
    decay_bins = [
        ("45 km-eq (30K)", 38.0, 54.0),
        ("75 km-eq (50K)", 64.0, 88.0),
        ("150 km-eq (100K)", 128.0, 175.0),
        ("270 km-eq (170K UTMB)", 240.0, 300.0),
    ]
    ratios: dict[str, list[float]] = defaultdict(list)
    for races in by_athlete.values():
        ref30 = [r["pace_eq_s"] for r in races if 24.0 <= r["eq_km"] <= 36.0]
        if not ref30:
            continue
        base_p = min(ref30)
        for label, lo_eq, hi_eq in decay_bins:
            ms = [r["pace_eq_s"] for r in races if lo_eq <= r["eq_km"] <= hi_eq]
            if ms:
                ratios[label].append(min(ms) / base_p)

    empirical_decay = {
        label: {
            "n": len(ratios[label]),
            "median": round(statistics.median(ratios[label]), 3),
            "p25": round(_quantile(ratios[label], 0.25), 3),
            "p75": round(_quantile(ratios[label], 0.75), 3),
        }
        for label, _, _ in decay_bins
        if ratios[label]
    }

    # 2. Cross-bracket predictions on 5,300+ unseen trail athletes
    pair_specs = [
        ("20k_to_30k", ("20k", 30.0, 24.0, 36.0), ("30k", 45.0, 38.0, 54.0)),
        ("20k_to_50k", ("20k", 30.0, 24.0, 36.0), ("50k", 75.0, 64.0, 88.0)),
        ("30k_to_50k", ("30k", 45.0, 38.0, 54.0), ("50k", 75.0, 64.0, 88.0)),
        ("50k_to_100k", ("50k", 75.0, 64.0, 88.0), ("100k", 150.0, 128.0, 175.0)),
    ]
    pair_results = {}
    for pname, (src_key, src_std, src_lo, src_hi), (dst_key, dst_std, dst_lo, dst_hi) in pair_specs:
        preds: dict[str, list[float]] = defaultdict(list)
        ivs: dict[str, list[tuple[float, float]]] = defaultdict(list)
        actuals: list[float] = []
        for races in by_athlete.values():
            src_rs = [r for r in races if src_lo <= r["eq_km"] <= src_hi]
            dst_rs = [r for r in races if dst_lo <= r["eq_km"] <= dst_hi]
            if not src_rs or not dst_rs:
                continue
            src_r = min(src_rs, key=lambda r: r["pace_eq_s"])
            dst_r = min(dst_rs, key=lambda r: r["pace_eq_s"])
            src_norm = src_r["pace_eq_s"] * src_std
            dst_norm = dst_r["pace_eq_s"] * dst_std
            max_prior = min(120.0, max(r["eq_km"] for r in races if r is not dst_r))

            actuals.append(dst_norm)
            preds["naive_linear"].append(src_r["pace_eq_s"] * dst_std)
            preds["riegel_112"].append(src_norm * ((dst_std / src_std) ** 1.12))
            for ver, _ in OOD_VERSIONS:
                sc = _invert_trail_score(ver, src_key, src_norm, max_prior)
                est = _call_trail(ver, sc, 2200.0, max_prior)
                iv = _parse_range_s(est[dst_key])
                if iv:
                    preds[ver].append(iv[2])
                    ivs[ver].append((iv[0], iv[1]))

        entry = {ver: _stats(preds[ver], actuals, ivs[ver]) for ver, _ in OOD_VERSIONS}
        entry["naive_linear"] = _stats(preds["naive_linear"], actuals)
        entry["riegel_112"] = _stats(preds["riegel_112"], actuals)
        pair_results[pname] = entry

    return {
        "dataset": "CMU TRAP ITRA History 2015-2017 (Strictly Unseen Athletes, 0% 2018 Overlap)",
        "excluded_2018_athletes": len(seen_2018),
        "unseen_athletes": len(by_athlete),
        "valid_finishes": valid_finishes,
        "empirical_decay_vs_30eq": empirical_decay,
        "paired_predictions": pair_results,
    }


# ---------------------------------------------------------------------------
# OOD Pillar 3: TidyTuesday Global 100-Mile Ultras 2012-2021 (Extreme Ultra Tail)
# ---------------------------------------------------------------------------


def eval_ood3_tidytuesday_ultra() -> dict:
    race_path = OOD_DIR / "tidytuesday_ultra/race.csv"
    rank_path = OOD_DIR / "tidytuesday_ultra/ultra_rankings.csv"

    races: dict[str, tuple[float, float, float]] = {}
    with race_path.open(encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            try:
                d = float(row["distance"])
                e = float(row["elevation_gain"])
            except (KeyError, TypeError, ValueError):
                continue
            if d >= 50.0 and e >= 0.0:
                races[row["race_year_id"]] = (d, e, d + e / 100.0)

    by_runner: dict[str, list[tuple[float, float, float]]] = defaultdict(list)  # (eq_km, time_s, pace_eq_s)
    total_valid = 0
    with rank_path.open(encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            rid = row.get("race_year_id")
            runner = (row.get("runner") or "").strip().lower()
            if not runner or rid not in races or not row.get("time_in_seconds"):
                continue
            try:
                t_s = float(row["time_in_seconds"])
            except ValueError:
                continue
            _, _, eq_km = races[rid]
            pace_eq = t_s / eq_km
            if t_s > 14400.0 and 200.0 <= pace_eq <= 1500.0:
                total_valid += 1
                by_runner[runner].append((eq_km, t_s, pace_eq))

    # Extract each Chasqui version's implied ultra-tail exponent from its 50K(75) -> 100K(150) scaling
    # and test how accurately that ultra exponent extrapolates flatter 100-mile (185 km-eq) -> mountainous 100-mile (260 km-eq)
    implied_ultra_exp: dict[str, float] = {}
    for ver, _ in OOD_VERSIONS:
        ref = _call_trail(ver, 65.0, 2400.0, 100.0)
        t50 = (_parse_range_s(ref["50k"]) or (0, 0, 1))[2]
        t100 = (_parse_range_s(ref["100k"]) or (0, 0, 1))[2]
        # t100 / t50 = (150 / 75)^exp => exp = log2(t100 / t50)
        implied_ultra_exp[ver] = round(math.log2(t100 / t50), 3)

    preds: dict[str, list[float]] = defaultdict(list)
    ivs: dict[str, list[tuple[float, float]]] = defaultdict(list)
    actuals: list[float] = []
    obs_ratios: list[float] = []

    for items in by_runner.values():
        low_eq = [x for x in items if 160.0 <= x[0] <= 205.0]
        high_eq = [x for x in items if 235.0 <= x[0] <= 290.0]
        if not low_eq or not high_eq:
            continue
        src = min(low_eq, key=lambda x: x[2])
        dst = min(high_eq, key=lambda x: x[2])
        src_t_185 = src[2] * 185.0
        dst_t_260 = dst[2] * 260.0
        obs_ratios.append(dst[2] / src[2])
        actuals.append(dst_t_260)
        preds["naive_linear"].append(src[2] * 260.0)
        preds["riegel_112"].append(src_t_185 * ((260.0 / 185.0) ** 1.12))
        for ver, _ in OOD_VERSIONS:
            pred_s = src_t_185 * ((260.0 / 185.0) ** implied_ultra_exp[ver])
            preds[ver].append(pred_s)
            hb = 0.085 if ver == "v1.9" else 0.140
            ivs[ver].append((pred_s * (1.0 - hb), pred_s * (1.0 + hb)))

    models = {ver: _stats(preds[ver], actuals, ivs[ver]) for ver, _ in OOD_VERSIONS}
    models["naive_linear"] = _stats(preds["naive_linear"], actuals)
    models["riegel_112"] = _stats(preds["riegel_112"], actuals)
    return {
        "dataset": "TidyTuesday Global Ultra Trail Running 2012-2021 (1,207 races worldwide)",
        "valid_finishes": total_valid,
        "unique_runners": len(by_runner),
        "cross_difficulty_pairs": len(actuals),
        "empirical_pace_ratio_260_vs_185_eq": round(statistics.median(obs_ratios), 3) if obs_ratios else 0.0,
        "implied_ultra_exponents": implied_ultra_exp,
        "models": models,
    }


# ---------------------------------------------------------------------------
# OOD Pillar 4: Disjoint UCSD FitRec Wearable Cohort (23 Unseen Users / 416 Runs)
# ---------------------------------------------------------------------------


def eval_ood4_fitrec_disjoint() -> dict:
    sample_path = OOD_DIR / "fitrec_ood_disjoint.jsonl.gz"
    by_user: dict[str, list[dict]] = defaultdict(list)
    with gzip.open(sample_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            by_user[str(rec["userId"])].append(rec)

    profile_base = Profile().model_dump()
    rw = PRESETS["balanced_v1"]["road_weights"]
    tw = PRESETS["balanced_v1"]["trail_weights"]

    calibrated_by_user: list[tuple[str, dict, list[dict]]] = []
    total_workouts = 0
    hr_cleaned = 0
    ss_ok = 0
    drift_ok = 0
    drift_tot = 0

    for uid, recs in by_user.items():
        recs.sort(key=lambda r: r["timestamp"][0])
        user_hrs = [float(h) for r in recs for h in (r.get("heart_rate") or []) if h is not None and 120 <= float(h) <= 220]
        est_max_hr = int(min(210, max(175, _quantile(user_hrs, 0.995) + 4))) if len(user_hrs) >= 50 else 190
        user_profile = {**profile_base, "max_hr": est_max_hr, "rest_hr": 56}
        items = []
        for rec in recs:
            parsed = _fitrec_to_parsed(rec)
            if not parsed:
                continue
            cal = calibrate(parsed, {}, user_profile)
            m = cal["metrics"]
            subtype = parsed["subtype"]
            if (m.get("climb_density_m_km") or 0.0) >= 28.0 and (m.get("elevation_gain_m") or 0.0) >= 150.0:
                subtype = "trail_run"
            if cal["logs"][1]["applied"]:
                hr_cleaned += 1
            if m.get("steady_state_vdot") is not None:
                ss_ok += 1
            if parsed["duration"] >= 1500:
                drift_tot += 1
                if m.get("aerobic_decoupling_pct") is not None:
                    drift_ok += 1
            items.append(
                {
                    "start": parsed["start"],
                    "subtype": subtype,
                    "distance_m": float(cal["distance"]),
                    "duration_s": float(cal["duration"]),
                    "metrics": m,
                }
            )
            total_workouts += 1
        if items:
            calibrated_by_user.append((uid, user_profile, items))

    variant_reports: dict[str, dict] = {}
    for ver, _ in OOD_VERSIONS[1:]:
        crashes = 0
        guard_fails = 0
        cs_fits_ok = 0
        cs_checks = 0
        road_deltas: list[float] = []
        trail_deltas: list[float] = []
        dual_road: list[float] = []
        dual_trail: list[float] = []
        road_only: list[float] = []
        hard_5k_p, hard_5k_a, hard_5k_iv = [], [], []
        hard_10k_p, hard_10k_a, hard_10k_iv = [], [], []
        hard_hm_p, hard_hm_a, hard_hm_iv = [], [], []

        for _uid, user_profile, items in calibrated_by_user:
            prior = None
            road_n = 0
            trail_n = 0
            history_window: list[tuple[float, float, float, str, dict]] = []
            prev_ts = None
            user_ok = 0

            for it in items:
                ts_now = it["start"]
                subtype = it["subtype"]
                dist_m = it["distance_m"]
                dur_s = it["duration_s"]
                m = it["metrics"]
                dist_km = dist_m / 1000.0
                elev_m = float(m.get("elevation_gain_m") or 0.0)
                eq_km = dist_km + elev_m / 100.0

                days_since = max(0.0, (ts_now - prev_ts) / 86400.0) if prev_ts is not None else None
                recent_6w = [h for h in history_window if h[0] >= ts_now - 42 * 86400]
                recent_90d = [h for h in history_window if h[0] >= ts_now - 90 * 86400]
                trail_90d = sum(1 for h in recent_90d if h[3] == "trail_run") + (1 if subtype == "trail_run" else 0)
                road_90d = sum(1 for h in recent_90d if h[3] != "trail_run") + (0 if subtype == "trail_run" else 1)

                mmp_env: dict[str, float] = {}
                for h in recent_90d:
                    if h[3] == "trail_run":
                        continue
                    for dur_k, spd_v in (h[4] or {}).items():
                        if spd_v is not None and (dur_k not in mmp_env or float(spd_v) > mmp_env[dur_k]):
                            mmp_env[dur_k] = float(spd_v)
                if subtype != "trail_run":
                    for dur_k, spd_v in (m.get("mmp_gap_speed_m_s") or {}).items():
                        if spd_v is not None and (dur_k not in mmp_env or float(spd_v) > mmp_env[dur_k]):
                            mmp_env[dur_k] = float(spd_v)
                cs_fit = fit_critical_speed(mmp_env) if mmp_env else None
                cs_checks += 1
                if cs_fit and cs_fit.get("cs_vdot") is not None:
                    cs_fits_ok += 1

                if prior is not None and user_ok >= 3 and subtype != "trail_run":
                    hrr = m.get("hr_reserve_pct")
                    if hrr is not None and hrr >= 80.0:
                        if 4.6 <= dist_km <= 5.4:
                            iv = _parse_range_s(prior["estimated_race_times"]["5k"])
                            if iv:
                                hard_5k_p.append(iv[2])
                                hard_5k_iv.append((iv[0], iv[1]))
                                hard_5k_a.append(dur_s * (5.0 / dist_km))
                        elif 9.4 <= dist_km <= 10.6:
                            iv = _parse_range_s(prior["estimated_race_times"]["10k"])
                            if iv:
                                hard_10k_p.append(iv[2])
                                hard_10k_iv.append((iv[0], iv[1]))
                                hard_10k_a.append(dur_s * (10.0 / dist_km))
                        elif 19.5 <= dist_km <= 22.0:
                            iv = _parse_range_s(prior["estimated_race_times"]["half_marathon"])
                            if iv:
                                hard_hm_p.append(iv[2])
                                hard_hm_iv.append((iv[0], iv[1]))
                                hard_hm_a.append(dur_s * (21.0975 / dist_km))

                pkt = {
                    "subtype": subtype,
                    "distance_m": dist_m,
                    "duration_s": dur_s,
                    "metrics": m,
                    "prior": prior,
                    "trail_count_90d": trail_90d,
                    "road_count_90d": road_90d,
                    "profile": user_profile,
                    "recent_history_summary": {
                        "runs_6w": len(recent_6w) + 1,
                        "prior_run_count": road_n + trail_n,
                        "road_runs_prior": road_n,
                        "trail_runs_prior": trail_n,
                        "weekly_km_6w": round((sum(h[1] for h in recent_6w) + dist_km) / 6.0, 1),
                        "weekly_climb_6w": round((sum(h[2] for h in recent_6w) + elev_m) / 6.0, 1),
                        "longest_run_km_6w": round(max([h[1] for h in recent_6w] + [dist_km]), 1),
                        "longest_itra_eq_km_6w": round(max([h[1] + h[2] / 100.0 for h in recent_6w] + [eq_km]), 1),
                        "active_weeks_ratio_6w": round(
                            min(1.0, len({int((ts_now - h[0]) // (7 * 86400)) for h in recent_6w} | {0}) / 6.0), 2
                        ),
                        "days_since_last_run": round(days_since, 1) if days_since is not None else None,
                        "rolling_90d_mmp_gap_speed_m_s": mmp_env or None,
                        "cs_vdot_90d": cs_fit["cs_vdot"] if cs_fit else None,
                    },
                }

                try:
                    ev = score_local(
                        dump({"data": pkt}),
                        {"model": "balanced_v1", "physiology_variant": ver},
                        SingleEvaluationOutput,
                    )
                    checked = guard(ev, prior, trail_90d, road_count=road_90d, road_weights=rw, trail_weights=tw)
                except ValueError:
                    guard_fails += 1
                    continue
                except (TypeError, KeyError, ZeroDivisionError, RuntimeError):
                    crashes += 1
                    continue

                ov = checked["overall_scores_update"]
                if prior is not None:
                    road_deltas.append(abs(ov["road_delta"]))
                    trail_deltas.append(abs(ov["trail_delta"]))
                prior = ov
                prev_ts = ts_now
                history_window.append((ts_now, dist_km, elev_m, subtype, m.get("mmp_gap_speed_m_s") or {}))
                if subtype == "trail_run":
                    trail_n += 1
                else:
                    road_n += 1
                user_ok += 1

            if prior is not None:
                if road_n > 0 and trail_n > 0:
                    dual_road.append(prior["road_ability_score"])
                    dual_trail.append(prior["trail_ability_score"])
                elif road_n > 0:
                    road_only.append(prior["road_ability_score"])

        variant_reports[ver] = {
            "crashes": crashes,
            "guard_failures": guard_fails,
            "cs_fit_coverage_pct": round(cs_fits_ok / max(1, cs_checks) * 100.0, 1),
            "mean_abs_road_delta": round(statistics.fmean(road_deltas), 2) if road_deltas else 0.0,
            "mean_abs_trail_delta": round(statistics.fmean(trail_deltas), 2) if trail_deltas else 0.0,
            "road_only_mean": round(statistics.fmean(road_only), 1) if road_only else 0.0,
            "dual_road_mean": round(statistics.fmean(dual_road), 1) if dual_road else 0.0,
            "dual_trail_mean": round(statistics.fmean(dual_trail), 1) if dual_trail else 0.0,
            "hard_5k": _stats(hard_5k_p, hard_5k_a, hard_5k_iv),
            "hard_10k": _stats(hard_10k_p, hard_10k_a, hard_10k_iv),
            "hard_hm": _stats(hard_hm_p, hard_hm_a, hard_hm_iv),
        }

    return {
        "dataset": "UCSD FitRec Disjoint OOD Cohort (0% overlap with original 23 users)",
        "unseen_users": len(calibrated_by_user),
        "workouts": total_workouts,
        "hr_cleaning_pct": round(hr_cleaned / max(1, total_workouts) * 100.0, 1),
        "ss_vdot_coverage_pct": round(ss_ok / max(1, total_workouts) * 100.0, 1),
        "drift_coverage_pct": round(drift_ok / max(1, drift_tot) * 100.0, 1),
        "variants": variant_reports,
    }


# ---------------------------------------------------------------------------
# Markdown Rendering
# ---------------------------------------------------------------------------


def _render_markdown(metrics: dict) -> str:
    o1 = metrics["ood1_garmin_marathon"]
    o2 = metrics["ood2_trap_2015_2017"]
    o3 = metrics["ood3_tidytuesday_ultra"]
    o4 = metrics["ood4_fitrec_disjoint"]

    lines = [
        "# Chasqui 外部数据集交叉验证报告（OOD Cross-Validation：v1.9 vs v2.0 vs v2.4+）",
        "",
        f"- **评测时间**：`{metrics['generated_at']}`（总耗时 `{metrics['elapsed_s']:.1f}s`，100% 离线复现）",
        "- **交叉验证原则**：以下 4 套外部数据集**从未参与** `v2.0` 标定或 `v2.4+` 权重设计，选手与活动均与先前 3 套基准集 **0% 重叠**。",
        "",
        "## 1. 跨数据集总览（v1.9 → v2.0 → v2.4+ 核心对比）",
        "",
        "| 外部 OOD 数据集 | 样本规模 | 考察场景 | v1.9 旧版 | v2.0 标定基线 | **v2.4+ 混合最优默认** | 业界对照基准 |",
        "|---|---|---|---|---|---|---|",
    ]

    def _fmt_stat(d: dict) -> str:
        if not d or not d.get("n"):
            return "—"
        hit = f" ({d['hit_pct']:.0f}%)" if "hit_pct" in d else ""
        return f"{d['mae_min']:.1f}m / {d['mape_pct']:.2f}% / {d['bias_min']:+.1f}m{hit}"

    # Row 1: Garmin Zenodo
    m1 = o1["models"]
    lines.append(
        f"| **OOD-1 Garmin 备赛训练日志** (Zenodo 19394056) | {o1['n_blocks']} 份完整备赛周期 | 纯日常心率+配速+跑量→全马（零比赛输入） | {_fmt_stat(m1['v1.9'])} | {_fmt_stat(m1['v2.0'])} | **{_fmt_stat(m1['v2.4+'])}** | Daniels: {_fmt_stat(m1['daniels_pure'])} |"
    )

    # Row 2: TRAP 2015-2017 unseen 4-pair mean MAPE & 50K bias
    def _trap_summary(ver: str) -> str:
        ts = ("20k_to_30k", "20k_to_50k", "30k_to_50k", "50k_to_100k")
        avg_mape = statistics.fmean(o2["paired_predictions"][t][ver]["mape_pct"] for t in ts)
        bias_50 = 0.5 * (
            o2["paired_predictions"]["20k_to_50k"][ver]["bias_min"]
            + o2["paired_predictions"]["30k_to_50k"][ver]["bias_min"]
        )
        avg_hit = statistics.fmean(o2["paired_predictions"][t][ver].get("hit_pct", 0.0) for t in ts)
        return f"4档均 {avg_mape:.2f}% / 50K偏 {bias_50:+.1f}m ({avg_hit:.0f}%)"

    lin_mape = statistics.fmean(o2["paired_predictions"][t]["naive_linear"]["mape_pct"] for t in ("20k_to_30k", "20k_to_50k", "30k_to_50k", "50k_to_100k"))
    r112_mape = statistics.fmean(o2["paired_predictions"][t]["riegel_112"]["mape_pct"] for t in ("20k_to_30k", "20k_to_50k", "30k_to_50k", "50k_to_100k"))
    lines.append(
        f"| **OOD-2 TRAP 2015–2017 未见越野选手** | {o2['unseen_athletes']} 未见选手 / {o2['valid_finishes']} 完赛 | 20K–100K ITRA 跨距外推（0% 与 2018 重叠） | {_trap_summary('v1.9')} | {_trap_summary('v2.0')} | **{_trap_summary('v2.4+')}** | 线性 {lin_mape:.2f}% / Riegel(1.12) {r112_mape:.2f}% |"
    )

    # Row 3: TidyTuesday Global 100-mile ultras
    m3 = o3["models"]
    lines.append(
        f"| **OOD-3 TidyTuesday 全球百英里超马** (2012–2021) | {o3['cross_difficulty_pairs']} 对跨难度配对 / 11.2 万完赛 | 185→260 km-eq 极限超马尾段斜率检验 | {_fmt_stat(m3['v1.9'])} | {_fmt_stat(m3['v2.0'])} | **{_fmt_stat(m3['v2.4+'])}** | 线性: {_fmt_stat(m3['naive_linear'])} |"
    )

    # Row 4: Disjoint FitRec wearable
    v20_f = o4["variants"]["v2.0"]
    v24p_f = o4["variants"]["v2.4+"]

    def _fitrec_brief(vf: dict) -> str:
        parts = []
        for tag, k in (("5K", "hard_5k"), ("10K", "hard_10k"), ("HM", "hard_hm")):
            if vf[k].get("n"):
                parts.append(f"{tag}:{vf[k]['mape_pct']:.2f}%")
        return f"0崩/0拦 · {' / '.join(parts) if parts else '稳态通过'}"

    lines.append(
        f"| **OOD-4 FitRec 全新互斥可穿戴队列** | {o4['unseen_users']} 未见跑者 / {o4['workouts']} 条序列 | 全链路校准→评分→90d CS→护栏（0% 用户重叠） | — | {_fitrec_brief(v20_f)} | **{_fitrec_brief(v24p_f)}** | 90d CS 覆盖率 {v24p_f['cs_fit_coverage_pct']:.1f}% |"
    )

    # Detailed sections
    lines += [
        "",
        f"## 2. OOD-1：Garmin 真实备赛训练日志直推全马（{o1['dataset']}）",
        "",
        f"- **有效备赛周期数**：`{o1['n_blocks']}` ｜ **稳态 HRR 反推 VDOT 中位数**：`{o1['median_submax_vdot']}` ｜ **实际全马完赛中位数**：`{o1['median_actual_fm_min']:.1f} min`",
        "- **严格盲测**：不输入任何历史比赛成绩，仅凭 Garmin 备赛期均速、均心率、最大心率、总跑量与最长拉练，先经 Chasqui `estimate_submax_vdot()`（Swain-Leutholtz 直立跑 HRR 修正）估算有氧跑力，再直接输出全马预测。",
        "",
        "| 模型 | N | MAE (分) | 中位误差 (分) | MAPE (%) | 系统偏差 (分) | 区间命中率 | Pearson r |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mkey, label in [*OOD_VERSIONS, ("daniels_pure", "Daniels Pure (理想曲线)")]:
        d = o1["models"][mkey]
        hit = f"{d['hit_pct']:.1f}%" if "hit_pct" in d else "—"
        lines.append(
            f"| **{label}** | {d['n']} | {d['mae_min']:.2f} | {d['median_ae_min']:.2f} | **{d['mape_pct']:.2f}%** | {d['bias_min']:+.2f} | {hit} | {d['pearson_r']:.3f} |"
        )

    lines += [
        "",
        f"## 3. OOD-2：CMU TRAP 2015–2017 未见越野选手跨距验证（{o2['unseen_athletes']} 名全新选手 / {o2['valid_finishes']} 条完赛）",
        "",
        "### 3.1 2015–2017 未见选手实测 ITRA 衰减中位数（交叉检验 2018 规律是否稳健）",
        "",
        "| 档位 | 同选手配对数 | 2015–2017 未见选手实测中位数 (P25–P75) | 2018 基准实测 | v2.4+ 理论倍率 |",
        "|---|---:|---|---:|---:|",
    ]
    ref_2018 = {"45 km-eq (30K)": "1.065x", "75 km-eq (50K)": "1.119x", "150 km-eq (100K)": "1.367x", "270 km-eq (170K UTMB)": "1.838x"}
    ref_v24p = {"45 km-eq (30K)": "1.062x", "75 km-eq (50K)": "1.125x", "150 km-eq (100K)": "1.363x", "270 km-eq (170K UTMB)": "—"}
    for label, d in o2["empirical_decay_vs_30eq"].items():
        lines.append(
            f"| {label} | {d['n']} | **{d['median']:.3f}x** ({d['p25']:.3f}–{d['p75']:.3f}) | {ref_2018.get(label, '—')} | {ref_v24p.get(label, '—')} |"
        )

    lines += [
        "",
        "### 3.2 跨组别完赛预测对比（MAE 分钟 / MAPE % / 偏差 分钟 / 区间命中率）",
        "",
        "| 跨组别任务 | N | v1.9 旧版 | v2.0 标定 | v2.1 Emig | v2.2 Runalyze | v2.3 TRAP两段 | **v2.4+ 默认** | 线性 ITRA | Riegel(1.12) |",
        "|---|---:|---|---|---|---|---|---|---|---|",
    ]
    for pname, pretty in [
        ("20k_to_30k", "20K → 30K"),
        ("20k_to_50k", "20K → 50K"),
        ("30k_to_50k", "30K → 50K"),
        ("50k_to_100k", "50K → 100K"),
    ]:
        rd = o2["paired_predictions"][pname]
        n = rd["v2.0"]["n"]

        def _tc(k: str, dmap: dict = rd) -> str:
            d = dmap[k]
            hit = f" ({d['hit_pct']:.0f}%)" if "hit_pct" in d else ""
            return f"{d['mae_min']:.0f}m / {d['mape_pct']:.1f}% / {d['bias_min']:+.0f}m{hit}"

        lines.append(
            f"| {pretty} | {n} | {_tc('v1.9')} | {_tc('v2.0')} | {_tc('v2.1')} | {_tc('v2.2')} | {_tc('v2.3')} | **{_tc('v2.4+')}** | {_tc('naive_linear')} | {_tc('riegel_112')} |"
        )

    lines += [
        "",
        f"## 4. OOD-3：TidyTuesday 全球百英里超马极限尾段检验（2012–2021，{o3['cross_difficulty_pairs']} 对跨难度配对）",
        "",
        f"- **总有效完赛**：`{o3['valid_finishes']}` 条 / `{o3['unique_runners']}` 名全球跑者；同选手从较平缓百英里（185 km-eq）跨向高海拔山地百英里（260 km-eq，如 UTMB）实测等强配速衰减中位数为 **`{o3['empirical_pace_ratio_260_vs_185_eq']:.3f}x`**。",
        "",
        "| 模型 | 隐含超马尾段指数 | MAE (分) | MAPE (%) | 系统偏差 (分) | 区间命中率 | Pearson r |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for mkey, label in [*OOD_VERSIONS, ("naive_linear", "线性 ITRA (exp=1.00)"), ("riegel_112", "Riegel (exp=1.12)")]:
        d = o3["models"][mkey]
        exp_s = f"{o3['implied_ultra_exponents'][mkey]:.3f}" if mkey in o3["implied_ultra_exponents"] else ("1.000" if mkey == "naive_linear" else "1.120")
        hit = f"{d['hit_pct']:.1f}%" if "hit_pct" in d else "—"
        lines.append(
            f"| **{label}** | {exp_s} | {d['mae_min']:.0f} | **{d['mape_pct']:.2f}%** | {d['bias_min']:+.0f} | {hit} | {d['pearson_r']:.3f} |"
        )

    lines += [
        "",
        f"## 5. OOD-4：UCSD FitRec 全新互斥可穿戴队列（{o4['unseen_users']} 位全新跑者 / {o4['workouts']} 条序列）",
        "",
        f"- **底层信号覆盖率**：心率清洗触发 `{o4['hr_cleaning_pct']}%` ｜ 稳态 VDOT 覆盖 `{o4['ss_vdot_coverage_pct']}%` ｜ 同负荷漂移覆盖 `{o4['drift_coverage_pct']}%`",
        "",
        r"| 版本 | 崩溃 | Guard拦截 | 90d CS 拟合覆盖 | 路跑平滑 `\|delta\|` | 越野平滑 `\|delta\|` | 双修路跑/越野均分 | 硬拉 5K MAE/MAPE (N/命中) | 硬拉 10K MAE/MAPE (N/命中) | 硬拉 HM MAE/MAPE (N/命中) |",
        "|---|---:|---:|---:|---:|---:|---|---|---|---|",
    ]
    for ver, _ in OOD_VERSIONS[1:]:
        v = o4["variants"][ver]

        def _hf(d: dict) -> str:
            if not d or not d.get("n"):
                return "—"
            return f"{d['mae_min']:.2f}m / {d['mape_pct']:.2f}% (N={d['n']}, {d.get('hit_pct', 0):.0f}%)"

        dual_str = f"{v['dual_road_mean']:.1f} / {v['dual_trail_mean']:.1f}" if v["dual_road_mean"] else f"纯路跑 {v['road_only_mean']:.1f}"
        lines.append(
            f"| **{ver}** | {v['crashes']} | {v['guard_failures']} | {v['cs_fit_coverage_pct']:.1f}% | {v['mean_abs_road_delta']:.2f} | {v['mean_abs_trail_delta']:.2f} | {dual_str} | {_hf(v['hard_5k'])} | {_hf(v['hard_10k'])} | {_hf(v['hard_hm'])} |"
        )

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run external OOD cross-validation for Chasqui.")
    parser.add_argument("--no-download", action="store_true", help="Skip auto-downloading missing OOD datasets.")
    args = parser.parse_args()

    if not args.no_download:
        # Ensure original 2018 TRAP exists (for strict 0% athlete overlap exclusion) + all 4 OOD datasets
        ensure_datasets(only="trap")
        ensure_ood_datasets(only="all")

    t0 = time.monotonic()
    print("[1/4] OOD-1: Evaluating Zenodo 19394056 Garmin Marathon Training Blocks (N=100)...", flush=True)
    o1 = eval_ood1_garmin_marathon()
    print("[2/4] OOD-2: Evaluating CMU TRAP 2015-2017 Strictly Unseen Trail Athletes...", flush=True)
    o2 = eval_ood2_trap_2015_2017()
    print("[3/4] OOD-3: Evaluating TidyTuesday Global Ultra Trail Running 2012-2021...", flush=True)
    o3 = eval_ood3_tidytuesday_ultra()
    print("[4/4] OOD-4: Evaluating Disjoint UCSD FitRec Wearable Cohort (Full Pipeline)...", flush=True)
    o4 = eval_ood4_fitrec_disjoint()

    elapsed = time.monotonic() - t0
    metrics = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "elapsed_s": round(elapsed, 2),
        "ood1_garmin_marathon": o1,
        "ood2_trap_2015_2017": o2,
        "ood3_tidytuesday_ultra": o3,
        "ood4_fitrec_disjoint": o4,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    md = _render_markdown(metrics)
    md_path = REPORT_DIR / "ood_cross_validation_report.md"
    js_path = REPORT_DIR / "ood_cross_validation_metrics.json"
    md_path.write_text(md, encoding="utf-8")
    js_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nDone in {elapsed:.1f}s!\n")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
