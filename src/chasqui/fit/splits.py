"""Distance splits on the watch timer, with a distance-weighted grade adjustment."""

import math

from chasqui.fit.features import gap_speed

SPLITS_VERSION = 3


def _strip_indoor_terminal_jump(points):
    """Return a non-mutating copy with impossible terminal treadmill calibration jumps stripped."""
    pts = [dict(p) for p in points]
    valid_idx = [i for i, p in enumerate(pts) if p.get("distance") is not None]
    checked = 0
    while len(valid_idx) >= 3 and checked < 3:
        checked += 1
        i_last, i_prev = valid_idx[-1], valid_idx[-2]
        d_last, d_prev = float(pts[i_last]["distance"]), float(pts[i_prev]["distance"])
        seg_dt = sum(max(0.0, float(_timer(p))) for p in pts[i_prev + 1 : i_last + 1])
        delta_d = d_last - d_prev
        if delta_d > max(50.0, 10.0 * max(1.0, seg_dt)) or delta_d < -5.0:
            est_spd = pts[i_last].get("speed") or pts[i_prev].get("speed") or 0.0
            pts[i_last]["distance"] = (d_prev + float(est_spd) * seg_dt) if (est_spd > 0 and seg_dt > 0) else None
            valid_idx.pop()
        else:
            break
    return pts


def _timer(point):
    return point.get("timer_dt", point["dt"])


def _distances(points, distance, scale):
    """Interpolate missing cumulative distance between observations in timer time."""
    last, first = 0.0, 0
    for i, point in enumerate(points):
        if point.get("distance") is None:
            continue
        end = max(last, min(distance, point["distance"] * scale))
        if i > first:
            interval = points[first : i + 1]
            seconds = sum(_timer(p) for p in interval)
            elapsed = 0.0
            for p in interval[:-1]:
                elapsed += _timer(p)
                yield last + (end - last) * elapsed / seconds if seconds else last
        yield end
        first, last = i + 1, end
    for _ in range(first, len(points)):
        yield last


def kilometer_splits(points, distance, subtype):
    if subtype == "treadmill_run" and points:
        points = _strip_indoor_terminal_jump(points)
    valid_dists = [p["distance"] for p in points if p.get("distance") is not None]
    recorded = max(valid_dists, default=0)
    if distance <= 0 or recorded <= 0:
        return []
    # Watches may calibrate the final indoor distance after recording the stream,
    # even when trailing pause samples carry distance=None.
    last_recorded = valid_dists[-1]
    ratio = distance / recorded
    calibrate_indoor = (
        subtype == "treadmill_run"
        and abs(last_recorded - recorded) <= max(1.0, recorded * 0.002)
        and 0.45 <= ratio <= 2.25
    )
    scale = ratio if calibrate_indoor else 1.0
    covered = distance if calibrate_indoor else min(distance, recorded)
    count = math.ceil(covered / 1000)
    sensors = (("hr", "avg_hr"), ("spm", "avg_cadence"), ("power", "avg_power_w"))
    buckets = [dict.fromkeys(("m", "sec", "gap_m", "graded_m", "rise", "fall"), 0.0) for _ in range(count)]
    has_alt = any(p.get("alt") is not None for p in points)
    previous = 0.0
    for p, end in zip(points, _distances(points, covered, scale), strict=True):
        advance = end - previous
        grade_factor = gap_speed(1.0, p.get("grade")) if p.get("alt") is not None else None
        cursor = previous
        while True:
            # At an exact boundary, waiting time belongs to the upcoming km.
            # After the final crossing it belongs to the last recorded split.
            index = min(int(cursor // 1000), count - 1)
            cut = min(end, (index + 1) * 1000.0)
            portion = cut - cursor
            share = portion / advance if advance else 1.0
            bucket = buckets[index]
            bucket["m"] += portion
            bucket["sec"] += _timer(p) * share
            if grade_factor is not None:
                bucket["gap_m"] += portion * grade_factor
                bucket["graded_m"] += portion
            bucket["rise"] += (p.get("rise") or 0.0) * share
            bucket["fall"] += (p.get("fall") or 0.0) * share
            # Across a long recording gap the clock can be known without sensor coverage.
            weight = min(p["dt"], _timer(p)) * share
            for key, _ in sensors:
                value = p.get(key)
                if value and weight:
                    bucket[key] = bucket.get(key, 0.0) + value * weight
                    bucket[key + "_s"] = bucket.get(key + "_s", 0.0) + weight
            if cut >= end:
                break
            cursor = cut
        previous = end

    result = []
    for km, b in enumerate(buckets, 1):
        if b["m"] <= 0:
            continue
        elapsed = b["sec"]
        # Apply the observed grade correction only to covered distance; unobserved grade is neutral.
        equivalent_m = b["gap_m"] + max(0.0, b["m"] - b["graded_m"])
        row = {
            "km": km,
            "distance_m": b["m"],
            "time_s": elapsed,
            "pace_s_km": elapsed * 1000 / b["m"],
            "avg_gap_s_km": elapsed * 1000 / equivalent_m if b["graded_m"] > 0 and equivalent_m > 0 else None,
            "elevation_gain_m": round(b["rise"], 1) if has_alt else None,
            "elevation_loss_m": round(b["fall"], 1) if has_alt else None,
            "is_partial": b["m"] < 980.0,
        }
        for key, field in sensors:
            if b.get(key + "_s"):
                value = b[key] / b[key + "_s"]
                row[field] = value if key == "hr" else round(value, 1)
            elif key != "power":
                row[field] = None
        result.append(row)
    return result
