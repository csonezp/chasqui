"""Fit a course reference-time curve, then calibrate its scale on published single-race scores."""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import re
import statistics as st
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from chasqui.ai.physiology import (
    ITRA_REFIT_COEFFICIENTS,
    itra_refit_reference_seconds,
    itra_score_from_time,
    predict_single_itra_score,
)
from chasqui.config import atomic_write

CATALOG = ROOT / "benchmarks/data/itra_refit/china_courses.xlsx"
LABELS = ROOT / "benchmarks/fixtures/itra_scored_editions.json"
CATALOG_REV = "510d94401703b499086f1d79843a37b11a88e75f"
CATALOG_FILE = "表现分推导分析/2018-2023 ITRA 中国赛事数据.xlsx"
CATALOG_URL = (
    f"https://raw.githubusercontent.com/CtraPlatform/CTRA-Platform/{CATALOG_REV}/"
    + urllib.parse.quote(CATALOG_FILE)
)
CATALOG_SHA256 = "999cb660c819803e8410bd027ef9a2774e2ab29b3a91e2d0e1925cca2054f779"
# Reserve the cities / series used for true-score validation, including the private Beijing case.
RESERVED = re.compile(
    r"beijing|peking|西山|北京|moshikou|模式口|weihai|威海|kunyu|昆嵛|yantai|烟台|qingdao|青岛|jinshanling|金山岭|tsai.?gu|柴古|linhai|临海",
    re.IGNORECASE,
)
SPECIAL_FORMAT = re.compile(r"relay|stage|team|接力|多日|团队|团体|亲子|kids|family|virtual", re.IGNORECASE)


def seconds(clock):
    hour, minute, second = clock.split(":")
    h, m, s = int(hour), int(minute), float(second)
    if h < 0 or not 0 <= m < 60 or not 0 <= s < 60:
        raise ValueError(f"Invalid duration {clock!r}")
    return 3600 * h + 60 * m + s


def catalog_rows(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != CATALOG_SHA256:
        raise ValueError("Course archive differs from the pinned publication")
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        strings = [
            "".join(t.text or "" for t in node.findall(".//s:t", ns))
            for node in ET.fromstring(z.read("xl/sharedStrings.xml"))
        ]
        rows = ET.fromstring(z.read("xl/worksheets/sheet1.xml")).findall(".//s:row", ns)
    header = {}
    for row in rows:
        cells = {}
        for cell in row.findall("s:c", ns):
            value = cell.findtext("s:v", "", ns)
            cells[cell.get("r").rstrip("0123456789")] = strings[int(value)] if cell.get("t") == "s" else value
        if not header:
            header = cells
        else:
            yield {header[k]: v for k, v in cells.items()}


def training_courses(path):
    stats = collections.Counter()
    courses = {}
    for r in catalog_rows(path):
        stats["source_rows"] += 1
        name = r.get("race_name", "") + " " + r.get("race_group", "")
        if RESERVED.search(name) or SPECIAL_FORMAT.search(name):
            stats["reserved_or_special"] += 1
            continue
        try:
            d, g = float(r["distance"]), float(r["elevation_gain"])
            level, t = int(r["finisher_level"]), seconds(r["race_end_time"])
        except (KeyError, ValueError):
            stats["invalid_fields"] += 1
            continue
        if not (5 <= d <= 180 and 0 <= g <= min(15000, d * 250) and 50 <= level <= 1000 and 0 < t <= 72 * 3600):
            stats["outside_domain_or_missing"] += 1
            continue
        key = r["race_year_id"]
        if key in courses:
            stats["duplicate_id"] += 1
            continue
        courses[key] = (d, g, t * level / 1000)
    stats["training_courses"] = len(courses)
    return list(courses.values()), dict(stats)


def features(km, up):
    return math.log(km / 30), math.log1p(up / (100 * km))


def fit_geometry(courses):
    # Fixed Huber loss in log seconds; solve the two centered normal equations.
    points = [(*features(d, g), math.log(t)) for d, g, t in courses]
    weights = [1.0] * len(points)
    for _ in range(25):
        total = sum(weights)
        mx, my, mt = (sum(w * p[k] for w, p in zip(weights, points, strict=True)) / total for k in range(3))
        xx = xy = yy = xt = yt = 0.0
        for w, (x, y, t) in zip(weights, points, strict=True):
            x, y, t = x - mx, y - my, t - mt
            xx += w * x * x
            xy += w * x * y
            yy += w * y * y
            xt += w * x * t
            yt += w * y * t
        det = xx * yy - xy * xy
        b = (yy * xt - xy * yt) / det
        c = (xx * yt - xy * xt) / det
        a = mt - b * mx - c * my
        weights = [min(1.0, 0.15 / max(1e-12, abs(t - a - b * x - c * y))) for x, y, t in points]
    return [a, b, c]


def bound_score(value):
    return round(max(50, min(1000, value)))


def fit(courses, train_editions):
    coeff = fit_geometry(courses)
    # Each event group has one vote, regardless of the number of published finishers.
    offsets = []
    simple = []
    for e in train_editions:
        target = st.median(seconds(t) * score / 1000 for t, score in e["finish_scores"])
        km, gain = e["distance_km"], e["ascent_m"]
        offsets.append(math.log(target / itra_refit_reference_seconds(km, gain, coeff)))
        simple.append(target / (km + gain / 100))
    adjusted = [coeff[0] + st.median(offsets), *coeff[1:]]
    return {"catalog": coeff, "refit": adjusted, "simple_seconds_per_effort_km": st.median(simple)}


def peer_score(other_finishes, target_seconds):
    reference = st.median(seconds(clock) * score for clock, score in other_finishes)
    return bound_score(reference / target_seconds)


def within_edition_checks(editions):
    # This test needs already scored peers. Keep it out of blind course-to-course metrics.
    groups = collections.defaultdict(list)
    for e in editions:
        groups[e.get("edition_key", e["event"])].extend(e["finish_scores"])
    results = {}
    for name, finishes in groups.items():
        if len(finishes) < 2:
            continue
        errors = []
        for i, (clock, actual) in enumerate(finishes):
            pred = peer_score(finishes[:i] + finishes[i + 1 :], seconds(clock))
            errors.append(pred - actual)
        results[name] = {
            "n": len(errors),
            "mae": round(st.mean(map(abs, errors)), 2),
            "max_abs_error": max(map(abs, errors)),
        }
    return results


def evaluate(editions, params):
    groups = collections.defaultdict(lambda: collections.defaultdict(list))
    per_race = {}
    for e in editions:
        km, g = e["distance_km"], e["ascent_m"]
        predictions = []
        for clock, observed in e["finish_scores"]:
            t = seconds(clock)
            est = {
                "legacy": itra_score_from_time(km, g, t, score_model="legacy"),
                "simple": bound_score(1000 * params["simple_seconds_per_effort_km"] * (km + g / 100) / t),
                "catalog": bound_score(1000 * itra_refit_reference_seconds(km, g, params["catalog"]) / t),
                "refit": bound_score(1000 * itra_refit_reference_seconds(km, g, params["refit"]) / t),
                "wr_v2": itra_score_from_time(km, g, t, score_model="wr_v2"),
            }
            if "finisher_level" in e:
                est["cutoff_anchor"] = bound_score(e["finisher_level"] * 3600 * e["cutoff_hours"] / t)
            predictions.append({"observed": observed, "predictions": est, "time": clock})
            for mode, score in est.items():
                edition = e.get("edition_key", e["event"])
                groups[e["split"]][mode].append((edition, score - observed))
                if e["split"] != "fit":
                    groups["all_external_finishes"][mode].append((edition, score - observed))
        per_race[e["event"]] = predictions
    summary = {}
    for split, by_model in groups.items():
        summary[split] = {}
        for mode, pairs in by_model.items():
            by_race = collections.defaultdict(list)
            for event, error in pairs:
                by_race[event].append(error)
            summary[split][mode] = {
                "finishes": len(pairs),
                "events": len(by_race),
                "mae": round(st.mean(abs(x) for _, x in pairs), 2),
                "race_macro_mae": round(st.mean(st.mean(map(abs, err)) for err in by_race.values()), 2),
                "bias": round(st.mean(x for _, x in pairs), 2),
                "max_abs_error": max(abs(x) for _, x in pairs),
            }
    return {"summary": summary, "per_event": per_race}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--download", action="store_true", help="Download the fixed public course workbook if missing."
    )
    ap.add_argument("--output", type=Path)
    ap.add_argument(
        "--peer",
        action="append",
        nargs=2,
        metavar=("H:MM:SS", "SCORE"),
        help="Known single-race score and time from a different finisher of the identical course and edition (time first).",
    )
    ap.add_argument(
        "--estimate",
        nargs=3,
        metavar=("KM", "ASCENT_M", "H:MM:SS"),
        help="Score one finish without downloading training data.",
    )
    ap.add_argument(
        "--finisher-level",
        type=int,
        help="Published Finisher Level for the identical race edition and distance.",
    )
    ap.add_argument(
        "--cutoff", help="Total time limit H:MM:SS for the same course, for the separate cutoff comparison."
    )
    args = ap.parse_args()
    if args.peer and not args.estimate:
        ap.error("--peer requires --estimate")
    if (args.finisher_level is not None or args.cutoff is not None) and (
        not args.estimate or args.finisher_level is None or args.cutoff is None
    ):
        ap.error("--finisher-level and --cutoff must be supplied together with --estimate")
    if args.estimate:
        try:
            km, gain = map(float, args.estimate[:2])
            elapsed = seconds(args.estimate[2])
            if not math.isfinite(km) or not math.isfinite(gain) or km <= 0 or gain < 0 or elapsed <= 0:
                raise ValueError("distance and finish time must be positive; ascent must be non-negative")
            estimate = predict_single_itra_score(
                km * 1000,
                gain,
                elapsed,
                elapsed_duration_s=elapsed,
                is_race=True,
                score_model="course_refit_v1",
            )
            if estimate is None:
                raise ValueError("course too short for a trail race score")
            wr_est = predict_single_itra_score(
                km * 1000,
                gain,
                elapsed,
                elapsed_duration_s=elapsed,
                is_race=True,
                score_model="wr_v2",
            )
            scenario = {
                "legacy": itra_score_from_time(km, gain, elapsed, score_model="legacy"),
                "estimate": estimate["realized_score"],
                "method": estimate["estimate_method"],
                "wr_v2": wr_est["realized_score"] if wr_est else None,
                "wr_v2_range": [wr_est["range_low"], wr_est["range_high"]] if wr_est else None,
            }
            if args.peer:
                peers = [(clock, int(score)) for clock, score in args.peer]
                if any(seconds(clock) <= 0 or not 1 <= score <= 1000 for clock, score in peers):
                    raise ValueError("invalid peer time or race score")
                scenario["same_edition_peer"] = peer_score(peers, elapsed)
            if args.finisher_level is not None:
                limit = seconds(args.cutoff)
                if not 1 <= args.finisher_level <= 1000 or limit <= 0:
                    raise ValueError("invalid Finisher Level or total time limit")
                scenario["cutoff_sensitivity"] = bound_score(args.finisher_level * limit / elapsed)
        except ValueError as error:
            ap.error(str(error))
        print(json.dumps(scenario, indent=2))
        return
    if args.download and not CATALOG.exists():
        CATALOG.parent.mkdir(parents=True, exist_ok=True)
        mirror = f"https://cdn.jsdelivr.net/gh/CtraPlatform/CTRA-Platform@{CATALOG_REV}/" + urllib.parse.quote(
            CATALOG_FILE
        )
        for url in (CATALOG_URL, mirror):
            try:
                with urllib.request.urlopen(url, timeout=60) as resp:
                    payload = resp.read()
                if hashlib.sha256(payload).hexdigest() != CATALOG_SHA256:
                    raise ValueError("Unexpected course workbook checksum")
            except (OSError, ValueError):
                if url == mirror:
                    raise
                continue
            atomic_write(CATALOG, payload)
            break
    courses, counts = training_courses(CATALOG)
    editions = json.loads(LABELS.read_text())
    params = fit(courses, [e for e in editions if e["split"] == "fit"])
    if not all(
        math.isclose(a, b, abs_tol=1e-9, rel_tol=0)
        for a, b in zip(params["refit"], ITRA_REFIT_COEFFICIENTS, strict=True)
    ):
        raise ValueError("Refitted parameters differ from the packaged trial curve")
    result = {
        "catalog_counts": counts,
        "parameters": params,
        **evaluate(editions, params),
        "within_edition_peers": within_edition_checks(editions),
    }
    if args.output:
        args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "per_event"}, indent=2))


if __name__ == "__main__":
    main()
