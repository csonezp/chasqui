"""Time-ordered running ability checks. Only the personal task reads a local database (read-only)."""

import argparse
import gzip
import hashlib
import importlib.util
import json
import math
import sqlite3
import statistics as st
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path

import external_validation as ext
from compare_versions import DATA_DIR, _fitrec_to_parsed, _flt, _parse_range_s, _read_xlsx_sheet1, _stats

from chasqui.ai.local_algo import score_local
from chasqui.ai.schemas import SingleEvaluationOutput
from chasqui.config import Profile, dump
from chasqui.fit.calibration import calibrate
from chasqui.scoring.engine import Engine, guard, load_history


class ReplayEngine(Engine):
    """Use production history windows and packet construction with in-memory, objective observations."""

    def metrics(self, run_id, item, config):
        return item["metrics"]


def workout(identity, stamp, subtype, distance, duration, elapsed, metrics):
    return {
        "activity_id": identity,
        "start_time_local": stamp,
        "start_time_utc": stamp,
        "title": "",
        "run_subtype": subtype,
        "calibrated_distance_m": distance,
        "moving_duration_s": duration,
        "elapsed_duration_s": elapsed,
        "metrics": metrics,
        "previous_output": None,
        **{
            key: metrics.get(key)
            for key in (
                "elevation_gain_m",
                "elevation_loss_m",
                "training_load",
                "best_mmp_vdot",
                "mmp_gap_speed_m_s",
                "avg_pace_s_per_km",
                "avg_hr",
                "hr_reserve_pct",
                "efficiency_factor",
                "aerobic_decoupling_pct",
            )
        },
    }


def replay(rows, scorer=score_local):
    history = [dict(row, previous_output=None) for row in rows]
    positions = {r["activity_id"]: i for i, r in enumerate(history)}
    loads = load_history(history)
    engine = ReplayEngine(None, None)
    config = {
        "provider": "local_algo",
        "provider_config": {"model": "balanced_v1"},
        "recalibrate": False,
        "profile": {"share_profile": False},
    }
    snapshots = []
    for row in history:
        packets, _, _, rw, tw = engine._prepare_chunk_inputs(
            None, [row["activity_id"]], history, positions, loads, config, False
        )
        (packet,) = packets
        output = scorer(dump({"data": packet}), config["provider_config"], SingleEvaluationOutput)
        result = guard(
            output,
            packet["prior"],
            packet["trail_count_90d"],
            road_count=packet["road_count_90d"],
            road_weights=rw,
            trail_weights=tw,
        )
        row["previous_output"] = result
        snapshots.append(result["overall_scores_update"])
    return snapshots


def flat_speed(points, heart_rate):
    """Median pace evidence from non-overlapping, stable one-minute outdoor windows."""
    if not points:
        return None
    start, end = points[0]["time"] + 300, points[-1]["time"] - 60
    windows = defaultdict(list)
    for p in points:
        if (
            start < p["time"] <= end
            and 0 < p["dt"] <= 5
            and p.get("hr")
            and p.get("grade") is not None
            and p.get("speed") is not None
        ):
            # dt describes the interval ending at this sample. Keep it inside the minute.
            bucket = math.ceil((p["time"] - start) / 60) - 1
            dt = min(p["dt"], p["time"] - (start + 60 * bucket))
            windows[bucket].append((dt, p["hr"], p["grade"], p["speed"]))
    speeds = []
    for values in windows.values():
        duration = sum(v[0] for v in values)
        if duration < 55:
            continue
        hr = sum(dt * h for dt, h, _, _ in values) / duration
        speed = sum(dt * s for dt, _, _, s in values) / duration
        if (
            speed >= 2
            and abs(hr - heart_rate) <= 5
            and sum(dt * abs(g) for dt, _, g, _ in values) / duration <= 0.01
            and sum(dt * (h - hr) ** 2 for dt, h, _, _ in values) / duration <= 4**2
            and sum(dt * (s - speed) ** 2 for dt, _, _, s in values) / duration <= (0.05 * speed) ** 2
        ):
            speeds.append(speed)
    return st.median(speeds) if len(speeds) >= 2 else None


def best_elapsed(points, distance):
    """Fastest elapsed time for an exact ground distance on the piecewise-linear FIT distance trace."""
    best = None
    ds, ts = [], []

    def scan():
        nonlocal best
        if not ds or ds[-1] - ds[0] < distance:
            return
        # A minimum has a recorded point at either end. Choose the latest start
        # and earliest finish on a constant-distance plateau, keeping pauses inside the window.
        for i, d in enumerate(ds):
            j = bisect_left(ds, d + distance, lo=i + 1)
            if j < len(ds):
                end = ts[j] - (ds[j] - d - distance) * (ts[j] - ts[j - 1]) / (ds[j] - ds[j - 1])
                best = end - ts[i] if best is None else min(best, end - ts[i])
            k = bisect_right(ds, d - distance, hi=i) - 1
            if k >= 0:
                start = ts[k] + (d - distance - ds[k]) * (ts[k + 1] - ts[k]) / (ds[k + 1] - ds[k])
                best = ts[i] - start if best is None else min(best, ts[i] - start)

    for point in points:
        d, t = point.get("distance"), point["time"]
        if d is None or (ds and not (0 < t - ts[-1] <= 60 and 0 <= d - ds[-1] <= 8.5 * (t - ts[-1]))):
            scan()
            ds, ts = [], []
        if d is not None:
            ds.append(d)
            ts.append(t)
    scan()
    return best


def personal(db, heart_rate, scorer=score_local):
    rows, observed = [], []
    bests = defaultdict(list)
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        query = """SELECT a.activity_id, a.start_time_local, a.start_time_utc, a.run_subtype, a.calibrated_distance_m,
                   a.moving_duration_s, a.elapsed_duration_s,
                   json_remove(m.metrics_json, '$.workout_feel', '$.workout_rpe'), a.full_series_path
                   FROM activities a JOIN activity_metrics m USING(activity_id)
                   WHERE m.is_current=1 AND a.status NOT IN ('ignored_short','conflict','error')
                   ORDER BY a.start_time_local, a.start_time_utc, a.activity_id"""
        for identity, stamp, utc_stamp, subtype, distance, duration, elapsed, metrics, series in con.execute(
            query
        ):
            row = workout(identity, stamp, subtype, distance, duration, elapsed, json.loads(metrics))
            row["start_time_utc"] = utc_stamp
            rows.append(row)
            if subtype == "road_run" and series and (db.parent / series).is_file():
                with gzip.open(db.parent / series, "rt") as f:
                    points = json.load(f)
                speed = flat_speed(points, heart_rate)
                if speed is not None:
                    observed.append((len(rows) - 1, date.fromisoformat(stamp[:10]), speed))
                for key in ("5k", "10k", "half_marathon"):
                    elapsed_best = best_elapsed(points, ext.DISTANCES[key])
                    if elapsed_best is not None:
                        bests[key].append(elapsed_best)
    if not rows:
        return {"activities": 0}
    snapshots = replay(rows, scorer)
    days = [date.fromisoformat(r["start_time_local"][:10]) for r in rows]
    pairs = []
    for index, day, speed in observed:
        # Freeze the forecast before the target day, even if two workouts share a date.
        prev = next((i for i in range(index - 1, -1, -1) if days[i] < day), None)
        if prev is not None:
            pairs.append((snapshots[prev]["road_ability_score"], speed, day.toordinal()))
    blocks = {}
    for label, values in [
        ("first_28d", [s for _, d, s in observed if (d - days[0]).days < 28]),
        ("last_28d", [s for _, d, s in observed if (days[-1] - d).days < 28]),
    ]:
        blocks[label] = {
            "n": len(values),
            "median_s_per_km": round(st.median(1000 / s for s in values), 1) if values else None,
        }
    return {
        "activities": len(rows),
        "subtypes": dict(Counter(r["run_subtype"] for r in rows)),
        "target_hr": heart_rate,
        "eligible_runs": len(observed),
        "prior_day_pairs": len(pairs),
        **blocks,
        "prior_score_vs_speed_rho": ext.spearman([p[0] for p in pairs], [p[1] for p in pairs]),
        "date_vs_speed_rho": ext.spearman([p[2] for p in pairs], [p[1] for p in pairs]),
        "first_road_score": snapshots[0]["road_ability_score"],
        "last_road_score": snapshots[-1]["road_ability_score"],
        "last_race_ranges": snapshots[-1]["estimated_race_times"],
        "best_outdoor_training": {
            key: {"activities": len(items), "elapsed_s": round(min(items), 1)} for key, items in bests.items()
        },
    }


def repeat_races(scorer=score_local, reference=None):
    """Four distinct official 5Ks per athlete: A and C are inputs; B and D are held-out results."""
    races, revision, _, _ = ext.club_races()
    observations, changes = [], []
    for results in races.values():
        runs = sorted(r for r in results if r[3] == "5k" and r[5] in {"indoor track", "outdoor track"})
        for start in range(len(runs) - 3):
            four = runs[start : start + 4]
            if not all(1 <= (b[0] - a[1]).days <= 90 for a, b in pairwise(four)):
                continue
            a, b, c, d = four
            rows = [
                workout(
                    str(r[2]), r[0].isoformat(), "road_run", 5000, r[4], r[4], {"segments": [], "splits": []}
                )
                for r in (a, c)
            ]
            first, latest = replay(rows, scorer)
            predicted = _parse_range_s(latest["estimated_race_times"]["5k"])
            models = {ext.CURRENT: predicted, "last_result": ext.point(c[4])}
            if reference:
                previous = replay(rows, reference)[-1]
                models["previous"] = _parse_range_s(previous["estimated_race_times"]["5k"])
            observations.append({"actual": d[4], "models": models})
            changes.append(
                (
                    latest["road_ability_score"] - first["road_ability_score"],
                    a[4] / c[4] - 1,
                    b[4] / d[4] - 1,
                    latest["road_ability_score"],
                    -d[4],
                    -c[4],
                )
            )
            break
    if not observations:
        return {"athletes": 0}
    score_diff, input_diff, actual_diff, score, speed, last_speed = zip(*changes, strict=True)
    return {
        "snapshot": revision,
        "athletes": len(changes),
        "target_d": ext.summarize(observations, "previous" if reference else "last_result"),
        "score_vs_future_speed_rho": ext.spearman(score, speed),
        "last_speed_vs_future_speed_rho": ext.spearman(last_speed, speed),
        "score_change_vs_future_change_rho": ext.spearman(score_diff, actual_diff),
        "last_speed_change_vs_future_change_rho": ext.spearman(input_diff, actual_diff),
        "score_direction_correct": sum(x * y > 0 for x, y in zip(score_diff, actual_diff, strict=True)),
        "score_ties": sum(x == 0 for x in score_diff),
        "finish_ties": sum(x == 0 for x in actual_diff),
    }


def summary_marathon(dataset, reference=None):
    if dataset == "valencia":
        pairs, _, _, _ = ext.valencia_pairs()
    else:
        pairs = []
        for row in _read_xlsx_sheet1(DATA_DIR / "vickers_vertosick_2016.xlsx"):
            half, full = _flt(row, "mh_ti"), _flt(row, "mf_ti")
            if (
                row.get("group", "").strip() == "3"
                and half
                and full
                and 1.5 <= 21097.5 / half <= 6.5
                and 1.5 <= 42195 / full <= 6.2
            ):
                pairs.append((half, full))
    if not pairs:
        raise ValueError(f"No eligible paired races in {dataset}")
    scorers = {ext.CURRENT: score_local}
    if reference:
        scorers["previous"] = reference
    observations = []
    for half, full in pairs:
        # Each runner starts with exactly one summary. No MMP, HR, or training volume is invented.
        rows = [
            workout("source", "2000-01-01", "road_run", 21097.5, half, half, {"segments": [], "splits": []})
        ]
        models = {"Riegel": ext.point(half * 2**1.06)}
        for label, scorer in scorers.items():
            (source,) = replay(rows, scorer)
            models[label] = _parse_range_s(source["estimated_race_times"]["marathon"])
        observations.append({"actual": full, "models": models, "half": half})
    comparator = "previous" if reference else "Riegel"
    out = ext.summarize(observations, comparator)
    slow = [r for r in observations if r["half"] >= 7200]
    if slow:
        out["half_at_least_2h"] = ext.summarize(slow, comparator)
    return out


def fitrec(path, scorer=score_local):
    users = defaultdict(list)
    profile = Profile().model_dump()  # Fixed max/rest HR: no future workout contributes to a runner's anchors.
    with gzip.open(path, "rt") as f:
        for line in f:
            rec = json.loads(line)
            parsed = _fitrec_to_parsed(rec)
            if not parsed:
                continue
            result = calibrate(parsed, {}, profile)
            metrics = result["metrics"]
            subtype = parsed["subtype"]
            if (metrics.get("climb_density_m_km") or 0) >= 28 and (metrics.get("elevation_gain_m") or 0) >= 150:
                subtype = "trail_run"
            stamp = datetime.fromtimestamp(parsed["start"], UTC).isoformat()
            users[rec["userId"]].append(
                workout(
                    str(rec["id"]),
                    stamp,
                    subtype,
                    result["distance"],
                    result["duration"],
                    parsed["elapsed"],
                    metrics,
                )
            )
    tasks = defaultdict(list)
    for uid, rows in users.items():
        rows.sort(key=lambda r: (r["start_time_utc"], r["activity_id"]))
        snaps = replay(rows, scorer)
        for i, row in enumerate(rows):
            if i < 4 or row["run_subtype"] == "trail_run" or (row["hr_reserve_pct"] or 0) < 82:
                continue
            previous = rows[i - 1]
            cutoff = datetime.fromisoformat(row["start_time_utc"]).timestamp()
            prev_start = datetime.fromisoformat(previous["start_time_utc"]).timestamp()
            if not prev_start + previous["elapsed_duration_s"] < cutoff <= prev_start + 42 * 86400:
                continue
            for key, lo, hi in [("5k", 4700, 5300), ("10k", 9400, 10600), ("half_marathon", 19500, 22000)]:
                if lo <= row["calibrated_distance_m"] <= hi:
                    iv = _parse_range_s(snaps[i - 1]["estimated_race_times"][key])
                    # The target is an elapsed training time, rescaled only within a narrow distance band.
                    actual = row["elapsed_duration_s"] * ext.DISTANCES[key] / row["calibrated_distance_m"]
                    tasks[key].append((uid, iv, actual))
    ids = sorted(r["activity_id"] for rows in users.values() for r in rows)
    results = {}
    for key, cases in tasks.items():
        stats = _stats(
            [iv[2] for _, iv, _ in cases],
            [actual for _, _, actual in cases],
            [(iv[0], iv[1]) for _, iv, _ in cases],
        )
        results[key] = {
            "runners": len({uid for uid, _, _ in cases}),
            **{k: stats[k] for k in ("n", "mae_min", "mape_pct", "bias_min", "hit_pct")},
        }
    return {
        "users": len(users),
        "activities": len(ids),
        "sorted_id_sha256": hashlib.sha256(",".join(ids).encode()).hexdigest(),
        "tasks": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=["personal", "fitrec", "repeat5k", "valencia", "vickers"])
    parser.add_argument("input", type=Path, nargs="?", help="Local Chasqui database or cached FitRec JSONL.GZ")
    parser.add_argument(
        "--heart-rate", type=int, default=145, help="Centre of the personal comparison window (bpm)"
    )
    parser.add_argument(
        "--reference", type=Path, help="Compare against score_local from a trusted local_algo.py revision"
    )
    args = parser.parse_args()
    reference = None
    if args.reference:
        spec = importlib.util.spec_from_file_location("reference_local_algo", args.reference)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        reference = module.score_local
    if args.task == "repeat5k":
        result = repeat_races(reference=reference)
    elif args.task in {"valencia", "vickers"}:
        result = summary_marathon(args.task, reference)
    elif args.input is None:
        parser.error("an input path is required for this task")
    elif args.task == "personal":
        result = personal(args.input, args.heart_rate)
        if reference:
            result = {"current": result, "reference": personal(args.input, args.heart_rate, reference)}
    else:
        result = fitrec(args.input)
        if reference:
            result = {"current": result, "reference": fitrec(args.input, reference)}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
