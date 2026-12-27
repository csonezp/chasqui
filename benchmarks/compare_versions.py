"""Multi-version offline algorithm comparison benchmark for Chasqui (v1.9 through v2.4).

Evaluates 6 Chasqui engine versions head-to-head against peer-reviewed industry baselines
across 3 public datasets (100% offline using data in benchmarks/data/):
  - v1.9_legacy:       Frozen pre-calibration Chasqui baseline (before physiological decoupling)
  - v2.0_calibrated:   Decoupled Layer-1 calibrated baseline (Daniels + sublinear durability + TRAP-ITRA)
  - v2.1_emig_peltonen: Emig & Peltonen (Nature Comms 2020) logarithmic endurance + Emig-ITRA
  - v2.2_runalyze_shape: Runalyze VDOT-scaled Marathon Shape + Climb Shape
  - v2.3_vickers_trap: Vickers-Smyth speed*volume conversion + TRAP two-regime piecewise ultra
  - v2.4_cs_ensemble:  90-day MMP Critical Speed (CS/D') fusion + Multi-Model Ensemble

Anti-overfitting holdouts:
  - Pillar 1 (Vickers 2016): Reports both Full (N=2,303) and official held-out `group == 3` split.
  - Pillar 2 (CMU TRAP 2018): Reports both Full (2,190 athletes) and deterministic 50% athlete holdout.
  - Pillar 3 (UCSD FitRec): Full end-to-end wearable pipeline replay (calibrate -> score_local -> guard).

Outputs:
  - benchmarks/reports/version_comparison_report.md
  - benchmarks/reports/version_comparison_metrics.json
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import statistics
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = Path(__file__).resolve().parent
DATA_DIR = BENCH_DIR / "data"
REPORT_DIR = BENCH_DIR / "reports"

sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(BENCH_DIR))

from download_datasets import ensure_datasets

from chasqui.ai.local_algo import (
    PRESETS,
    _estimate_race_times,
    _fmt_race_clock,
    _fmt_trail_clock,
    estimate_trail_times,
    score_local,
)
from chasqui.ai.physiology import (
    ability_to_vdot,
    clamp,
    fit_critical_speed,
    solve_daniels_race_seconds,
)
from chasqui.ai.schemas import SingleEvaluationOutput, normalize_trail_breakdown
from chasqui.config import Profile, dump
from chasqui.fit.calibration import calibrate
from chasqui.fit.features import estimate_vdot, vdot_to_ability_score
from chasqui.scoring.engine import guard

VERSIONS = [
    ("v1.9", "v1.9 旧版基线 (未标定)"),
    ("v2.0", "v2.0 标定基线 (Daniels+亚线性+TRAP)"),
    ("v2.1", "v2.1 Emig-Peltonen (Nature 2020)"),
    ("v2.2", "v2.2 Runalyze Shape + Climb"),
    ("v2.3", "v2.3 Vickers-Smyth + TRAP两段"),
    ("v2.4", "v2.4 CS/D'融合 + 多模型集成"),
    ("v2.4+", "v2.4+ 混合最优默认 (CS/D'+分距集成)"),
]


# ---------------------------------------------------------------------------
# Frozen v1.9 pre-calibration predictors (for strict before/after delta audit)
# ---------------------------------------------------------------------------


def _legacy_v19_race_times(
    road_score: float,
    aerobic_score: float,
    endurance_score: float,
    speed_score: float,
    consistency_score: float,
    weekly_km: float | None = None,
    longest_km: float | None = None,
) -> dict[str, str]:
    vdot_aero = ability_to_vdot(aerobic_score)
    vdot_spd = ability_to_vdot(speed_score)
    base_vdot = clamp(0.55 * vdot_aero + 0.45 * vdot_spd, 18.0, 84.0)
    if weekly_km is not None and longest_km is not None and (weekly_km > 0 or longest_km > 0):
        hm_r = clamp(
            0.50 * clamp(weekly_km / 45.0, 0.30, 1.05) + 0.50 * clamp(longest_km / 20.0, 0.30, 1.05),
            0.30,
            1.05,
        )
        fm_r = clamp(
            0.55 * clamp(weekly_km / 65.0, 0.25, 1.05) + 0.45 * clamp(longest_km / 30.0, 0.25, 1.05),
            0.25,
            1.05,
        )
    else:
        hm_r = clamp(0.35 + (endurance_score / 100.0) * 0.70, 0.35, 1.02)
        fm_r = clamp(0.25 + (endurance_score / 100.0) * 0.72, 0.25, 1.02)

    decay_mult = {
        "5k": 1.00,
        "10k": 1.015 + max(0.0, 1.0 - hm_r) * 0.045,
        "half_marathon": 1.032 + max(0.0, 1.0 - hm_r) * 0.14,
        "marathon": 1.035 + max(0.0, 1.0 - fm_r) * 0.26,
    }
    specs = [("5k", 5000.0, 0.015), ("10k", 10000.0, 0.018), ("half_marathon", 21097.5, 0.022), ("marathon", 42195.0, 0.028)]
    band_scale = clamp(1.22 - (consistency_score / 220.0), 0.78, 1.22)
    out = {}
    for key, dist_m, half_band in specs:
        mid_s = solve_daniels_race_seconds(base_vdot, dist_m) * decay_mult[key]
        spread = half_band * band_scale
        out[key] = f"{_fmt_race_clock(mid_s * (1.0 - spread))} - {_fmt_race_clock(mid_s * (1.0 + spread))}"
    return out


def _legacy_v19_trail_times(
    trail_score: float,
    trail_breakdown: dict | None = None,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
) -> dict[str, str]:
    tb = normalize_trail_breakdown(trail_breakdown) or {}
    aero = float(tb.get("aerobic_base", trail_score))
    climb = float(tb.get("climbing", trail_score))
    gap_eff = float(tb.get("trail_gap_efficiency", trail_score))
    mtn_endur = float(tb.get("mountain_endurance", trail_score))
    downhill = float(tb.get("downhill_control", trail_score))

    engine_score = clamp(0.42 * aero + 0.23 * climb + 0.20 * gap_eff + 0.15 * downhill, 15.0, 98.0)
    trail_vdot = clamp(ability_to_vdot(engine_score), 20.0, 82.0)

    if weekly_climb is not None and longest_itra_eq_km is not None and (weekly_climb > 0 or longest_itra_eq_km > 0):
        r_30 = clamp(0.45 * clamp(weekly_climb / 800.0, 0.35, 1.05) + 0.55 * clamp(longest_itra_eq_km / 30.0, 0.35, 1.05), 0.35, 1.05)
        r_50 = clamp(0.50 * clamp(weekly_climb / 1500.0, 0.30, 1.05) + 0.50 * clamp(longest_itra_eq_km / 45.0, 0.30, 1.05), 0.30, 1.05)
        r_100 = clamp(0.55 * clamp(weekly_climb / 2400.0, 0.25, 1.05) + 0.45 * clamp(longest_itra_eq_km / 65.0, 0.25, 1.05), 0.25, 1.05)
    else:
        r_30 = clamp(0.40 + (mtn_endur / 100.0) * 0.65, 0.40, 1.02)
        r_50 = clamp(0.32 + (mtn_endur / 100.0) * 0.68, 0.32, 1.02)
        r_100 = clamp(0.25 + (mtn_endur / 100.0) * 0.72, 0.25, 1.02)

    tech_skill = (0.55 * climb + 0.45 * downhill) / 100.0
    tech_factor = clamp(1.24 - 0.14 * tech_skill, 1.10, 1.24)
    t_30k_eq = solve_daniels_race_seconds(trail_vdot, 30000.0)
    t_42k_eq = solve_daniels_race_seconds(trail_vdot, 42195.0)
    t_45k_eq = t_42k_eq * ((45.0 / 42.195) ** 1.08)
    t_75k_eq = t_42k_eq * ((75.0 / 42.195) ** 1.10)
    t_150k_eq = t_42k_eq * ((150.0 / 42.195) ** 1.13)

    specs = [
        ("20k", t_30k_eq * tech_factor * (1.02 + max(0.0, 1.0 - r_30) * 0.14), 0.055, 5),
        ("30k", t_45k_eq * tech_factor * (1.06 + max(0.0, 1.0 - r_30) * 0.18), 0.060, 5),
        ("50k", t_75k_eq * tech_factor * (1.12 + max(0.0, 1.0 - r_50) * 0.24), 0.068, 5),
        ("100k", t_150k_eq * tech_factor * (1.20 + max(0.0, 1.0 - r_100) * 0.30), 0.078, 10),
    ]
    return {
        k: f"{_fmt_trail_clock(mid_s * (1.0 - hb), step_m)} - {_fmt_trail_clock(mid_s * (1.0 + hb), step_m)}"
        for k, mid_s, hb, step_m in specs
    }


def _call_road(ver: str, abil: float, cons: float, weekly_km: float | None, longest_km: float | None) -> dict[str, str]:
    if ver == "v1.9":
        return _legacy_v19_race_times(abil, abil, abil, abil, cons, weekly_km=weekly_km, longest_km=longest_km)
    return _estimate_race_times(
        abil, abil, abil, abil, cons, weekly_km=weekly_km, longest_km=longest_km, variant=ver
    )


def _call_trail(ver: str, score: float, weekly_climb: float | None, longest_itra_eq_km: float | None) -> dict[str, str]:
    if ver == "v1.9":
        return _legacy_v19_trail_times(score, None, weekly_climb=weekly_climb, longest_itra_eq_km=longest_itra_eq_km)
    return estimate_trail_times(
        score, None, weekly_climb=weekly_climb, longest_itra_eq_km=longest_itra_eq_km, variant=ver
    )


# ---------------------------------------------------------------------------
# Generic parsing & statistical helpers
# ---------------------------------------------------------------------------


def _parse_clock_s(text: str | None) -> float | None:
    if not text:
        return None
    s = text.strip()
    if not s:
        return None
    if "h" in s and "m" in s:
        try:
            h_part, rest = s.split("h", 1)
            return int(h_part) * 3600.0 + int(rest.replace("m", "").strip()) * 60.0
        except ValueError:
            return None
    parts = s.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 3:
        return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]
    if len(nums) == 2:
        return nums[0] * 60.0 + nums[1]
    return None


def _parse_range_s(interval_text: str) -> tuple[float, float, float] | None:
    if not interval_text or "-" not in interval_text:
        return None
    lo_s, hi_s = interval_text.split("-", 1)
    lo = _parse_clock_s(lo_s)
    hi = _parse_clock_s(hi_s)
    if lo is None or hi is None:
        return None
    return lo, hi, 0.5 * (lo + hi)


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=False))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx <= 1e-12 or dy <= 1e-12:
        return None
    return num / (dx * dy)


def _stats(preds: list[float], actuals: list[float], intervals: list[tuple[float, float]] | None = None) -> dict:
    if not preds:
        return {"n": 0}
    abs_err = [abs(p - a) for p, a in zip(preds, actuals, strict=False)]
    signed = [p - a for p, a in zip(preds, actuals, strict=False)]
    ape = [abs(p - a) / a * 100.0 for p, a in zip(preds, actuals, strict=False) if a > 0]
    res = {
        "n": len(preds),
        "mae_min": round(statistics.fmean(abs_err) / 60.0, 2),
        "median_ae_min": round(statistics.median(abs_err) / 60.0, 2),
        "mape_pct": round(statistics.fmean(ape), 2),
        "bias_min": round(statistics.fmean(signed) / 60.0, 2),
        "bias_pct": round(statistics.fmean([(p - a) / a * 100.0 for p, a in zip(preds, actuals, strict=False) if a > 0]), 2),
        "pearson_r": round(_pearson(preds, actuals) or 0.0, 4),
    }
    if intervals:
        hits = sum(1 for a, (lo, hi) in zip(actuals, intervals, strict=False) if lo <= a <= hi)
        within_5 = sum(1 for p, a in zip(preds, actuals, strict=False) if abs(p - a) / a <= 0.05)
        res["hit_pct"] = round(hits / len(actuals) * 100.0, 1)
        res["within_5pct"] = round(within_5 / len(actuals) * 100.0, 1)
    return res


def _quantile(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[max(0, min(len(s) - 1, round(q * (len(s) - 1))))]


def _read_xlsx_sheet1(path: Path) -> list[dict[str, str]]:
    ns = {"a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("a:si", ns):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{ns['a']}}}t")))
        sheet = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        raw_rows: list[dict[str, str]] = []
        for row in sheet.findall(".//a:sheetData/a:row", ns):
            cells: dict[str, str] = {}
            for c in row.findall("a:c", ns):
                col = "".join(ch for ch in c.attrib.get("r", "") if ch.isalpha())
                t = c.attrib.get("t")
                v = c.find("a:v", ns)
                if v is None or v.text is None:
                    continue
                cells[col] = shared[int(v.text)] if t == "s" else v.text
            if cells:
                raw_rows.append(cells)
    if not raw_rows:
        return []
    header = raw_rows[0]
    return [{header[col]: val for col, val in row.items() if col in header} for row in raw_rows[1:]]


def _flt(row: dict[str, str], key: str) -> float | None:
    raw = row.get(key)
    if raw is None or raw == "" or raw == "NA":
        return None
    try:
        v = float(raw)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _invert_road_ability(ver: str, src_key: str, target_s: float, cons: float, weekly_km: float | None, longest_km: float | None) -> float:
    lo, hi = 8.0, 99.0
    for _ in range(26):
        mid = 0.5 * (lo + hi)
        est = _call_road(ver, mid, cons, weekly_km, longest_km)
        iv = _parse_range_s(est[src_key])
        pred_s = iv[2] if iv else target_s
        if pred_s > target_s:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _invert_trail_score(ver: str, bracket_key: str, target_s: float, longest_itra_eq_km: float) -> float:
    lo, hi = 12.0, 98.0
    for _ in range(26):
        mid = 0.5 * (lo + hi)
        est = _call_trail(ver, mid, 2200.0, longest_itra_eq_km)
        iv = _parse_range_s(est[bracket_key])
        pred_s = iv[2] if iv else target_s
        if pred_s > target_s:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ---------------------------------------------------------------------------
# Pillar 1: Vickers & Vertosick (2016) — Full & Held-Out group == 3
# ---------------------------------------------------------------------------


def benchmark_pillar1() -> dict:
    xlsx_path = DATA_DIR / "vickers_vertosick_2016.xlsx"
    rows = _read_xlsx_sheet1(xlsx_path)

    tasks = [
        ("5k_to_10k", "k5_ti", "5k", 5000.0, "k10_ti", "10k", 10000.0),
        ("5k_to_half", "k5_ti", "5k", 5000.0, "mh_ti", "half_marathon", 21097.5),
        ("10k_to_half", "k10_ti", "10k", 10000.0, "mh_ti", "half_marathon", 21097.5),
        ("5k_to_marathon", "k5_ti", "5k", 5000.0, "mf_ti", "marathon", 42195.0),
        ("10k_to_marathon", "k10_ti", "10k", 10000.0, "mf_ti", "marathon", 42195.0),
        ("half_to_marathon", "mh_ti", "half_marathon", 21097.5, "mf_ti", "marathon", 42195.0),
    ]

    def _eval_subset(subset_rows: list[dict[str, str]], compute_strata: bool = False) -> dict:
        direct_res: dict[str, dict] = {}
        inverted_res: dict[str, dict] = {}
        mileage_strata: dict[str, dict[str, dict[str, list]]] = defaultdict(
            lambda: defaultdict(lambda: {"preds": [], "ivs": [], "actual": []})
        )
        speed_strata: dict[str, dict[str, dict[str, list]]] = defaultdict(
            lambda: defaultdict(lambda: {"preds": [], "ivs": [], "actual": []})
        )

        for tname, src_col, src_key, src_d, dst_col, dst_key, dst_d in tasks:
            d_preds: dict[str, list[float]] = defaultdict(list)
            d_ivs: dict[str, list[tuple[float, float]]] = defaultdict(list)
            i_preds: dict[str, list[float]] = defaultdict(list)
            i_ivs: dict[str, list[tuple[float, float]]] = defaultdict(list)
            actuals: list[float] = []
            m1_preds: list[float] = []
            m1_acts: list[float] = []

            for row in subset_rows:
                t_src = _flt(row, src_col)
                t_dst = _flt(row, dst_col)
                if t_src is None or t_dst is None or t_src <= 600 or t_dst <= 1200:
                    continue
                if not (1.5 <= src_d / t_src <= 6.5 and 1.5 <= dst_d / t_dst <= 6.2):
                    continue
                typical_mi = _flt(row, "typical")
                weekly_km = typical_mi * 1.60934 if typical_mi and typical_mi > 0 else None
                longest_km = min(34.0, max(10.0, weekly_km * 0.42)) if weekly_km is not None else None
                vdot = estimate_vdot(src_d, t_src)
                if vdot is None:
                    continue
                abil = vdot_to_ability_score(vdot)
                if abil is None:
                    continue
                cons = 76.0 if weekly_km and weekly_km >= 55 else 68.0 if weekly_km and weekly_km >= 35 else 58.0

                actuals.append(t_dst)
                dan_s = solve_daniels_race_seconds(vdot, dst_d)
                rie_s = t_src * ((dst_d / src_d) ** 1.06)
                d_preds["daniels_pure"].append(dan_s)
                d_preds["riegel_106"].append(rie_s)

                m1_min = _flt(row, "model1_time")
                if dst_col == "mf_ti" and m1_min is not None and m1_min > 120:
                    m1_preds.append(m1_min * 60.0)
                    m1_acts.append(t_dst)

                # Direct VDOT prediction for every Chasqui version
                for ver, _ in VERSIONS:
                    est = _call_road(ver, abil, cons, weekly_km, longest_km)
                    iv = _parse_range_s(est[dst_key])
                    if iv:
                        d_preds[ver].append(iv[2])
                        d_ivs[ver].append((iv[0], iv[1]))
                    # Self-consistent race-to-race scaling on 10k->HM and HM->FM
                    if tname in {"10k_to_half", "half_to_marathon"}:
                        inv_abil = _invert_road_ability(ver, src_key, t_src, cons, weekly_km, longest_km)
                        est_inv = _call_road(ver, inv_abil, cons, weekly_km, longest_km)
                        iv_inv = _parse_range_s(est_inv[dst_key])
                        if iv_inv:
                            i_preds[ver].append(iv_inv[2])
                            i_ivs[ver].append((iv_inv[0], iv_inv[1]))

                if compute_strata and tname == "half_to_marathon":
                    if weekly_km is not None:
                        mtier = (
                            "<40 km/w"
                            if weekly_km < 40
                            else "40-60 km/w"
                            if weekly_km < 60
                            else "60-80 km/w"
                            if weekly_km < 80
                            else ">=80 km/w"
                        )
                        for ver, _ in VERSIONS:
                            mileage_strata[mtier][ver]["preds"].append(d_preds[ver][-1])
                            mileage_strata[mtier][ver]["ivs"].append(d_ivs[ver][-1])
                            mileage_strata[mtier][ver]["actual"].append(t_dst)
                        mileage_strata[mtier]["daniels_pure"]["preds"].append(dan_s)
                        mileage_strata[mtier]["daniels_pure"]["actual"].append(t_dst)
                        if m1_min is not None and m1_min > 120:
                            mileage_strata[mtier]["vickers_m1"]["preds"].append(m1_min * 60.0)
                            mileage_strata[mtier]["vickers_m1"]["actual"].append(t_dst)

                    stier = (
                        "Sub-3:15"
                        if t_dst < 11700
                        else "3:15-4:00"
                        if t_dst < 14400
                        else "4:00-4:45"
                        if t_dst < 17100
                        else ">4:45"
                    )
                    for ver, _ in VERSIONS:
                        speed_strata[stier][ver]["preds"].append(d_preds[ver][-1])
                        speed_strata[stier][ver]["ivs"].append(d_ivs[ver][-1])
                        speed_strata[stier][ver]["actual"].append(t_dst)
                    speed_strata[stier]["daniels_pure"]["preds"].append(dan_s)
                    speed_strata[stier]["daniels_pure"]["actual"].append(t_dst)

            entry = {ver: _stats(d_preds[ver], actuals, d_ivs[ver]) for ver, _ in VERSIONS}
            entry["daniels_pure"] = _stats(d_preds["daniels_pure"], actuals)
            entry["riegel_106"] = _stats(d_preds["riegel_106"], actuals)
            if m1_preds:
                entry["vickers_m1"] = _stats(m1_preds, m1_acts)
            direct_res[tname] = entry

            if tname in {"10k_to_half", "half_to_marathon"}:
                inverted_res[tname] = {ver: _stats(i_preds[ver], actuals, i_ivs[ver]) for ver, _ in VERSIONS}
                inverted_res[tname]["daniels_pure"] = entry["daniels_pure"]
                if m1_preds:
                    inverted_res[tname]["vickers_m1"] = entry["vickers_m1"]

        out: dict = {"n_rows": len(subset_rows), "direct_vdot": direct_res, "self_consistent_scaling": inverted_res}
        if compute_strata:
            out["hm_to_fm_by_mileage"] = {
                tier: {
                    m: _stats(d["preds"], d["actual"], d["ivs"] or None)
                    for m, d in mileage_strata[tier].items()
                    if d["actual"]
                }
                for tier in ("<40 km/w", "40-60 km/w", "60-80 km/w", ">=80 km/w")
                if tier in mileage_strata
            }
            out["hm_to_fm_by_speed"] = {
                tier: {
                    m: _stats(d["preds"], d["actual"], d["ivs"] or None)
                    for m, d in speed_strata[tier].items()
                    if d["actual"]
                }
                for tier in ("Sub-3:15", "3:15-4:00", "4:00-4:45", ">4:45")
                if tier in speed_strata
            }
        return out

    holdout_rows = [r for r in rows if (r.get("group") or "").strip() == "3"]
    return {
        "full": _eval_subset(rows, compute_strata=True),
        "holdout_group3": _eval_subset(holdout_rows, compute_strata=True),
    }


# ---------------------------------------------------------------------------
# Pillar 2: CMU TRAP ITRA History 2018 — Full & 50% Athlete Holdout
# ---------------------------------------------------------------------------


def benchmark_pillar2() -> dict:
    hist_path = DATA_DIR / "trap/history_matched_2018.csv"
    by_athlete: dict[str, list[dict]] = defaultdict(list)

    with hist_path.open(encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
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
            by_athlete[row["Name"].strip()].append(
                {"dist_km": dist_km, "elev_m": elev_m, "eq_km": eq_km, "time_s": t_s, "pace_eq_s": pace_eq_s}
            )

    def _is_holdout(name: str) -> bool:
        return int(hashlib.sha256(name.encode("utf-8")).hexdigest()[:8], 16) % 2 == 1

    holdout_athletes = {k: v for k, v in by_athlete.items() if _is_holdout(k)}

    # Empirical pace ratios vs 30 km-eq across all athletes
    decay_bins = [("45 km-eq (30K)", 38.0, 54.0), ("75 km-eq (50K)", 64.0, 88.0), ("150 km-eq (100K)", 128.0, 175.0)]
    ratios_vs_30: dict[str, list[float]] = defaultdict(list)
    for races in by_athlete.values():
        ref_30 = [r["pace_eq_s"] for r in races if 24.0 <= r["eq_km"] <= 36.0]
        if not ref_30:
            continue
        base_p = min(ref_30)
        for label, lo_eq, hi_eq in decay_bins:
            ms = [r["pace_eq_s"] for r in races if lo_eq <= r["eq_km"] <= hi_eq]
            if ms:
                ratios_vs_30[label].append(min(ms) / base_p)

    # Compare every version's theoretical pace decay ratio (at reference score=65, trained weekly_climb=2200, longest=75)
    decay_table: dict[str, dict] = {
        "empirical_median": {label: round(statistics.median(ratios_vs_30[label]), 3) for label, _, _ in decay_bins}
    }
    for ver, _ in VERSIONS:
        est = _call_trail(ver, 65.0, 2200.0, 75.0)
        p30 = (_parse_range_s(est["20k"]) or (0, 0, 1))[2] / 30.0
        decay_table[ver] = {
            "45 km-eq (30K)": round(((_parse_range_s(est["30k"]) or (0, 0, 1))[2] / 45.0) / p30, 3),
            "75 km-eq (50K)": round(((_parse_range_s(est["50k"]) or (0, 0, 1))[2] / 75.0) / p30, 3),
            "150 km-eq (100K)": round(((_parse_range_s(est["100k"]) or (0, 0, 1))[2] / 150.0) / p30, 3),
        }

    pair_specs = [
        ("20k_to_30k", ("20k", 30.0, 24.0, 36.0), ("30k", 45.0, 38.0, 54.0)),
        ("20k_to_50k", ("20k", 30.0, 24.0, 36.0), ("50k", 75.0, 64.0, 88.0)),
        ("30k_to_50k", ("30k", 45.0, 38.0, 54.0), ("50k", 75.0, 64.0, 88.0)),
        ("50k_to_100k", ("50k", 75.0, 64.0, 88.0), ("100k", 150.0, 128.0, 175.0)),
    ]

    def _eval_athletes(athlete_map: dict[str, list[dict]]) -> dict:
        results = {}
        for pname, (src_key, src_std_eq, src_lo, src_hi), (dst_key, dst_std_eq, dst_lo, dst_hi) in pair_specs:
            preds: dict[str, list[float]] = defaultdict(list)
            ivs: dict[str, list[tuple[float, float]]] = defaultdict(list)
            actuals: list[float] = []

            for races in athlete_map.values():
                src_races = [r for r in races if src_lo <= r["eq_km"] <= src_hi]
                dst_races = [r for r in races if dst_lo <= r["eq_km"] <= dst_hi]
                if not src_races or not dst_races:
                    continue
                src_r = min(src_races, key=lambda r: r["pace_eq_s"])
                dst_r = min(dst_races, key=lambda r: r["pace_eq_s"])
                src_norm_s = src_r["pace_eq_s"] * src_std_eq
                dst_norm_s = dst_r["pace_eq_s"] * dst_std_eq
                max_prior_eq = min(120.0, max(r["eq_km"] for r in races if r is not dst_r))

                actuals.append(dst_norm_s)
                preds["naive_linear"].append(src_r["pace_eq_s"] * dst_std_eq)
                preds["riegel_112"].append(src_norm_s * ((dst_std_eq / src_std_eq) ** 1.12))

                for ver, _ in VERSIONS:
                    sc = _invert_trail_score(ver, src_key, src_norm_s, max_prior_eq)
                    est = _call_trail(ver, sc, 2200.0, max_prior_eq)
                    iv = _parse_range_s(est[dst_key])
                    if iv:
                        preds[ver].append(iv[2])
                        ivs[ver].append((iv[0], iv[1]))

            entry = {ver: _stats(preds[ver], actuals, ivs[ver]) for ver, _ in VERSIONS}
            entry["naive_linear"] = _stats(preds["naive_linear"], actuals)
            entry["riegel_112"] = _stats(preds["riegel_112"], actuals)
            results[pname] = entry
        return results

    return {
        "total_athletes": len(by_athlete),
        "holdout_athletes": len(holdout_athletes),
        "pace_decay_comparison": decay_table,
        "full": _eval_athletes(by_athlete),
        "holdout_50pct": _eval_athletes(holdout_athletes),
    }


# ---------------------------------------------------------------------------
# Pillar 3: UCSD FitRec Wearable Full-Pipeline Comparison (v2.0 through v2.4)
# ---------------------------------------------------------------------------


def _fitrec_to_parsed(rec: dict) -> dict | None:
    ts = rec.get("timestamp") or []
    hr = rec.get("heart_rate") or []
    alts = rec.get("altitude") or []
    lats = rec.get("latitude") or []
    lons = rec.get("longitude") or []
    spds = rec.get("speed") or []
    n = len(ts)
    if n < 30 or len(hr) != n:
        return None
    t0 = float(ts[0])
    samples = []
    cum_dist = 0.0
    prev_ll = None
    prev_t = None

    for i in range(n):
        ti = float(ts[i]) - t0
        dt = (ti - prev_t) if prev_t is not None else 0.0
        if prev_t is not None and dt <= 0:
            continue
        la = float(lats[i]) if i < len(lats) and lats[i] is not None else None
        lo = float(lons[i]) if i < len(lons) and lons[i] is not None else None
        step_d = 0.0
        if la is not None and lo is not None and prev_ll is not None:
            dlat = math.radians(la - prev_ll[0])
            dlon = math.radians(lo - prev_ll[1])
            mid = math.radians((la + prev_ll[0]) * 0.5)
            d = 6371000.0 * math.hypot(dlat, dlon * math.cos(mid))
            if 0.0 <= d < max(300.0, dt * 12.0):
                step_d = d
                cum_dist += d
        if la is not None and lo is not None:
            prev_ll = (la, lo)

        spd = None
        if i < len(spds) and spds[i] is not None:
            try:
                sv = float(spds[i]) / 3.6
                if 0.0 <= sv <= 9.0:
                    spd = sv
            except (TypeError, ValueError):
                pass
        if spd is None and dt > 0 and step_d > 0:
            spd = min(8.5, step_d / dt)

        alt_val = None
        if i < len(alts) and alts[i] is not None:
            try:
                av = float(alts[i])
                if -400.0 <= av <= 7500.0:
                    alt_val = av
            except (TypeError, ValueError):
                pass

        hr_val = None
        try:
            hv = float(hr[i])
            if 35.0 <= hv <= 235.0:
                hr_val = hv
        except (TypeError, ValueError):
            pass

        samples.append(
            {
                "time": ti,
                "dt": dt if prev_t is not None else 1.0,
                "distance": cum_dist,
                "speed": spd,
                "alt": alt_val,
                "hr": hr_val,
                "spm": None,
                "lat": la,
                "lon": lo,
                "gct_ms": None,
                "vertical_mm": None,
                "vertical_ratio": None,
                "stride_mm": None,
                "power": None,
            }
        )
        prev_t = ti

    if len(samples) < 25 or cum_dist < 1500.0:
        return None
    elapsed = samples[-1]["time"]
    moving = sum(s["dt"] for s in samples[1:] if s["dt"] <= 30.0 and (s["speed"] or 0.0) >= 0.4)
    if moving < 600.0:
        return None
    return {
        "start": t0,
        "subtype": rec.get("inferred_subtype") or "road_run",
        "raw_distance": cum_dist,
        "duration": moving,
        "elapsed": elapsed,
        "samples": samples,
        "laps": [],
    }


def benchmark_pillar3() -> dict:
    sample_path = DATA_DIR / "fitrec_running_sample.jsonl.gz"
    by_user: dict[str, list[dict]] = defaultdict(list)
    with gzip.open(sample_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            by_user[str(rec["userId"])].append(rec)

    profile_base = Profile().model_dump()
    rw = PRESETS["balanced_v1"]["road_weights"]
    tw = PRESETS["balanced_v1"]["trail_weights"]

    # Step 1: Pre-calibrate every workout once (shared Layer 0 sensor cleaning & feature extraction)
    calibrated_by_user: list[tuple[str, dict, list[dict]]] = []
    total_workouts = 0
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

    # Step 2: Replay every decoupled version (v2.0..v2.4) end-to-end through score_local + guard
    variant_reports: dict[str, dict] = {}
    for ver, _ in VERSIONS[1:]:
        crashes = 0
        guard_fails = 0
        cs_fits_ok = 0
        cs_checks = 0
        road_deltas: list[float] = []
        trail_deltas: list[float] = []
        dual_road_finals: list[float] = []
        dual_trail_finals: list[float] = []
        road_only_finals: list[float] = []
        hard_5k_p, hard_5k_a, hard_5k_iv = [], [], []
        hard_10k_p, hard_10k_a, hard_10k_iv = [], [], []

        for _uid, user_profile, items in calibrated_by_user:
            prior = None
            road_n = 0
            trail_n = 0
            history_window: list[tuple[float, float, float, str, dict]] = []  # (ts, km, elev, subtype, mmp_dict)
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
                cutoff_6w = ts_now - 42 * 86400
                cutoff_90d = ts_now - 90 * 86400
                recent_6w = [h for h in history_window if h[0] >= cutoff_6w]
                recent_90d = [h for h in history_window if h[0] >= cutoff_90d]
                trail_90d = sum(1 for h in recent_90d if h[3] == "trail_run") + (1 if subtype == "trail_run" else 0)
                road_90d = sum(1 for h in recent_90d if h[3] != "trail_run") + (0 if subtype == "trail_run" else 1)

                # Rolling 90-day maximal mean GAP speed envelope (for v2.4 Critical Speed CS/D' fit)
                mmp_env: dict[str, float] = {}
                for h in recent_90d:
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

                # Hard-effort longitudinal self-consistency check BEFORE updating prior
                if prior is not None and user_ok >= 4 and subtype != "trail_run":
                    hrr = m.get("hr_reserve_pct")
                    if hrr is not None and hrr >= 82.0:
                        if 4.7 <= dist_km <= 5.3:
                            iv = _parse_range_s(prior["estimated_race_times"]["5k"])
                            if iv:
                                hard_5k_p.append(iv[2])
                                hard_5k_iv.append((iv[0], iv[1]))
                                hard_5k_a.append(dur_s * (5.0 / dist_km))
                        elif 9.5 <= dist_km <= 10.6:
                            iv = _parse_range_s(prior["estimated_race_times"]["10k"])
                            if iv:
                                hard_10k_p.append(iv[2])
                                hard_10k_iv.append((iv[0], iv[1]))
                                hard_10k_a.append(dur_s * (10.0 / dist_km))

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
                        "rolling_90d_mmp_gap_speed_m_s": mmp_env,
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
                    dual_road_finals.append(prior["road_ability_score"])
                    dual_trail_finals.append(prior["trail_ability_score"])
                elif road_n > 0:
                    road_only_finals.append(prior["road_ability_score"])

        variant_reports[ver] = {
            "crashes": crashes,
            "guard_failures": guard_fails,
            "cs_fit_coverage_pct": round(cs_fits_ok / max(1, cs_checks) * 100.0, 1),
            "mean_abs_road_delta": round(statistics.fmean(road_deltas), 2) if road_deltas else 0.0,
            "mean_abs_trail_delta": round(statistics.fmean(trail_deltas), 2) if trail_deltas else 0.0,
            "road_only_mean": round(statistics.fmean(road_only_finals), 1) if road_only_finals else 0.0,
            "dual_road_mean": round(statistics.fmean(dual_road_finals), 1) if dual_road_finals else 0.0,
            "dual_trail_mean": round(statistics.fmean(dual_trail_finals), 1) if dual_trail_finals else 0.0,
            "hard_5k": _stats(hard_5k_p, hard_5k_a, hard_5k_iv),
            "hard_10k": _stats(hard_10k_p, hard_10k_a, hard_10k_iv),
        }

    return {
        "users": len(calibrated_by_user),
        "workouts": total_workouts,
        "variants": variant_reports,
    }


# ---------------------------------------------------------------------------
# Composite Scorecard & Markdown Rendering
# ---------------------------------------------------------------------------


def _build_scorecard(p1: dict, p2: dict, p3: dict) -> list[dict]:
    rows = []
    h_p1 = p1["holdout_group3"]
    h_p2 = p2["holdout_50pct"]

    for ver, label in VERSIONS:
        # 1. Held-out (group==3) Road Marathon Mean MAPE across 5k/10k/HM -> FM
        fm_tasks = ("5k_to_marathon", "10k_to_marathon", "half_to_marathon")
        fm_mapes = [h_p1["direct_vdot"][t][ver]["mape_pct"] for t in fm_tasks]
        fm_mean_mape = round(statistics.fmean(fm_mapes), 2)
        hm_fm_inv_mape = h_p1["self_consistent_scaling"]["half_to_marathon"][ver]["mape_pct"]
        hm_10k_bias = h_p1["direct_vdot"]["10k_to_half"][ver]["bias_min"]
        low_vol_bias = h_p1["hm_to_fm_by_mileage"]["<40 km/w"][ver]["bias_min"]
        low_vol_mape = h_p1["hm_to_fm_by_mileage"]["<40 km/w"][ver]["mape_pct"]
        road_hits = [h_p1["direct_vdot"][t][ver]["hit_pct"] for t in ("5k_to_10k", "10k_to_half", "half_to_marathon")]
        road_hit_avg = round(statistics.fmean(road_hits), 1)

        # 2. Held-out 50% Trail Athlete Mean MAPE across 4 ITRA pairs
        tr_tasks = ("20k_to_30k", "20k_to_50k", "30k_to_50k", "50k_to_100k")
        tr_mapes = [h_p2[t][ver]["mape_pct"] for t in tr_tasks]
        tr_mean_mape = round(statistics.fmean(tr_mapes), 2)
        tr_50k_bias = round(
            0.5 * (h_p2["20k_to_50k"][ver]["bias_min"] + h_p2["30k_to_50k"][ver]["bias_min"]), 1
        )
        tr_hits = [h_p2[t][ver]["hit_pct"] for t in tr_tasks]
        tr_hit_avg = round(statistics.fmean(tr_hits), 1)

        # 3. FitRec wearable health
        f_info = p3["variants"].get(ver)
        fitrec_5k_10k = (
            round(0.5 * (f_info["hard_5k"]["mape_pct"] + f_info["hard_10k"]["mape_pct"]), 2)
            if f_info and f_info["hard_5k"].get("n") and f_info["hard_10k"].get("n")
            else None
        )
        rows.append(
            {
                "version": ver,
                "label": label,
                "holdout_fm_mean_mape_pct": fm_mean_mape,
                "holdout_hm_to_fm_scaled_mape_pct": hm_fm_inv_mape,
                "holdout_10k_to_hm_bias_min": hm_10k_bias,
                "holdout_low_vol_bias_min": low_vol_bias,
                "holdout_low_vol_mape_pct": low_vol_mape,
                "holdout_road_hit_pct": road_hit_avg,
                "holdout_trail_mean_mape_pct": tr_mean_mape,
                "holdout_trail_50k_bias_min": tr_50k_bias,
                "holdout_trail_hit_pct": tr_hit_avg,
                "fitrec_hard_5k_10k_mape_pct": fitrec_5k_10k,
                "fitrec_crashes": f_info["crashes"] if f_info else 0,
                "fitrec_guard_fails": f_info["guard_failures"] if f_info else 0,
            }
        )
    return rows


def _render_markdown(metrics: dict) -> str:
    p1 = metrics["pillar1_vickers"]
    p2 = metrics["pillar2_trap"]
    p3 = metrics["pillar3_fitrec"]
    sc = metrics["scorecard"]

    lines = [
        "# Chasqui 多版本生理引擎离线评测报告（v1.9 → v2.4+）",
        "",
        f"- **评测时间**：`{metrics['generated_at']}`（总耗时 `{metrics['elapsed_s']:.1f}s`，100% 离线公开数据集）",
        f"- **数据集**：Vickers 2016（全量 N={p1['full']['n_rows']} / 官方留出验证集 group=3 N={p1['holdout_group3']['n_rows']}）、CMU TRAP ITRA 2018（全量 {p2['total_athletes']} 人 / 50% 留出验证集 {p2['holdout_athletes']} 人）、UCSD FitRec（{p3['users']} 位跑者 / {p3['workouts']} 条可穿戴完整序列）",
        "",
        "## 1. 综合排行榜（严格留出验证集 Holdout Scorecard）",
        "",
        "| 版本 | 方案组合 | 路跑全马均MAPE(G3) | HM→FM自洽MAPE(G3) | <40km/w偏差(G3) | 10K→HM偏差(G3) | 路跑区间命中(G3) | 越野4档均MAPE(留出) | 越野50K偏差(留出) | 越野区间命中(留出) | FitRec 5K/10K MAPE |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sc:
        fr = f"{r['fitrec_hard_5k_10k_mape_pct']:.2f}%" if r["fitrec_hard_5k_10k_mape_pct"] is not None else "—"
        lines.append(
            f"| **{r['version']}** | {r['label']} | **{r['holdout_fm_mean_mape_pct']:.2f}%** | {r['holdout_hm_to_fm_scaled_mape_pct']:.2f}% | {r['holdout_low_vol_bias_min']:+.1f}m | {r['holdout_10k_to_hm_bias_min']:+.1f}m | {r['holdout_road_hit_pct']:.1f}% | **{r['holdout_trail_mean_mape_pct']:.2f}%** | {r['holdout_trail_50k_bias_min']:+.1f}m | {r['holdout_trail_hit_pct']:.1f}% | {fr} |"
        )

    lines += [
        "",
        "## 2. Pillar 1：路跑预测（Vickers & Vertosick 2016 — 官方留出验证集 `group == 3`）",
        "",
        "### 2.1 直接稳态 VDOT 预测误差（MAE 分钟 / MAPE % / 系统偏差 分钟 / 区间命中率）",
        "",
        "| 任务 | N | v1.9 旧版 | v2.0 标定 | v2.1 Emig | v2.2 Runalyze | v2.3 Vickers-Smyth | v2.4 Ensemble | v2.4+ 混合最优 | Daniels Pure | Vickers M1 |",
        "|---|---:|---|---|---|---|---|---|---|---|---|",
    ]
    h1 = p1["holdout_group3"]["direct_vdot"]
    for tname, pretty in [
        ("5k_to_10k", "5K → 10K"),
        ("5k_to_half", "5K → HM"),
        ("10k_to_half", "10K → HM"),
        ("5k_to_marathon", "5K → FM"),
        ("10k_to_marathon", "10K → FM"),
        ("half_to_marathon", "HM → FM"),
    ]:
        row_d = h1[tname]
        n = row_d["v2.0"]["n"]

        def _cell(mkey: str, rd: dict = row_d) -> str:
            if mkey not in rd or not rd[mkey].get("n"):
                return "—"
            d = rd[mkey]
            hit = f" ({d['hit_pct']:.0f}%)" if "hit_pct" in d else ""
            return f"{d['mae_min']:.1f}m / {d['mape_pct']:.2f}% / {d['bias_min']:+.1f}m{hit}"

        lines.append(
            f"| {pretty} | {n} | {_cell('v1.9')} | {_cell('v2.0')} | {_cell('v2.1')} | {_cell('v2.2')} | {_cell('v2.3')} | {_cell('v2.4')} | {_cell('v2.4+')} | {_cell('daniels_pure')} | {_cell('vickers_m1')} |"
        )

    lines += [
        "",
        "### 2.2 自洽赛距换算（先反解各模型自身源距离 VDOT，再推导目标距离 — `group == 3`）",
        "",
        "| 任务 | v1.9 旧版 | v2.0 标定 | v2.1 Emig | v2.2 Runalyze | v2.3 Vickers-Smyth | v2.4 Ensemble | v2.4+ 混合最优 | Daniels Pure | Vickers M1 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    h1_inv = p1["holdout_group3"]["self_consistent_scaling"]
    for tname, pretty in [("10k_to_half", "10K → HM (自洽)"), ("half_to_marathon", "HM → FM (自洽)")]:
        rd = h1_inv[tname]

        def _cell_inv(mkey: str, dmap: dict = rd) -> str:
            if mkey not in dmap or not dmap[mkey].get("n"):
                return "—"
            d = dmap[mkey]
            return f"{d['mae_min']:.1f}m / {d['mape_pct']:.2f}% / {d['bias_min']:+.1f}m"

        lines.append(
            f"| {pretty} | {_cell_inv('v1.9')} | {_cell_inv('v2.0')} | {_cell_inv('v2.1')} | {_cell_inv('v2.2')} | {_cell_inv('v2.3')} | {_cell_inv('v2.4')} | {_cell_inv('v2.4+')} | {_cell_inv('daniels_pure')} | {_cell_inv('vickers_m1')} |"
        )

    lines += [
        "",
        "### 2.3 半马 → 全马 按周跑量分层（全量 N=717，检验低跑量惩罚是否修复）",
        "",
        "| 周跑量分层 | N | v1.9 (MAE/偏差) | v2.0 (MAE/偏差) | v2.1 Emig | v2.2 Runalyze | v2.3 Vickers-Smyth | v2.4 Ensemble | v2.4+ 混合最优 | Daniels Pure | Vickers M1 |",
        "|---|---:|---|---|---|---|---|---|---|---|---|",
    ]
    m_full = p1["full"]["hm_to_fm_by_mileage"]
    for tier in ("<40 km/w", "40-60 km/w", "60-80 km/w", ">=80 km/w"):
        if tier not in m_full:
            continue
        td = m_full[tier]
        n = td["v2.0"]["n"]

        def _mc(mkey: str, tmap: dict = td) -> str:
            if mkey not in tmap or not tmap[mkey].get("n"):
                return "—"
            d = tmap[mkey]
            return f"{d['mae_min']:.1f}m ({d['bias_min']:+.1f}m)"

        lines.append(
            f"| {tier} | {n} | {_mc('v1.9')} | {_mc('v2.0')} | {_mc('v2.1')} | {_mc('v2.2')} | {_mc('v2.3')} | {_mc('v2.4')} | {_mc('v2.4+')} | {_mc('daniels_pure')} | {_mc('vickers_m1')} |"
        )

    lines += [
        "",
        "### 2.4 半马 → 全马 按完赛配速分层（全量 N=717，检验慢跑者 vs 严肃跑者）",
        "",
        "| 完赛成绩段 | N | v1.9 | v2.0 | v2.1 Emig | v2.2 Runalyze | v2.3 Vickers-Smyth | v2.4 Ensemble | v2.4+ 混合最优 | Daniels Pure |",
        "|---|---:|---|---|---|---|---|---|---|---|",
    ]
    s_full = p1["full"]["hm_to_fm_by_speed"]
    for tier in ("Sub-3:15", "3:15-4:00", "4:00-4:45", ">4:45"):
        if tier not in s_full:
            continue
        td = s_full[tier]
        n = td["v2.0"]["n"]

        def _sc(mkey: str, tmap: dict = td) -> str:
            if mkey not in tmap or not tmap[mkey].get("n"):
                return "—"
            d = tmap[mkey]
            return f"{d['mae_min']:.1f}m ({d['bias_min']:+.1f}m)"

        lines.append(
            f"| {tier} | {n} | {_sc('v1.9')} | {_sc('v2.0')} | {_sc('v2.1')} | {_sc('v2.2')} | {_sc('v2.3')} | {_sc('v2.4')} | {_sc('v2.4+')} | {_sc('daniels_pure')} |"
        )

    lines += [
        "",
        "## 3. Pillar 2：越野超马预测（CMU TRAP ITRA 2018）",
        "",
        "### 3.1 同选手相对 30 km-eq（20K/+1k）的配速衰减倍率对比",
        "",
        "| 档位 | 真实 ITRA 中位数 | v1.9 旧版 | v2.0 标定 | v2.1 Emig-ITRA | v2.2 Runalyze Climb | v2.3 TRAP两段 | v2.4 Ensemble | v2.4+ 混合最优 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    dc = p2["pace_decay_comparison"]
    for label in ("45 km-eq (30K)", "75 km-eq (50K)", "150 km-eq (100K)"):
        lines.append(
            f"| {label} | **{dc['empirical_median'][label]:.3f}x** | {dc['v1.9'][label]:.3f}x | {dc['v2.0'][label]:.3f}x | {dc['v2.1'][label]:.3f}x | {dc['v2.2'][label]:.3f}x | {dc['v2.3'][label]:.3f}x | {dc['v2.4'][label]:.3f}x | {dc['v2.4+'][label]:.3f}x |"
        )

    lines += [
        "",
        "### 3.2 50% 留出验证集越野选手跨组别预测误差（MAE 分钟 / MAPE % / 偏差 分钟 / 命中率）",
        "",
        "| 跨组别任务 | N | v1.9 旧版 | v2.0 标定 | v2.1 Emig-ITRA | v2.2 Runalyze Climb | v2.3 TRAP两段 | v2.4 Ensemble | v2.4+ 混合最优 | 线性 ITRA | Riegel(1.12) |",
        "|---|---:|---|---|---|---|---|---|---|---|---|",
    ]
    h2 = p2["holdout_50pct"]
    for pname, pretty in [
        ("20k_to_30k", "20K → 30K"),
        ("20k_to_50k", "20K → 50K"),
        ("30k_to_50k", "30K → 50K"),
        ("50k_to_100k", "50K → 100K"),
    ]:
        rd = h2[pname]
        n = rd["v2.0"]["n"]

        def _tc(mkey: str, dmap: dict = rd) -> str:
            d = dmap[mkey]
            hit = f" ({d['hit_pct']:.0f}%)" if "hit_pct" in d else ""
            return f"{d['mae_min']:.0f}m / {d['mape_pct']:.1f}% / {d['bias_min']:+.0f}m{hit}"

        lines.append(
            f"| {pretty} | {n} | {_tc('v1.9')} | {_tc('v2.0')} | {_tc('v2.1')} | {_tc('v2.2')} | {_tc('v2.3')} | {_tc('v2.4')} | {_tc('v2.4+')} | {_tc('naive_linear')} | {_tc('riegel_112')} |"
        )

    lines += [
        "",
        "## 4. Pillar 3：UCSD FitRec 真实可穿戴端到端全链路回放（416 条序列 / 23 位跑者）",
        "",
        "| 版本 | 崩溃 | Guard拦截 | 90d CS拟合覆盖率 | 路跑平滑 |delta| | 越野平滑 |delta| | 双修路跑均分 | 双修越野均分 | 硬拉5K MAE/MAPE (命中) | 硬拉10K MAE/MAPE (命中) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for ver, _ in VERSIONS[1:]:
        v = p3["variants"][ver]
        h5 = v["hard_5k"]
        h10 = v["hard_10k"]
        s5 = f"{h5['mae_min']:.2f}m / {h5['mape_pct']:.2f}% ({h5.get('hit_pct', 0):.0f}%)" if h5.get("n") else "—"
        s10 = f"{h10['mae_min']:.2f}m / {h10['mape_pct']:.2f}% ({h10.get('hit_pct', 0):.0f}%)" if h10.get("n") else "—"
        lines.append(
            f"| **{ver}** | {v['crashes']} | {v['guard_failures']} | {v['cs_fit_coverage_pct']:.1f}% | {v['mean_abs_road_delta']:.2f} | {v['mean_abs_trail_delta']:.2f} | {v['dual_road_mean']:.1f} | {v['dual_trail_mean']:.1f} | {s5} | {s10} |"
        )

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare Chasqui physiology versions (v1.9..v2.4+) on public datasets.")
    parser.add_argument("--no-download", action="store_true", help="Fail instead of auto-downloading missing datasets.")
    args = parser.parse_args()

    if not args.no_download:
        ensure_datasets(only="all")

    t0 = time.monotonic()
    print("[1/3] Running Pillar 1 (Vickers 2016 Full + Holdout group=3 across v1.9..v2.4+)...")
    p1 = benchmark_pillar1()
    print("[2/3] Running Pillar 2 (CMU TRAP ITRA 2018 Full + 50% Athlete Holdout across v1.9..v2.4+)...")
    p2 = benchmark_pillar2()
    print("[3/3] Running Pillar 3 (UCSD FitRec 416 Wearable Replay across v2.0..v2.4+)...")
    p3 = benchmark_pillar3()

    elapsed = time.monotonic() - t0
    scorecard = _build_scorecard(p1, p2, p3)
    metrics = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "elapsed_s": round(elapsed, 2),
        "scorecard": scorecard,
        "pillar1_vickers": p1,
        "pillar2_trap": p2,
        "pillar3_fitrec": p3,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    md = _render_markdown(metrics)
    md_path = REPORT_DIR / "version_comparison_report.md"
    js_path = REPORT_DIR / "version_comparison_metrics.json"
    md_path.write_text(md, encoding="utf-8")
    js_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nDone in {elapsed:.1f}s! Reports saved to:\n  - {md_path}\n  - {js_path}\n")
    print("\n".join(md.splitlines()[:25]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
