"""Offline multi-dataset benchmark & calibration audit for Chasqui's running/trail algorithms.

Runs 100% offline against datasets previously downloaded into benchmarks/data/:
  Pillar 1 — Vickers & Vertosick (2016, BMC):
      Road race-time prediction & durability decay (5K/10K/Half -> Marathon) vs Daniels, Riegel & published model.
  Pillar 2 — CMU TRAP (ITRA & UTMB 2018):
      Trail multi-distance finish-time scaling (20K/30K/50K/100K/170K) & empirical ITRA decay curve vs Chasqui.
  Pillar 3 — UCSD FitRec / EndoMondo Longitudinal Cohort:
      Full Chasqui pipeline (calibrate -> features -> local_algo -> guard) stress test across road/trail/dual cohorts.

Outputs:
  - Terminal summary tables
  - benchmarks/reports/benchmark_report.md
  - benchmarks/reports/benchmark_metrics.json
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
    _solve_daniels_race_seconds,
    estimate_trail_times,
    score_local,
)
from chasqui.ai.schemas import SingleEvaluationOutput
from chasqui.config import Profile, dump
from chasqui.fit.calibration import calibrate
from chasqui.fit.features import estimate_vdot, vdot_to_ability_score
from chasqui.scoring.engine import guard

# ---------------------------------------------------------------------------
# Generic parsing & statistical helpers (pure stdlib)
# ---------------------------------------------------------------------------


def _parse_clock_s(text: str | None) -> float | None:
    if not text:
        return None
    s = text.strip()
    if not s:
        return None
    # Support "2h45m", "1:35:00", "42:10"
    if "h" in s and "m" in s:
        try:
            h_part, rest = s.split("h", 1)
            m_part = rest.replace("m", "").strip()
            return int(h_part) * 3600.0 + int(m_part) * 60.0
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


def _error_stats(preds: list[float], actuals: list[float], intervals: list[tuple[float, float]] | None = None) -> dict:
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
        within_5pct = sum(1 for p, a in zip(preds, actuals, strict=False) if abs(p - a) / a <= 0.05)
        res["interval_hit_pct"] = round(hits / len(actuals) * 100.0, 1)
        res["within_5pct_pct"] = round(within_5pct / len(actuals) * 100.0, 1)
    return res


def _quantile(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = max(0, min(len(s) - 1, round(q * (len(s) - 1))))
    return s[idx]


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
    out: list[dict[str, str]] = []
    for row in raw_rows[1:]:
        out.append({header[col]: val for col, val in row.items() if col in header})
    return out


def _flt(row: dict[str, str], key: str) -> float | None:
    raw = row.get(key)
    if raw is None or raw == "" or raw == "NA":
        return None
    try:
        v = float(raw)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Pillar 1: Vickers & Vertosick (2016) Road Prediction & Durability Benchmark
# ---------------------------------------------------------------------------


def run_pillar1_vickers() -> dict:
    xlsx_path = DATA_DIR / "vickers_vertosick_2016.xlsx"
    if not xlsx_path.exists():
        return {"skipped": True, "reason": f"Missing {xlsx_path}"}

    rows = _read_xlsx_sheet1(xlsx_path)
    tasks = [
        ("5k_to_10k", "k5_ti", 5000.0, "k10_ti", 10000.0, "10k"),
        ("5k_to_half", "k5_ti", 5000.0, "mh_ti", 21097.5, "half_marathon"),
        ("5k_to_marathon", "k5_ti", 5000.0, "mf_ti", 42195.0, "marathon"),
        ("10k_to_half", "k10_ti", 10000.0, "mh_ti", 21097.5, "half_marathon"),
        ("10k_to_marathon", "k10_ti", 10000.0, "mf_ti", 42195.0, "marathon"),
        ("half_to_marathon", "mh_ti", 21097.5, "mf_ti", 42195.0, "marathon"),
    ]

    task_results: dict[str, dict] = {}
    marathon_mileage_strata: dict[str, dict[str, list]] = defaultdict(
        lambda: {"chasqui": [], "daniels": [], "riegel": [], "vickers_m1": [], "actual": [], "intervals": []}
    )

    for task_name, src_col, src_d, dst_col, dst_d, chasqui_key in tasks:
        chasqui_preds, chasqui_ivs = [], []
        daniels_preds, riegel_preds, vickers_m1_preds = [], [], []
        actuals = []
        vickers_actuals = []

        for row in rows:
            t_src = _flt(row, src_col)
            t_dst = _flt(row, dst_col)
            if t_src is None or t_dst is None or t_src <= 600 or t_dst <= 1200:
                continue
            # Basic sanity bounds on race times
            if not (1.5 <= src_d / t_src <= 6.5 and 1.5 <= dst_d / t_dst <= 6.2):
                continue

            typical_mi = _flt(row, "typical")
            weekly_km = typical_mi * 1.60934 if typical_mi and typical_mi > 0 else None
            # Approximate typical long run from weekly volume (typical recreational marathon build ~38-45%)
            longest_km = (
                min(34.0, max(10.0, weekly_km * 0.42))
                if weekly_km is not None
                else None
            )

            vdot = estimate_vdot(src_d, t_src)
            if vdot is None:
                continue
            abil = vdot_to_ability_score(vdot)
            if abil is None:
                continue

            # Consistency proxy from weekly mileage & tempo/sprint habits
            cons = 76.0 if weekly_km and weekly_km >= 55 else 68.0 if weekly_km and weekly_km >= 35 else 58.0
            est = _estimate_race_times(
                abil, abil, abil, abil, cons, weekly_km=weekly_km, longest_km=longest_km
            )
            parsed_iv = _parse_range_s(est[chasqui_key])
            if not parsed_iv:
                continue
            lo_s, hi_s, mid_s = parsed_iv

            daniels_s = _solve_daniels_race_seconds(vdot, dst_d)
            riegel_s = t_src * ((dst_d / src_d) ** 1.06)

            chasqui_preds.append(mid_s)
            chasqui_ivs.append((lo_s, hi_s))
            daniels_preds.append(daniels_s)
            riegel_preds.append(riegel_s)
            actuals.append(t_dst)

            m1_min = _flt(row, "model1_time")
            if dst_col == "mf_ti" and m1_min is not None and m1_min > 120:
                vickers_m1_preds.append(m1_min * 60.0)
                vickers_actuals.append(t_dst)

            # Mileage-stratified analysis on Half -> Marathon (the canonical marathon prediction task)
            if task_name == "half_to_marathon" and weekly_km is not None:
                if weekly_km < 40:
                    tier = "<40 km/w"
                elif weekly_km < 60:
                    tier = "40-60 km/w"
                elif weekly_km < 80:
                    tier = "60-80 km/w"
                else:
                    tier = ">=80 km/w"
                st = marathon_mileage_strata[tier]
                st["chasqui"].append(mid_s)
                st["daniels"].append(daniels_s)
                st["riegel"].append(riegel_s)
                st["actual"].append(t_dst)
                st["intervals"].append((lo_s, hi_s))
                if m1_min is not None and m1_min > 120:
                    st["vickers_m1"].append((m1_min * 60.0, t_dst))

        entry = {
            "chasqui_v2": _error_stats(chasqui_preds, actuals, chasqui_ivs),
            "daniels_pure": _error_stats(daniels_preds, actuals),
            "riegel_106": _error_stats(riegel_preds, actuals),
        }
        if vickers_m1_preds:
            entry["vickers_published_m1"] = _error_stats(vickers_m1_preds, vickers_actuals)
        task_results[task_name] = entry

    strata_summary = {}
    for tier in ("<40 km/w", "40-60 km/w", "60-80 km/w", ">=80 km/w"):
        st = marathon_mileage_strata.get(tier)
        if not st or not st["actual"]:
            continue
        item = {
            "chasqui_v2": _error_stats(st["chasqui"], st["actual"], st["intervals"]),
            "daniels_pure": _error_stats(st["daniels"], st["actual"]),
            "riegel_106": _error_stats(st["riegel"], st["actual"]),
        }
        if st["vickers_m1"]:
            item["vickers_published_m1"] = _error_stats(
                [p for p, _ in st["vickers_m1"]], [a for _, a in st["vickers_m1"]]
            )
        strata_summary[tier] = item

    return {
        "dataset": "Vickers & Vertosick (2016, BMC)",
        "total_runners": len(rows),
        "tasks": task_results,
        "half_to_marathon_by_mileage": strata_summary,
    }


# ---------------------------------------------------------------------------
# Pillar 2: CMU TRAP (ITRA & UTMB 2018) Trail Scaling & Finish-Time Benchmark
# ---------------------------------------------------------------------------


def _invert_trail_score_for_bracket(bracket_key: str, actual_eq_time_s: float) -> float:
    """Binary-search Chasqui's trail_score (10..99) whose midpoint matches actual_eq_time_s."""
    lo, hi = 12.0, 98.0
    for _ in range(28):
        mid = 0.5 * (lo + hi)
        est = estimate_trail_times(
            mid,
            trail_breakdown=None,
            weekly_climb=2200.0,
            longest_itra_eq_km=75.0,
        )
        parsed = _parse_range_s(est[bracket_key])
        pred_mid = parsed[2] if parsed else actual_eq_time_s
        if pred_mid > actual_eq_time_s:
            lo = mid  # higher score -> faster time
        else:
            hi = mid
    return 0.5 * (lo + hi)


def run_pillar2_trap_itra() -> dict:
    hist_path = DATA_DIR / "trap/history_matched_2018.csv"
    if not hist_path.exists():
        return {"skipped": True, "reason": f"Missing {hist_path}"}

    # Standard Chasqui ITRA brackets: (name, eq_km, min_eq, max_eq)
    brackets = [
        ("20k", 30.0, 24.0, 36.0),
        ("30k", 45.0, 38.0, 54.0),
        ("50k", 75.0, 64.0, 88.0),
        ("100k", 150.0, 128.0, 175.0),
    ]
    by_athlete: dict[str, list[dict]] = defaultdict(list)
    total_rows = 0
    valid_rows = 0

    with hist_path.open(encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            total_rows += 1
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
            # Filter corrupted timing outliers (< 3:15/km-eq or > 20:00/km-eq)
            if pace_eq_s < 195.0 or pace_eq_s > 1200.0:
                continue
            valid_rows += 1
            by_athlete[row["Name"].strip()].append(
                {
                    "date": row.get("Date", ""),
                    "race": row.get("Race", ""),
                    "dist_km": dist_km,
                    "elev_m": elev_m,
                    "eq_km": eq_km,
                    "time_s": t_s,
                    "pace_eq_s": pace_eq_s,
                }
            )

    # 1. Empirical same-athlete ITRA pace decay curve relative to 30 km-eq (20K/+1000m) and 75 km-eq (50K/+2500m)
    decay_bins = [
        ("30 km-eq (20K/+1k)", 24.0, 36.0),
        ("45 km-eq (30K/+1.5k)", 38.0, 54.0),
        ("75 km-eq (50K/+2.5k)", 64.0, 88.0),
        ("150 km-eq (100K/+5k)", 128.0, 175.0),
        ("270 km-eq (UTMB 170K/+10k)", 240.0, 300.0),
    ]
    ratios_vs_30: dict[str, list[float]] = defaultdict(list)
    for races in by_athlete.values():
        ref_30 = [r["pace_eq_s"] for r in races if 24.0 <= r["eq_km"] <= 36.0]
        if not ref_30:
            continue
        # Use best (fastest) 30 km-eq pace as athlete's speed anchor
        base_pace = min(ref_30)
        for label, lo_eq, hi_eq in decay_bins[1:]:
            matches = [r["pace_eq_s"] for r in races if lo_eq <= r["eq_km"] <= hi_eq]
            if matches:
                ratios_vs_30[label].append(min(matches) / base_pace)

    # Chasqui's actual bracket pace ratios relative to 30 km-eq (evaluated at reference trained trail runner score=65)
    ref_est = estimate_trail_times(65.0, weekly_climb=2200.0, longest_itra_eq_km=75.0)
    ref_30_pace = (_parse_range_s(ref_est["20k"]) or (0, 0, 1))[2] / 30.0
    chasqui_ref_mults = {
        "30 km-eq (20K/+1k)": 1.00,
        "45 km-eq (30K/+1.5k)": round(((_parse_range_s(ref_est["30k"]) or (0, 0, 1))[2] / 45.0) / ref_30_pace, 3),
        "75 km-eq (50K/+2.5k)": round(((_parse_range_s(ref_est["50k"]) or (0, 0, 1))[2] / 75.0) / ref_30_pace, 3),
        "150 km-eq (100K/+5k)": round(((_parse_range_s(ref_est["100k"]) or (0, 0, 1))[2] / 150.0) / ref_30_pace, 3),
    }
    empirical_decay = {}
    for label, _, _ in decay_bins[1:]:
        vals = ratios_vs_30.get(label, [])
        if vals:
            empirical_decay[label] = {
                "n_athletes": len(vals),
                "median_ratio_vs_30eq": round(statistics.median(vals), 3),
                "p25_ratio": round(_quantile(vals, 0.25), 3),
                "p75_ratio": round(_quantile(vals, 0.75), 3),
                "chasqui_base_mult": chasqui_ref_mults.get(label),
            }

    # 2. Same-athlete paired finish-time prediction:
    #    Use athlete's shorter reference race (20K or 30K or 50K bracket) -> predict longer ITRA bracket
    pair_specs = [
        ("20k_to_30k", ("20k", 30.0, 24.0, 36.0), ("30k", 45.0, 38.0, 54.0)),
        ("20k_to_50k", ("20k", 30.0, 24.0, 36.0), ("50k", 75.0, 64.0, 88.0)),
        ("30k_to_50k", ("30k", 45.0, 38.0, 54.0), ("50k", 75.0, 64.0, 88.0)),
        ("50k_to_100k", ("50k", 75.0, 64.0, 88.0), ("100k", 150.0, 128.0, 175.0)),
    ]
    pair_results = {}
    for pname, (src_key, src_std_eq, src_lo, src_hi), (dst_key, dst_std_eq, dst_lo, dst_hi) in pair_specs:
        c_preds, c_ivs = [], []
        lin_preds, riegel_preds, actuals = [], [], []
        for races in by_athlete.values():
            src_races = [r for r in races if src_lo <= r["eq_km"] <= src_hi]
            dst_races = [r for r in races if dst_lo <= r["eq_km"] <= dst_hi]
            if not src_races or not dst_races:
                continue
            # Use fastest reference race & fastest target race normalized to exact bracket km-eq
            src_r = min(src_races, key=lambda r: r["pace_eq_s"])
            dst_r = min(dst_races, key=lambda r: r["pace_eq_s"])
            src_norm_time = src_r["pace_eq_s"] * src_std_eq
            dst_norm_time = dst_r["pace_eq_s"] * dst_std_eq
            max_prior_eq = max(r["eq_km"] for r in races if r is not dst_r)

            # Invert Chasqui's own score from the athlete's reference race, then forecast target bracket
            inferred_score = _invert_trail_score_for_bracket(src_key, src_norm_time)
            est = estimate_trail_times(
                inferred_score,
                trail_breakdown=None,
                weekly_climb=2200.0,
                longest_itra_eq_km=min(120.0, max_prior_eq),
            )
            parsed_iv = _parse_range_s(est[dst_key])
            if not parsed_iv:
                continue
            lo_s, hi_s, mid_s = parsed_iv
            c_preds.append(mid_s)
            c_ivs.append((lo_s, hi_s))
            lin_preds.append(src_r["pace_eq_s"] * dst_std_eq)
            riegel_preds.append(src_norm_time * ((dst_std_eq / src_std_eq) ** 1.12))
            actuals.append(dst_norm_time)

        pair_results[pname] = {
            "chasqui_v2": _error_stats(c_preds, actuals, c_ivs),
            "naive_linear_itra": _error_stats(lin_preds, actuals),
            "riegel_112_itra": _error_stats(riegel_preds, actuals),
        }

    # 3. Real population finish-time quantiles per ITRA standard bracket (useful for calibrating 0-100 scale!)
    bracket_quantiles = {}
    for bkey, std_eq, lo_eq, hi_eq in brackets:
        times_h = [
            (r["pace_eq_s"] * std_eq) / 3600.0
            for races in by_athlete.values()
            for r in races
            if lo_eq <= r["eq_km"] <= hi_eq
        ]
        if times_h:
            bracket_quantiles[bkey] = {
                "n_finishes": len(times_h),
                "p10_h": round(_quantile(times_h, 0.10), 2),
                "p25_h": round(_quantile(times_h, 0.25), 2),
                "p50_h": round(_quantile(times_h, 0.50), 2),
                "p75_h": round(_quantile(times_h, 0.75), 2),
                "p90_h": round(_quantile(times_h, 0.90), 2),
            }

    return {
        "dataset": "CMU TRAP ITRA History 2018 (ricfog/TRAP-data)",
        "total_rows": total_rows,
        "valid_finishes": valid_rows,
        "unique_athletes": len(by_athlete),
        "empirical_pace_decay_vs_30eq": empirical_decay,
        "paired_bracket_predictions": pair_results,
        "population_bracket_quantiles_hours": bracket_quantiles,
    }


# ---------------------------------------------------------------------------
# Pillar 3: UCSD FitRec / EndoMondo Full-Pipeline Wearable Stress Test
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
                sv = float(spds[i]) / 3.6  # EndoMondo speed is km/h -> m/s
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


def run_pillar3_fitrec(max_runs_eval: int = 1200) -> dict:
    sample_path = DATA_DIR / "fitrec_running_sample.jsonl.gz"
    if not sample_path.exists():
        return {"skipped": True, "reason": f"Missing {sample_path}"}

    by_user: dict[str, list[dict]] = defaultdict(list)
    with gzip.open(sample_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            by_user[str(rec["userId"])].append(rec)

    # Prioritize users with longitudinal histories (>=3 runs), plus trail-containing users
    ordered_users = sorted(
        by_user.items(),
        key=lambda kv: (
            any(r.get("inferred_subtype") == "trail_run" for r in kv[1]),
            len(kv[1]),
        ),
        reverse=True,
    )

    profile_base = Profile().model_dump()
    rw = PRESETS["balanced_v1"]["road_weights"]
    tw = PRESETS["balanced_v1"]["trail_weights"]

    processed = 0
    crashes = 0
    guard_failures = 0
    crash_samples: list[str] = []
    guard_error_samples: list[str] = []
    hr_cleaned_runs = 0
    ss_vdot_road_ok = 0
    ss_vdot_road_total = 0
    ss_vdot_trail_ok = 0
    ss_vdot_trail_total = 0
    drift_ok = 0
    drift_total = 0

    cohort_final: dict[str, list[dict]] = defaultdict(list)
    road_deltas: list[float] = []
    trail_deltas: list[float] = []
    quality_scores: list[float] = []
    # Within-athlete fast hard effort consistency (compare prior prediction vs fast effort actual)
    hard_effort_5k_preds, hard_effort_5k_acts = [], []
    hard_effort_10k_preds, hard_effort_10k_acts = [], []

    users_eval = 0
    for uid, recs in ordered_users:
        if processed >= max_runs_eval:
            break
        recs.sort(key=lambda r: r["timestamp"][0])

        # Estimate athlete-specific max_hr conservatively from observed peak across their history
        user_hrs = [
            float(h)
            for r in recs
            for h in (r.get("heart_rate") or [])
            if h is not None and 120 <= float(h) <= 220
        ]
        est_max_hr = int(min(210, max(175, _quantile(user_hrs, 0.995) + 4))) if len(user_hrs) >= 50 else 190
        user_profile = {**profile_base, "max_hr": est_max_hr, "rest_hr": 56}

        prior = None
        road_n = 0
        trail_n = 0
        history_window: list[tuple[float, float, float, str]] = []  # (ts, km, elev_m, subtype)
        prev_ts = None
        user_ok_runs = 0

        for rec in recs:
            if processed >= max_runs_eval:
                break
            parsed = _fitrec_to_parsed(rec)
            if not parsed:
                continue
            processed += 1
            try:
                cal = calibrate(parsed, {}, user_profile)
                m = cal["metrics"]
                subtype = parsed["subtype"]
                # Refine trail classification using Chasqui's calibrated climb density
                if (m.get("climb_density_m_km") or 0.0) >= 28.0 and (m.get("elevation_gain_m") or 0.0) >= 150.0:
                    subtype = "trail_run"

                if cal["logs"][1]["applied"]:
                    hr_cleaned_runs += 1
                if subtype == "trail_run":
                    ss_vdot_trail_total += 1
                    if m.get("steady_state_vdot") is not None:
                        ss_vdot_trail_ok += 1
                else:
                    ss_vdot_road_total += 1
                    if m.get("steady_state_vdot") is not None:
                        ss_vdot_road_ok += 1
                if parsed["duration"] >= 1500:
                    drift_total += 1
                    if m.get("aerobic_decoupling_pct") is not None:
                        drift_ok += 1

                ts_now = parsed["start"]
                days_since = max(0.0, (ts_now - prev_ts) / 86400.0) if prev_ts is not None else None
                cutoff_6w = ts_now - 42 * 86400
                cutoff_90d = ts_now - 90 * 86400
                recent_6w = [h for h in history_window if h[0] >= cutoff_6w]
                recent_90d = [h for h in history_window if h[0] >= cutoff_90d]
                trail_90d = sum(1 for h in recent_90d if h[3] == "trail_run") + (1 if subtype == "trail_run" else 0)
                road_90d = sum(1 for h in recent_90d if h[3] != "trail_run") + (0 if subtype == "trail_run" else 1)

                dist_m = float(cal["distance"])
                dur_s = float(cal["duration"])
                dist_km = dist_m / 1000.0
                elev_m = float(m.get("elevation_gain_m") or 0.0)
                eq_km = dist_km + elev_m / 100.0

                # Check longitudinal hard-effort self-consistency BEFORE updating prior
                if prior is not None and user_ok_runs >= 4 and subtype != "trail_run":
                    hrr = m.get("hr_reserve_pct")
                    if hrr is not None and hrr >= 82.0:
                        if 4.7 <= dist_km <= 5.3:
                            iv = _parse_range_s(prior["estimated_race_times"]["5k"])
                            if iv:
                                hard_effort_5k_preds.append(iv[2])
                                hard_effort_5k_acts.append(dur_s * (5.0 / dist_km))
                        elif 9.5 <= dist_km <= 10.6:
                            iv = _parse_range_s(prior["estimated_race_times"]["10k"])
                            if iv:
                                hard_effort_10k_preds.append(iv[2])
                                hard_effort_10k_acts.append(dur_s * (10.0 / dist_km))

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
                    },
                }

                ev = score_local(dump({"data": pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
                try:
                    checked = guard(
                        ev,
                        prior,
                        trail_90d,
                        road_count=road_90d,
                        road_weights=rw,
                        trail_weights=tw,
                    )
                except ValueError as gexc:
                    guard_failures += 1
                    if len(guard_error_samples) < 5:
                        guard_error_samples.append(f"uid={uid} sub={subtype}: {gexc}")
                    continue

                ov = checked["overall_scores_update"]
                if prior is not None:
                    road_deltas.append(abs(ov["road_delta"]))
                    trail_deltas.append(abs(ov["trail_delta"]))
                quality_scores.append(checked["single_scores"]["quality_score"])
                prior = ov
                prev_ts = ts_now
                history_window.append((ts_now, dist_km, elev_m, subtype))
                if subtype == "trail_run":
                    trail_n += 1
                else:
                    road_n += 1
                user_ok_runs += 1
            except (ValueError, TypeError, KeyError, ZeroDivisionError, RuntimeError) as exc:
                crashes += 1
                if len(crash_samples) < 5:
                    crash_samples.append(f"uid={uid}: {type(exc).__name__}: {exc}")
                continue

        if prior is not None and user_ok_runs >= 1:
            users_eval += 1
            if road_n > 0 and trail_n > 0:
                profile_key = "dual"
            elif trail_n > 0:
                profile_key = "trail_only"
            else:
                profile_key = "road_only"
            cohort_final[profile_key].append(
                {
                    "uid": uid,
                    "runs": user_ok_runs,
                    "road_n": road_n,
                    "trail_n": trail_n,
                    "road_score": prior["road_ability_score"],
                    "trail_score": prior["trail_ability_score"],
                    "trail_aerobic": prior["trail_breakdown"]["aerobic_base"],
                    "trail_downhill": prior["trail_breakdown"]["downhill_control"],
                }
            )

    cohort_stats = {}
    for key in ("road_only", "trail_only", "dual"):
        items = cohort_final.get(key, [])
        if not items:
            continue
        r_scores = [x["road_score"] for x in items]
        t_scores = [x["trail_score"] for x in items]
        cohort_stats[key] = {
            "users": len(items),
            "total_runs": sum(x["runs"] for x in items),
            "road_score_p10_p50_p90": [
                round(_quantile(r_scores, 0.10), 1),
                round(_quantile(r_scores, 0.50), 1),
                round(_quantile(r_scores, 0.90), 1),
            ],
            "trail_score_p10_p50_p90": [
                round(_quantile(t_scores, 0.10), 1),
                round(_quantile(t_scores, 0.50), 1),
                round(_quantile(t_scores, 0.90), 1),
            ],
            "mean_road_score": round(statistics.fmean(r_scores), 1),
            "mean_trail_score": round(statistics.fmean(t_scores), 1),
        }

    return {
        "dataset": "UCSD FitRec / EndoMondo Running & Trail Sample",
        "users_evaluated": users_eval,
        "workouts_processed": processed,
        "pipeline_crashes": crashes,
        "guard_failures": guard_failures,
        "crash_samples": crash_samples,
        "guard_error_samples": guard_error_samples,
        "hr_cleaning_trigger_pct": round(hr_cleaned_runs / max(1, processed) * 100.0, 1),
        "steady_state_vdot_coverage_road_pct": round(ss_vdot_road_ok / max(1, ss_vdot_road_total) * 100.0, 1),
        "steady_state_vdot_coverage_trail_pct": round(ss_vdot_trail_ok / max(1, ss_vdot_trail_total) * 100.0, 1),
        "cardiac_drift_coverage_pct": round(drift_ok / max(1, drift_total) * 100.0, 1),
        "mean_abs_road_delta": round(statistics.fmean(road_deltas), 2) if road_deltas else 0.0,
        "mean_abs_trail_delta": round(statistics.fmean(trail_deltas), 2) if trail_deltas else 0.0,
        "quality_score_p10_p50_p90": [
            round(_quantile(quality_scores, 0.10), 1),
            round(_quantile(quality_scores, 0.50), 1),
            round(_quantile(quality_scores, 0.90), 1),
        ]
        if quality_scores
        else [],
        "cohorts": cohort_stats,
        "longitudinal_hard_effort_5k": _error_stats(hard_effort_5k_preds, hard_effort_5k_acts),
        "longitudinal_hard_effort_10k": _error_stats(hard_effort_10k_preds, hard_effort_10k_acts),
    }


# ---------------------------------------------------------------------------
# Report renderer
# ---------------------------------------------------------------------------


def _render_markdown(metrics: dict) -> str:
    lines = [
        "# Chasqui 离线公开数据集回测报告",
        "",
        f"> 生成时间：{metrics['generated_at']} ｜ 总耗时：{metrics['elapsed_s']:.1f}s",
        "",
    ]

    p1 = metrics.get("pillar1_vickers") or {}
    if p1 and not p1.get("skipped"):
        lines += [
            f"## 1. 路跑完赛预测与耐久性衰减回测（{p1['dataset']}，N={p1['total_runners']}）",
            "",
            "| 预测任务 | 模型 | N | MAE (分) | 中位误差 (分) | MAPE (%) | 均值偏差 (分, 正=偏保守/负=偏乐观) | 区间命中率 | r |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for tname, models in p1["tasks"].items():
            for mname, st in models.items():
                if not st.get("n"):
                    continue
                hit = f"{st['interval_hit_pct']}%" if "interval_hit_pct" in st else "—"
                lines.append(
                    f"| `{tname}` | **{mname}** | {st['n']} | {st['mae_min']} | {st['median_ae_min']} | "
                    f"{st['mape_pct']}% | {st['bias_min']:+.2f} | {hit} | {st['pearson_r']:.3f} |"
                )
        if p1.get("half_to_marathon_by_mileage"):
            lines += [
                "",
                "### 半马 → 全马按周跑量分层偏差（验证大众跑者耐久性衰减）",
                "",
                "| 周跑量分层 | 模型 | N | MAE (分) | MAPE (%) | 偏差 (分) | 区间命中率 |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
            ]
            for tier, models in p1["half_to_marathon_by_mileage"].items():
                for mname in ("chasqui_v2", "daniels_pure", "riegel_106", "vickers_published_m1"):
                    st = models.get(mname)
                    if not st or not st.get("n"):
                        continue
                    hit = f"{st['interval_hit_pct']}%" if "interval_hit_pct" in st else "—"
                    lines.append(
                        f"| {tier} | **{mname}** | {st['n']} | {st['mae_min']} | {st['mape_pct']}% | "
                        f"{st['bias_min']:+.2f} | {hit} |"
                    )
        lines.append("")

    p2 = metrics.get("pillar2_trap_itra") or {}
    if p2 and not p2.get("skipped"):
        lines += [
            f"## 2. 越野跨距离完赛缩放回测（{p2['dataset']}，{p2['valid_finishes']} 条有效完赛 / {p2['unique_athletes']} 位选手）",
            "",
            "### 同选手跨距离等强配速衰减（相对 30 km-eq / 20K+1000m）",
            "",
            "| 距离规格 | 同选手配对数 | 实测衰减中位数 (P25–P75) | Chasqui 预设基准倍率 |",
            "| --- | ---: | --- | ---: |",
        ]
        for label, st in p2["empirical_pace_decay_vs_30eq"].items():
            cm = f"{st['chasqui_base_mult']:.2f}" if st["chasqui_base_mult"] is not None else "—"
            lines.append(
                f"| {label} | {st['n_athletes']} | **{st['median_ratio_vs_30eq']:.3f}** "
                f"({st['p25_ratio']:.3f}–{st['p75_ratio']:.3f}) | {cm} |"
            )
        lines += [
            "",
            "### 同选手短距 → 长距越野完赛时间预测对比",
            "",
            "| 预测任务 | 模型 | N | MAE (分) | MAPE (%) | 偏差 (分) | 区间命中率 | r |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for pname, models in p2["paired_bracket_predictions"].items():
            for mname, st in models.items():
                if not st.get("n"):
                    continue
                hit = f"{st['interval_hit_pct']}%" if "interval_hit_pct" in st else "—"
                lines.append(
                    f"| `{pname}` | **{mname}** | {st['n']} | {st['mae_min']} | {st['mape_pct']}% | "
                    f"{st['bias_min']:+.2f} | {hit} | {st['pearson_r']:.3f} |"
                )
        lines.append("")

    p3 = metrics.get("pillar3_fitrec") or {}
    if p3 and not p3.get("skipped"):
        lines += [
            f"## 3. 真实穿戴时序全链路压测（{p3['dataset']}）",
            "",
            f"- 评估跑者数：**{p3['users_evaluated']}** ｜ 有效运动条数：**{p3['workouts_processed']}**",
            f"- 流水线异常数：**{p3['pipeline_crashes']}** ｜ `guard()` 护栏拒收数：**{p3['guard_failures']}**",
            f"- 心率清洗触发率：**{p3['hr_cleaning_trigger_pct']}%** ｜ 路跑稳态 VDOT 覆盖率：**{p3['steady_state_vdot_coverage_road_pct']}%** ｜ 越野稳态覆盖率：**{p3['steady_state_vdot_coverage_trail_pct']}%** ｜ 心率漂移覆盖率：**{p3['cardiac_drift_coverage_pct']}%**",
            f"- 演进平滑度：均值 `|road_delta|` = **{p3['mean_abs_road_delta']}**，均值 `|trail_delta|` = **{p3['mean_abs_trail_delta']}**",
            f"- 执行质量分分布（P10 / P50 / P90）：**{p3['quality_score_p10_p50_p90']}**",
            "",
            "| 用户形态分组 | 跑者数 | 总跑次 | 路跑分 P10 / P50 / P90 (均值) | 越野分 P10 / P50 / P90 (均值) |",
            "| --- | ---: | ---: | --- | --- |",
        ]
        for cname, st in p3["cohorts"].items():
            lines.append(
                f"| `{cname}` | {st['users']} | {st['total_runs']} | "
                f"{st['road_score_p10_p50_p90']} ({st['mean_road_score']}) | "
                f"{st['trail_score_p10_p50_p90']} ({st['mean_trail_score']}) |"
            )
        for tag, key in [("高强度 5K 自洽", "longitudinal_hard_effort_5k"), ("高强度 10K 自洽", "longitudinal_hard_effort_10k")]:
            st = p3.get(key) or {}
            if st.get("n"):
                lines.append(
                    f"- {tag}（N={st['n']}）：MAE **{st['mae_min']} min**，MAPE **{st['mape_pct']}%**，偏差 **{st['bias_min']:+.2f} min**"
                )
        lines.append("")

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Chasqui offline benchmark suite.")
    parser.add_argument("--fitrec-max-runs", type=int, default=1200, help="Max FitRec workouts to evaluate.")
    parser.add_argument("--only", choices=["all", "vickers", "trap", "fitrec"], default="all")
    parser.add_argument("--no-download", action="store_true", help="Skip auto-downloading missing local datasets.")
    args = parser.parse_args()

    if not args.no_download:
        ensure_datasets(only=args.only)

    t0 = time.time()
    metrics: dict = {"generated_at": datetime.now(UTC).isoformat(timespec="seconds")}

    if args.only in ("all", "vickers"):
        print("[1/3] Running Pillar 1: Vickers & Vertosick (2016) road durability benchmark...", flush=True)
        metrics["pillar1_vickers"] = run_pillar1_vickers()
    if args.only in ("all", "trap"):
        print("[2/3] Running Pillar 2: CMU TRAP ITRA/UTMB trail scaling benchmark...", flush=True)
        metrics["pillar2_trap_itra"] = run_pillar2_trap_itra()
    if args.only in ("all", "fitrec"):
        print(f"[3/3] Running Pillar 3: UCSD FitRec wearable stress test (max {args.fitrec_max_runs} runs)...", flush=True)
        metrics["pillar3_fitrec"] = run_pillar3_fitrec(max_runs_eval=args.fitrec_max_runs)

    metrics["elapsed_s"] = round(time.time() - t0, 2)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    md = _render_markdown(metrics)
    (REPORT_DIR / "benchmark_report.md").write_text(md, encoding="utf-8")
    (REPORT_DIR / "benchmark_metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n" + md)
    print(f"Saved report -> {(REPORT_DIR / 'benchmark_report.md').relative_to(ROOT)}")


if __name__ == "__main__":
    main()
