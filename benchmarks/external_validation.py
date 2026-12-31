"""Out-of-sample checks for Chasqui. See reports/external_validation.md for the protocol."""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import math
import random
import re
import shutil
import statistics as st
import urllib.request
import zipfile
from collections import Counter, defaultdict, deque
from contextlib import closing
from datetime import date
from pathlib import Path

import compare_versions as bench

from chasqui.ai.local_algo import DEFAULT_PHYSIOLOGY_VARIANT, score_local
from chasqui.ai.schemas import SingleEvaluationOutput
from chasqui.config import Profile, dump
from chasqui.fit.calibration import calibrate
from chasqui.fit.features import estimate_vdot, vdot_to_ability_score
from chasqui.scoring.engine import guard

CACHE = Path(__file__).resolve().parent / "data" / "external"
CURRENT = DEFAULT_PHYSIOLOGY_VARIANT
DISTANCES = {"5k": 5000, "10k": 10000, "half_marathon": 21097.5, "marathon": 42195}
EIGER = [(2021, 66649, 79065), (2022, 79066, 88265), (2023, 88266, 99817)]


def fetch_inputs(dataset):
    revision = "d275327dba49d9f0afd5a614515b74ae949bbcd6"
    sources = {
        "road": {
            "nrcd-complete.zip": f"https://codeload.github.com/National-Running-Club-Database/national_running_club_database_public_dataset/zip/{revision}"
        },
        "trail": {
            f"eiger-{kind}-{event}.html": f"https://statistik.d-u-v.org/{kind}.php?event={event}&Language=EN"
            for _, shorter, longer in EIGER
            for event in (shorter, longer)
            for kind in ("eventdetail", "getresultevent")
        },
        "lab": {
            "malaga.zip": "https://physionet.org/static/published-projects/treadmill-exercise-cardioresp/"
            "treadmill-maximal-exercise-tests-from-the-exercise-physiology-and-human-performance-lab-of-the-university-of-malaga-1.0.1.zip"
        },
        "valencia": {
            f"valencia-{length}.pdf": f"https://www.rfeacontent.es/resultados/2023/ruta/{filename}.pdf"
            for length, filename in (("half", "mmaraton_valencia"), ("marathon", "maraton_valencia"))
        },
    }
    CACHE.mkdir(parents=True, exist_ok=True)
    for name, url in sources[dataset].items():
        target = CACHE / name
        if target.is_file():
            continue
        partial = target.with_suffix(target.suffix + ".part")
        with urllib.request.urlopen(url, timeout=90) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        if target.suffix == ".zip":
            with zipfile.ZipFile(partial) as archive:
                if archive.testzip() is not None:
                    raise ValueError(f"Incomplete archive for {name}")
        partial.replace(target)


def quantile(xs, q):
    ordered = sorted(xs)
    k = (len(ordered) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return ordered[lo] + (k - lo) * (ordered[hi] - ordered[lo])


def spearman(xs, ys):
    def ranks(values):
        groups = defaultdict(list)
        for order, i in enumerate(sorted(range(len(values)), key=values.__getitem__)):
            groups[values[i]].append(order)
        means = {v: st.mean(group) for v, group in groups.items()}
        return [means[v] for v in values]

    if len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    return round(st.correlation(ranks(xs), ranks(ys)), 3)


def summarize(obs, reference):
    """One independent athlete per task, paired bootstrap of absolute percentage error."""
    actual = [row["actual"] for row in obs]
    stats = {}
    for model in obs[0]["models"]:
        intervals = [row["models"][model] for row in obs]
        predictions = [v[2] for v in intervals]
        ci = [(v[0], v[1]) for v in intervals] if intervals[0][0] is not None else None
        stats[model] = bench._stats(predictions, actual, ci)
    diffs = [
        100
        * (abs(r["models"][CURRENT][2] - r["actual"]) - abs(r["models"][reference][2] - r["actual"]))
        / r["actual"]
        for r in obs
    ]
    rng = random.Random(20261227)
    boots = sorted(st.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(2000))
    return {
        "models": stats,
        "delta_mape_vs": reference,
        "delta_pp": round(st.fmean(diffs), 3),
        "delta_pp_ci95": [round(quantile(boots, p), 3) for p in (0.025, 0.975)],
    }


def point(value):
    return None, None, value


def cold_score(distance, duration, metrics, subtype, profile):
    packet = {
        "subtype": subtype,
        "distance_m": distance,
        "duration_s": duration,
        "metrics": metrics,
        "road_count_90d": 1,
        "trail_count_90d": 0,
        "profile": profile,
    }
    output = score_local(
        dump({"data": packet}), {"model": "balanced_v1", "physiology_variant": CURRENT}, SingleEvaluationOutput
    )
    return guard(output, None, 0, road_count=1)


def csv_member(z, name):
    (entry,) = [p for p in z.namelist() if Path(p).name == name]
    return list(csv.DictReader(io.TextIOWrapper(z.open(entry), encoding="utf-8-sig")))


def clock(s):
    return bench._parse_clock_s(s)


def race_observation(src, dst, src_seconds, actual, profile):
    sd, dd = DISTANCES[src], DISTANCES[dst]
    vdot = estimate_vdot(sd, src_seconds)
    ability = vdot_to_ability_score(vdot)
    models = {
        ver: bench._parse_range_s(bench._call_road(ver, ability, 58, None, None)[dst])
        for ver in (CURRENT, "v2.0")
    }
    models["Daniels"] = point(bench.solve_daniels_race_seconds(vdot, dd))
    models["Riegel"] = point(src_seconds * (dd / sd) ** 1.06)
    output = cold_score(sd, src_seconds, {}, "road_run", profile)
    overall = output["overall_scores_update"]
    models["cold_score"] = bench._parse_range_s(overall["estimated_race_times"][dst])
    return {
        "models": models,
        "actual": actual,
        "source_seconds": src_seconds,
        "score": overall["road_ability_score"],
        "quality": output["single_scores"]["quality_score"],
    }


def club_races():
    with zipfile.ZipFile(CACHE / "nrcd-complete.zip") as z:
        sports = {r["sport_id"]: r["sport_name"].lower() for r in csv_member(z, "sport.csv")}
        events = {
            r["running_event_id"]: r["event_name"].lower().replace(" ", "")
            for r in csv_member(z, "running_event.csv")
        }
        meets = {r["meet_id"]: r for r in csv_member(z, "meet.csv")}
        results = csv_member(z, "result.csv")
        revision = z.comment.decode()
    aliases = {
        "5000m": "5k",
        "5k": "5k",
        "10000m": "10k",
        "10k": "10k",
        "halfmarathon": "half_marathon",
        "marathon": "marathon",
    }
    races = defaultdict(list)
    sport_counts = Counter()
    for r in results:
        m = meets[r["meet_id"]]
        sport = sports[m["sport_id"]]
        key = aliases.get(events.get(r["running_event_id"]))
        if (
            not key
            or not r["athlete_id"]
            or not m["start_date"]
            or sport not in {"indoor track", "outdoor track", "road race"}
        ):
            continue
        elapsed = clock(r["result_time"])
        if not elapsed or not 1.5 <= DISTANCES[key] / elapsed <= 6.5 or r["athlete_id_2"]:
            continue
        start = date.fromisoformat(m["start_date"][:10])
        end = date.fromisoformat((m["end_date"] or m["start_date"])[:10])
        races[r["athlete_id"]].append((start, end, int(r["result_id"]), key, elapsed, sport))
        sport_counts[sport] += 1
    return races, revision, len(results), sport_counts


def road():
    races, revision, record_count, sport_counts = club_races()
    tasks = {}
    profile = Profile().model_dump()
    for src, sd in DISTANCES.items():
        for dst, dd in DISTANCES.items():
            if sd >= dd:
                continue
            obs = []
            for entries in races.values():
                srcs = [r for r in entries if r[3] == src]
                for target in sorted(r for r in entries if r[3] == dst and dd / r[4] <= 6.2):
                    earlier = [r for r in srcs if 1 <= (target[0] - r[1]).days <= 180]
                    if not earlier:
                        continue
                    source = max(earlier, key=lambda r: (r[1], r[0], -r[2]))
                    observation = race_observation(src, dst, source[4], target[4], profile)
                    observation["gap"] = (target[0] - source[1]).days
                    obs.append(observation)
                    break
            if obs:
                metrics = summarize(obs, "Riegel")
                metrics.update(
                    score_vs_future_speed_rho=spearman(
                        [r["score"] for r in obs], [dd / r["actual"] for r in obs]
                    ),
                    source_speed_vs_future_speed_rho=spearman(
                        [-r["source_seconds"] for r in obs], [-r["actual"] for r in obs]
                    ),
                    quality_range=[min(r["quality"] for r in obs), max(r["quality"] for r in obs)],
                    median_days=st.median(r["gap"] for r in obs),
                )
                tasks[f"{src}_to_{dst}"] = metrics
            else:
                tasks[f"{src}_to_{dst}"] = {"n": 0}
    return {
        "snapshot": revision,
        "records_in_export": record_count,
        "eligible_finishes": dict(sport_counts),
        "eligible_athletes": len(races),
        "tasks": tasks,
    }


def eiger_event(event_id):
    def contents(kind):
        return (CACHE / f"eiger-{kind}-{event_id}.html").read_text(encoding="utf8", errors="replace")

    detail = " ".join(html.unescape(re.sub("<[^>]+>", " ", contents("eventdetail"))).split())
    km = float(re.search(r"Length/Duration:\s*([\d.]+)\s*km", detail)[1])
    gain = float(re.search(r"Elevation gain/loss:\s*([\d.]+)\s*m", detail)[1])
    results = contents("getresultevent")
    records = {}
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", results, re.IGNORECASE | re.DOTALL):
        uid = re.search(r"getresultperson\.php\?runner=(\d+)", row)
        elapsed = re.search(r">\s*(\d+:\d\d:\d\d) h(?:&nbsp;|\s|<)", row)
        if uid and elapsed:
            assert uid[1] not in records
            records[uid[1]] = clock(elapsed[1])
    expected = int(re.search(r"Finishers:\s*</b></td>\s*<td>(\d+)", results)[1])
    if len(records) != expected:
        raise ValueError(f"Event {event_id} expected {expected} finishers, parsed {len(records)}")
    return records, km + gain / 100, {"id": event_id, "km": km, "ascent_m": gain, "finishers": expected}


def trail():
    all_rows, seen, editions = [], set(), []
    for year, shorter, longer in EIGER:
        src, sd, src_meta = eiger_event(shorter)
        dst, dd, dst_meta = eiger_event(longer)
        pairs = sorted((src.keys() & dst.keys()) - seen)
        for uid in pairs:
            source = src[uid] / sd * 75
            models = {}
            for ver in (CURRENT, "v2.0"):
                score = bench._invert_trail_score(ver, "50k", source, sd)
                iv = bench._parse_range_s(bench._call_trail(ver, score, 2200, sd)["100k"])
                models[ver] = tuple(s * dd / 150 for s in iv)
            models["linear"] = point(src[uid] * dd / sd)
            models["Riegel"] = point(source * 2**1.12 * dd / 150)
            all_rows.append({"models": models, "actual": dst[uid]})
        seen.update(pairs)
        editions.append({"source_year": year, "source": src_meta, "target": dst_meta, "new_pairs": len(pairs)})
    return {"editions": editions, **summarize(all_rows, "Riegel")}


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def lab_trial(samples, kg, age, profile):
    # One-second, backward-held readings for duration weighting. Never bridge a >10s gap.
    end = 720
    lookup = {int(r[0]): r[1:] for r in samples}
    ticks = []
    vo2win = deque(maxlen=30)
    peak = 0.0
    last_t = None
    points, distance = [], 0
    for t in range(max(lookup) + 1):
        if t in lookup:
            last_t = t
            speed, hr, vo2 = lookup[t]
        if last_t is None or t - last_t > 10:
            if t <= end:
                return None
            vo2win.clear()
            continue
        if t <= end:
            if speed is None or hr is None or not 30 <= hr <= 235:
                return None
            if t:
                distance += points[-1]["speed"]
            points.append(
                {
                    "time": t,
                    "dt": int(t > 0),
                    "speed": speed / 3.6,
                    "distance": distance,
                    "hr": hr,
                    "alt": None,
                    "lat": None,
                    "lon": None,
                    "spm": None,
                    "power": None,
                }
            )
        elif last_t > end and speed is not None and speed > 5 and vo2 is not None and vo2 > 0:
            vo2win.append(vo2)
            if len(vo2win) == 30:
                peak = max(peak, sum(vo2win) / 30 / kg)
        else:
            vo2win.clear()
        if t > end + 30 and speed is not None:
            ticks.append(speed)
    if (
        len(points) != end + 1
        or not ticks
        or peak <= 0
        or max(ticks) <= max(p["speed"] for p in points) * 3.6 + 0.01
    ):
        return None
    parsed = {
        "start": 0,
        "subtype": "treadmill_run",
        "raw_distance": distance,
        "duration": end,
        "elapsed": end,
        "samples": points,
        "laps": [],
    }
    out = {"vo2peak": peak, "speed": distance / end}
    inputs = (
        ("observed", parsed, profile),
        ("no_hr", {**parsed, "samples": [{**s, "hr": None} for s in points]}, profile),
        ("age_max_hr", parsed, {**profile, "max_hr": round(208 - 0.7 * age)}),
    )
    for label, activity, anchors in inputs:
        metrics = calibrate(activity, {}, anchors)["metrics"]
        result = cold_score(distance, end, metrics, "treadmill_run", anchors)
        overall, single = result["overall_scores_update"], result["single_scores"]
        out[label] = {
            "road": overall["road_ability_score"],
            "single": single["ability_score"],
            "quality": single["quality_score"],
            "vdot": metrics["effective_vdot"],
            "steady": metrics["steady_state_vdot"] is not None,
        }
    return out


def lab():
    with zipfile.ZipFile(CACHE / "malaga.zip") as z:
        info = {r["ID_test"]: r for r in csv_member(z, "subject-info.csv")}
        runs = defaultdict(list)
        (name,) = [n for n in z.namelist() if n.endswith("/test_measure.csv") or n == "test_measure.csv"]
        with z.open(name) as file:
            for r in csv.DictReader(io.TextIOWrapper(file, encoding="utf8")):
                test = r["ID_test"]
                if test.endswith("_1") and float(info[test]["Age"]) >= 18:
                    runs[test].append(tuple(number(r[k]) for k in ("time", "Speed", "HR", "VO2")))
    profile = Profile().model_dump()
    out = []
    for test, readings in runs.items():
        row = lab_trial(readings, float(info[test]["Weight"]), float(info[test]["Age"]), profile)
        if row:
            out.append(row)
    truth = [r["vo2peak"] for r in out]
    report = {
        "tests": len(info),
        "first_adult_tests": len(runs),
        "included": len(out),
        "fixed_max_hr": profile["max_hr"],
        "fixed_rest_hr": profile["rest_hr"],
        "prefix_speed_rho": spearman([r["speed"] for r in out], truth),
    }
    for label in ("observed", "no_hr", "age_max_hr"):
        scores = [r[label] for r in out]
        report[label] = {
            k + "_rho": spearman([s[k] for s in scores], truth) for k in ("road", "single", "vdot", "quality")
        }
        for k in ("road", "single", "quality"):
            report[label][k + "_p10_p50_p90"] = [
                round(quantile([s[k] for s in scores], p), 1) for p in (0.1, 0.5, 0.9)
            ]
        report[label]["steady_count"] = sum(s["steady"] for s in scores)
    rng = random.Random(20261227)
    pairs = list(zip([r["observed"]["road"] for r in out], truth, strict=True))
    bootstrap = []
    for _ in range(1000):
        sample = rng.choices(pairs, k=len(pairs))
        scores, labels = zip(*sample, strict=True)
        bootstrap.append(spearman(scores, labels))
    report["observed"]["road_rho_ci95"] = [round(quantile(bootstrap, p), 3) for p in (0.025, 0.975)]
    report["median_signed_road_change_without_hr"] = st.median(
        r["no_hr"]["road"] - r["observed"]["road"] for r in out
    )
    report["median_abs_road_change_without_hr"] = st.median(
        abs(r["observed"]["road"] - r["no_hr"]["road"]) for r in out
    )
    return report


def valencia_results(length):
    import pypdfium2 as pdfium  # Optional dependency for the federation's vector PDFs.

    short = length == "half"
    # PDF points, bottom-left origin. Columns are Nombre, Pais, Cat., T. Real.
    columns = (
        [(99.7, 260), (264.1, 284), (439.9, 482), (650, 695)]
        if short
        else [(95, 196), (197.6, 216), (305.2, 333), (655, 698)]
    )
    participants = defaultdict(list)
    timed = identifiable = 0
    path = CACHE / f"valencia-{length}.pdf"
    expected_digest = (
        "4c102ea79d32237ac68c8ac161887c9a61a21ee365397eb585bb088e3297c5a2"
        if short
        else "910d1c4cf12ff4a01e74260bda44328e21b0325d160d250ad5e62298493b773a"
    )
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected_digest:
            raise ValueError(f"{path.name} changed; recheck PDF column coordinates")
    with closing(pdfium.PdfDocument(path)) as doc:
        pages = len(doc)
        for i in range(pages):
            page = doc[i]
            textpage = page.get_textpage()
            for ri in range(26):
                y = 394.2 - ri * 12
                cells = [textpage.get_text_bounded(lo, y - 2.5, hi, y + 7.5).strip() for lo, hi in columns]
                name, country, category, net = cells
                if not re.fullmatch(r"\d:\d{2}:\d{2}", net):
                    continue
                timed += 1
                # Long adjacent cells can touch a column. Read the federation's country and
                # category tokens, including the marathon's abbreviated M-SENI / F-SENI.
                country_token = re.search(r"\b([A-Z]{3})$", country)
                category_token = re.search(r"[MF]-[A-Z0-9]+", category.upper())
                name = " ".join(name.casefold().split())
                if not country_token or not category_token or not all(name.partition(",")[::2]):
                    continue
                key = (name, country_token[1], category_token[0][:6])
                participants[key].append(clock(net))
                identifiable += 1
            textpage.close()
            page.close()
    if timed != (19500 if short else 26251):
        raise ValueError(f"Incomplete net-time column in {length} file: {timed}")
    return participants, {
        "pages": pages,
        "net_finishes": timed,
        "identified_rows": identifiable,
        "ambiguous_keys": sum(len(v) > 1 for v in participants.values()),
    }


def valencia_pairs():
    half, half_stats = valencia_results("half")
    full, full_stats = valencia_results("marathon")
    pairs = []
    matched = 0
    for key in sorted(half.keys() & full.keys()):
        if len(half[key]) != 1 or len(full[key]) != 1:
            continue
        matched += 1
        src, actual = half[key][0], full[key][0]
        if not (
            1.5 <= DISTANCES["half_marathon"] / src <= 6.5 and 1.5 <= DISTANCES["marathon"] / actual <= 6.2
        ):
            continue
        pairs.append((src, actual))
    if matched < 1000:
        raise ValueError(f"Unexpected match count {matched}, check PDF columns")
    return pairs, half_stats, full_stats, matched


def valencia():
    pairs, half_stats, full_stats, matched = valencia_pairs()
    profile = Profile().model_dump()
    obs = [race_observation("half_marathon", "marathon", src, actual, profile) for src, actual in pairs]
    report = summarize(obs, "Riegel")
    report.update(
        half=half_stats,
        marathon=full_stats,
        unique_matches=matched,
        score_vs_future_speed_rho=spearman([r["score"] for r in obs], [-r["actual"] for r in obs]),
        source_speed_vs_future_speed_rho=spearman(
            [-r["source_seconds"] for r in obs], [-r["actual"] for r in obs]
        ),
    )
    report["by_source_half"] = {}
    for label, low, high in [
        ("<90min", 0, 90),
        ("90-105min", 90, 105),
        ("105-120min", 105, 120),
        (">=120min", 120, 999),
    ]:
        group = [r for r in obs if low <= r["source_seconds"] / 60 < high]
        report["by_source_half"][label] = summarize(group, "Riegel")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=("road", "trail", "lab", "valencia"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--download", action="store_true", help="Fetch missing public source files into the ignored cache."
    )
    args = parser.parse_args()
    if args.download:
        fetch_inputs(args.dataset)
    metrics = {"road": road, "trail": trail, "lab": lab, "valencia": valencia}[args.dataset]()
    args.output.write_text(json.dumps(metrics, indent=2, ensure_ascii=False) + "\n")
    print(args.output)


if __name__ == "__main__":
    main()
