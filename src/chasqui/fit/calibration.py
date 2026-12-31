import math
from collections import deque
from statistics import StatisticsError, correlation, mean, median

from chasqui.fit.features import _resolve_physiology, features, gap_speed
from chasqui.fit.splits import SPLITS_VERSION, _strip_indoor_terminal_jump, kilometer_splits
from chasqui.fit.treadmill import (
    apply_manual_treadmill_segments,
    apply_physio_warp,
    fit_treadmill_physio_warp,
)

CALIBRATION_VERSION = "2.0"


def haversine(first, second):
    lat1, lat2 = map(math.radians, (first["lat"], second["lat"]))
    delta = math.radians(second["lon"] - first["lon"])
    square = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta / 2) ** 2
    return 12742000 * math.asin(min(1, math.sqrt(square)))


def _point_effort(point):
    """Best available metabolic effort proxy for a sample: Power > GAP > Speed."""
    if point.get("power") and point["power"] > 20:
        return ("power", point["power"])
    if point.get("gap") and point["gap"] > 0.5:
        return ("gap", point["gap"])
    if point.get("speed") and point["speed"] > 0.5:
        return ("speed", point["speed"])
    return (None, None)


def _effort_maintained(pre, post):
    """Return True if metabolic effort in `post` is >= 95% of `pre` (not a slowdown or crest-to-descent)."""
    pre_grades = [p["grade"] for p in pre if p.get("grade") is not None]
    post_grades = [p["grade"] for p in post if p.get("grade") is not None]
    if len(pre_grades) >= 10 and len(post_grades) >= 10:
        pre_g, post_g = mean(pre_grades), mean(post_grades)
        # Transitioning from a climb (>= +2.5%) into a noticeably flatter/downhill grade (>= 4% drop)
        if pre_g >= 0.025 and pre_g - post_g >= 0.04:
            return False

    for key, floor in (("power", 20.0), ("gap", 0.5), ("speed", 0.5)):
        pre_vals = [p[key] for p in pre if p.get(key) and p[key] > floor]
        post_vals = [p[key] for p in post if p.get(key) and p[key] > floor]
        if len(pre_vals) >= len(pre) * 0.6 and len(post_vals) >= len(post) * 0.6:
            return median(post_vals) >= median(pre_vals) * 0.95
    return False


def _is_effort_surge(point, earlier, med_effort_by_kind):
    """Return True when `point` shows a real climb/power/speed surge justifying higher HR."""
    kind, val = _point_effort(point)
    if earlier is not None:
        e_kind, e_val = _point_effort(earlier)
        if e_kind and e_kind == kind and e_val > val * 1.18:
            return True
    elif kind and kind in med_effort_by_kind and val > med_effort_by_kind[kind] * 1.15:
        return True
    # Steep uphill climb (+6%+) naturally elevates HR even at slow ground speed
    return bool(point.get("grade") is not None and point["grade"] >= 0.06)


def _fit_kinetics_baseline(points, maximum, t0, duration_s):
    """Fit a simple 1st-order lagged effort -> HR baseline on the settled segment.

    Returns (eff_lag, a_coef, b_coef, resid_sd) or (None, None, None, None) when effort is absent.
    """
    n = len(points)
    if n < 60:
        return None, None, None, None
    pwr_ok = sum(1 for p in points if (p.get("power") or 0) > 20) >= n * 0.65
    spd_ok = sum(1 for p in points if (p.get("gap") or p.get("speed") or 0) > 0.5) >= n * 0.65
    if not (pwr_ok or spd_ok):
        return None, None, None, None

    eff_raw = [
        (p["power"] if (pwr_ok and (p.get("power") or 0) > 20) else (p.get("gap") or p.get("speed") or 0.0))
        for p in points
    ]
    tau = 45.0
    eff_lag = []
    x = eff_raw[0]
    for pt, val in zip(points, eff_raw):
        dt = max(0.0, min(10.0, float(pt.get("dt") or 0.0)))
        if dt > 0:
            x += (1.0 - math.exp(-dt / tau)) * (val - x)
        eff_lag.append(x)

    ref_start = 600.0 if duration_s >= 1000 else 180.0
    hr_cap = min(225, maximum + 15)
    eff_floor = 40.0 if pwr_ok else 1.5
    ref_idx = [
        i
        for i, pt in enumerate(points)
        if (pt["time"] - t0) >= ref_start
        and pt.get("hr") is not None
        and 35 < pt["hr"] <= hr_cap
        and eff_lag[i] > eff_floor
    ]
    if len(ref_idx) < 40:
        return eff_lag, None, None, None

    xs = [eff_lag[i] for i in ref_idx]
    ys = [points[i]["hr"] for i in ref_idx]
    mx, my = mean(xs), mean(ys)
    vx = sum((v - mx) ** 2 for v in xs)
    if vx > 1e-3:
        slope = sum((vx_ - mx) * (vy_ - my) for vx_, vy_ in zip(xs, ys)) / vx
        b_coef = max(0.04, min(0.30, slope)) if pwr_ok else max(8.0, min(40.0, slope))
        a_coef = my - b_coef * mx
    else:
        a_coef, b_coef = my, 0.0

    resids = [ys[k] - (a_coef + b_coef * xs[k]) for k in range(len(ref_idx))]
    med_r = median(resids)
    mad = median(abs(r - med_r) for r in resids)
    resid_sd = max(3.5, 1.4826 * mad)
    return eff_lag, a_coef, b_coef, resid_sd


def clean_heart(points, maximum, external_hr=False):
    """Detect & repair HR artifacts (dual-channel wrist fusion + kinetics reconstruction).

    - When an external chest strap is active and a distinct secondary wrist optical channel (`hr_wrist`)
      exists, dry-strap divergence verified against effort kinetics is seamlessly replaced with `hr_wrist`
      (tagged `hr_reconstructed = True`) instead of leaving gaps.
    - Remaining artifacts are masked (`hr = None`, `hr_masked = True`), while a kinetics-imputed `hr_filled`
      is preserved strictly for training-load continuity (never used for avg_hr, zones, or VO2max).
    - Returns total count of corrected samples (masked + wrist-reconstructed).
    """
    if not points:
        return 0
    invalid = set()
    replaced = set()
    window = deque()
    last_check = -float("inf")
    t0 = points[0]["time"]
    duration_s = points[-1]["time"] - t0
    hr_cap = min(225, maximum + 15)

    valid_hrs = [pt["hr"] for pt in points if pt.get("hr") and 35 < pt["hr"] <= hr_cap]
    run_med_hr = median(valid_hrs) if valid_hrs else None
    med_effort = {}
    for key, floor in (("power", 20.0), ("gap", 0.5), ("speed", 0.5)):
        vals = [pt[key] for pt in points if pt.get(key) and pt[key] > floor]
        if vals:
            med_effort[key] = median(vals)

    # Check if run is predominantly slow walking (< 1.8 m/s) to prevent false cadence-lock wipes on cooldown walks
    speeds_present = [pt["speed"] for pt in points if pt.get("speed") is not None and pt["speed"] > 0.2]
    is_slow_walk = bool(speeds_present and median(speeds_present) < 1.85)

    # Fit 1st-order lagged effort kinetics baseline when effort stream exists
    eff_lag, a_coef, b_coef, resid_sd = _fit_kinetics_baseline(points, maximum, t0, duration_s)

    # Detect active dual-channel HR (external strap + distinct built-in wrist optical channel)
    has_dual = False
    if external_hr:
        dual_diffs = [
            abs(pt["hr"] - pt["hr_wrist"])
            for pt in points
            if pt.get("hr") is not None and pt.get("hr_wrist") is not None
        ]
        if len(dual_diffs) >= 30 and sum(d >= 5 for d in dual_diffs) >= 10:
            has_dual = True

    # Phase 1: Dual-channel strap vs wrist optical cross-validation (replaces bad strap samples cleanly)
    if has_dual:
        for idx, pt in enumerate(points):
            hr = pt.get("hr")
            hr_w = pt.get("hr_wrist")
            if hr_w is None or not (35 < hr_w <= hr_cap):
                continue
            elapsed = pt["time"] - t0
            if hr is None or not (35 < hr <= hr_cap):
                pt["hr"] = hr_w
                pt["hr_reconstructed"] = True
                replaced.add(idx)
                continue
            if abs(hr - hr_w) >= 10:
                if a_coef is not None and eff_lag is not None:
                    pred = a_coef + b_coef * eff_lag[idx]
                    err_s = abs(hr - pred)
                    err_w = abs(hr_w - pred)
                    if err_s > err_w + 6 and err_s > max(10.0, 2.5 * resid_sd):
                        pt["hr"] = hr_w
                        pt["hr_reconstructed"] = True
                        replaced.add(idx)
                elif elapsed <= 720 and hr - hr_w >= 12:
                    pt["hr"] = hr_w
                    pt["hr_reconstructed"] = True
                    replaced.add(idx)

    # Phase 2: Out-of-range, acute opening jumps, and classic correlated cadence lock
    for index, point in enumerate(points):
        hr = point.get("hr")
        if hr is not None and not 35 < hr <= hr_cap:
            invalid.add(index)
        if hr and index and point["time"] - t0 < 180 and not is_slow_walk:
            prior = [pt["hr"] for pt in points[max(0, index - 8) : index] if pt.get("hr") and pt["hr"] > 35]
            if prior and hr > median(prior) + 35 and point["dt"] <= 5:
                invalid.add(index)
            if index >= 3 and prior and median(prior) - hr > 30:
                later = [
                    entry
                    for entry in points[index : index + 35]
                    if entry["time"] - point["time"] <= 30 and entry.get("hr")
                ]
                if len(later) >= 3 and median(entry["hr"] for entry in later) < median(prior) - 25:
                    cursor = index - 1
                    while cursor >= 0 and points[cursor].get("hr") and points[cursor]["hr"] > hr + 25:
                        if _is_effort_surge(point, points[cursor], med_effort):
                            break
                        invalid.add(cursor)
                        cursor -= 1

        # Correlated cadence lock check (60s rolling window): skip on genuine slow walking cooldowns
        pt_spd = point.get("speed")
        running_or_no_spd = (pt_spd is None) or (pt_spd >= 1.8)
        if (
            hr
            and running_or_no_spd
            and point.get("spm")
            and abs(hr - point["spm"]) <= 4
            and point["dt"] <= 10
        ):
            window.append(index)
        else:
            window.clear()
        while window and point["time"] - points[window[0]]["time"] > 60:
            window.popleft()
        if (
            len(window) >= 6
            and point["time"] - points[window[0]]["time"] >= 50
            and point["time"] - last_check >= 3
        ):
            last_check = point["time"]
            try:
                if (
                    correlation([points[pos]["hr"] for pos in window], [points[pos]["spm"] for pos in window])
                    >= 0.85
                ):
                    invalid.update(window)
            except StatisticsError:
                pass

    # Phase 3: Real-world PPG optical lock / dry-electrode strap artifact cleaning (runs >= 10 min)
    if duration_s >= 600 and run_med_hr is not None and not is_slow_walk:
        # 3a. Opening optical vasoconstriction / dry-strap drop-in (first 10 minutes):
        # Guarded by _effort_maintained (Power > GAP > Speed, rejecting climb->descent drops).
        best_settle = None
        best_drop = 0.0
        for idx, pt in enumerate(points):
            elapsed = pt["time"] - t0
            if elapsed < 120:
                continue
            if elapsed > 600:
                break
            if idx % 5 != 0:
                continue
            pre = [p for p in points[max(0, idx - 60) : idx] if p.get("hr") and p["time"] >= pt["time"] - 60]
            post = [
                p
                for p in points[idx : min(len(points), idx + 90)]
                if p.get("hr") and p["time"] <= pt["time"] + 90
            ]
            if len(pre) < 20 or len(post) < 30:
                continue
            pre_hr = median(p["hr"] for p in pre)
            post_hr = median(p["hr"] for p in post)
            drop = pre_hr - post_hr
            if drop < 12:
                continue
            if _effort_maintained(pre, post):
                post_spread = max(p["hr"] for p in post) - min(p["hr"] for p in post)
                if post_spread <= 18 and drop > best_drop:
                    best_drop = drop
                    best_settle = (idx, post_hr)

        if best_settle is not None:
            settle_idx, settled_hr = best_settle
            for i in range(settle_idx):
                pt = points[i]
                hr = pt.get("hr")
                if hr is None or i in invalid or i in replaced:
                    continue
                if hr > settled_hr + 7 or (pt.get("spm") and abs(hr - pt["spm"]) <= 6 and hr > settled_hr + 4):
                    invalid.add(i)

        # 3b. Kinetics-residual opening overshoot check (only when effort slope b_coef > 0 is identified
        # and outside climbs, so a constant-descent reference cannot falsely flag an opening climb)
        if a_coef is not None and b_coef is not None and b_coef > 0 and eff_lag is not None:
            for idx, pt in enumerate(points):
                elapsed = pt["time"] - t0
                if elapsed < 60:
                    continue
                if elapsed > 600:
                    break
                if idx in invalid or idx in replaced or not pt.get("hr"):
                    continue
                near_climb = any(
                    points[j].get("grade") is not None and points[j]["grade"] >= 0.05
                    for j in range(max(0, idx - 30), min(len(points), idx + 31))
                )
                if (pt.get("speed") or 0) >= 1.8 and not near_climb and not _is_effort_surge(pt, None, med_effort):
                    pred = a_coef + b_coef * eff_lag[idx]
                    if pt["hr"] - pred >= max(16.0, 3.5 * resid_sd):
                        invalid.add(idx)

        # 3c. Isolated acute optical spikes (>= 16 bpm above surrounding 30s median without effort/climb surge)
        for idx, pt in enumerate(points):
            if idx in invalid or not pt.get("hr"):
                continue
            neighbors = [
                points[j]["hr"]
                for j in range(max(0, idx - 15), min(len(points), idx + 16))
                if j != idx and j not in invalid and points[j].get("hr")
            ]
            if len(neighbors) >= 10:
                local_med = median(neighbors)
                if pt["hr"] - local_med >= 16 and not _is_effort_surge(pt, None, med_effort):
                    invalid.add(idx)

    # Apply masking & populate kinetics-imputed hr_filled strictly for training load continuity
    for idx, pt in enumerate(points):
        if idx in invalid:
            pt["hr"] = None
            pt["hr_masked"] = True
            if a_coef is not None and eff_lag is not None:
                pt["hr_filled"] = round(max(60.0, min(float(maximum), a_coef + b_coef * eff_lag[idx])), 1)
        elif pt.get("hr") is not None:
            pt["hr_filled"] = pt["hr"]

    return len(invalid | replaced)


def _has_structured_laps(lap_details, laps):
    if not laps or len(laps) <= 1:
        return False
    if not lap_details:
        # Legacy synthetic parsed dict with bare (start, end) tuples -> honor explicit laps if valid
        return any(end > start for start, end in laps)
    triggers = {item.get("trigger", "") for item in lap_details}
    intensities = {item.get("intensity", "") for item in lap_details if item.get("intensity")}
    # Pure auto-distance laps (e.g. every 1km active + session_end) are NOT structured workout phases
    return not (triggers.issubset({"distance", "session_end", ""}) and len(intensities) <= 1)


def reconcile_treadmill_stream(points, target_distance_m, *, duration_s=None, lap_details=None):
    """Proportionally reconstruct true treadmill distance, 1Hz speed, GAP, stride & laps from calibrated total.

    Handles all three Garmin treadmill calibration patterns:
    1. Watch 'Calibrate & Save' updated `session.total_distance`, leaving record distance/speed unscaled.
    2. Watch firmware overwrote only the last record's distance (creating a terminal teleport/rollback).
    3. Watch scaled `record.distance` but left `record.speed` (and stride) at uncalibrated wrist guesses.
    """
    info = {
        "applied": False,
        "dist_scale": 1.0,
        "speed_scale": 1.0,
        "raw_stream_m": None,
        "terminal_jump_stripped": False,
    }
    if not points or not target_distance_m or target_distance_m <= 0:
        return info

    target_d = float(target_distance_m)
    before_tail = [pt.get("distance") for pt in points[-3:]]
    cleaned = _strip_indoor_terminal_jump(points)
    jump_stripped = [pt.get("distance") for pt in cleaned[-3:]] != before_tail
    if jump_stripped:
        for i in range(max(0, len(points) - 3), len(points)):
            points[i]["distance"] = cleaned[i].get("distance")
    info["terminal_jump_stripped"] = jump_stripped

    valid_dists = [float(pt["distance"]) for pt in points if pt.get("distance") is not None]
    stream_dist = max(valid_dists) if valid_dists else 0.0
    info["raw_stream_m"] = round(stream_dist, 1) if stream_dist > 0 else None

    dist_scale = 1.0
    if stream_dist > 0 and abs(target_d - stream_dist) > stream_dist * 0.005:
        cand = target_d / stream_dist
        if 0.45 <= cand <= 2.25:
            dist_scale = cand
            for pt in points:
                if pt.get("distance") is not None:
                    pt["distance"] = float(pt["distance"]) * dist_scale

    # Determine whether `points` is a full-rate stream (vs downsampled overview) before integrating speed
    total_dt = sum(max(0.0, float(pt.get("timer_dt", pt.get("dt", 0.0)))) for pt in points)
    speed_dt = sum(
        max(0.0, float(pt.get("timer_dt", pt.get("dt", 0.0))))
        for pt in points
        if pt.get("speed") is not None and float(pt["speed"]) > 0
    )
    speed_dist = sum(
        float(pt["speed"]) * max(0.0, float(pt.get("timer_dt", pt.get("dt", 0.0))))
        for pt in points
        if pt.get("speed") is not None and float(pt["speed"]) > 0
    )
    ref_dur = float(duration_s) if duration_s and duration_s > 0 else total_dt
    is_full_stream = ref_dur > 0 and total_dt >= ref_dur * 0.80 and speed_dt >= total_dt * 0.70

    speed_scale = 1.0
    if is_full_stream and speed_dist > 0:
        if abs(target_d - speed_dist) > target_d * 0.005:
            cand_s = target_d / speed_dist
            if 0.45 <= cand_s <= 2.25:
                speed_scale = cand_s
    elif dist_scale != 1.0:
        # Downsampled overview series or sparse speed stream: reuse exact distance calibration factor
        speed_scale = dist_scale

    if speed_scale != 1.0:
        for pt in points:
            if pt.get("speed") is not None:
                pt["speed"] = float(pt["speed"]) * speed_scale
            if pt.get("gap") is not None:
                pt["gap"] = float(pt["gap"]) * speed_scale
            if pt.get("stride_mm") is not None:
                pt["stride_mm"] = float(pt["stride_mm"]) * speed_scale
    elif dist_scale != 1.0:
        for pt in points:
            if pt.get("stride_mm") is not None:
                pt["stride_mm"] = float(pt["stride_mm"]) * dist_scale

    # If speed stream is absent but calibrated distance stream exists, derive instantaneous speed from distance
    if speed_dt == 0 and stream_dist > 0:
        prev_d = None
        for pt in points:
            d = pt.get("distance")
            dt = float(pt.get("timer_dt", pt.get("dt", 0.0)))
            if d is not None and prev_d is not None and dt > 0:
                spd = (float(d) - prev_d) / dt
                if 0.3 <= spd <= 8.5:
                    pt["speed"] = spd
                    if pt.get("gap") is not None:
                        pt["gap"] = spd
            if d is not None:
                prev_d = float(d)

    # If distance stream was completely missing on an indoor FIT, integrate scaled speed into cumulative distance
    if stream_dist == 0 and speed_dist > 0 and is_full_stream:
        cum = 0.0
        for pt in points:
            dt = max(0.0, float(pt.get("timer_dt", pt.get("dt", 0.0))))
            if pt.get("speed") is not None and float(pt["speed"]) > 0 and dt > 0:
                cum += float(pt["speed"]) * dt
            pt["distance"] = min(target_d, cum)

    # Proportionally scale uncalibrated lap distances so structured workout blocks align with total distance
    if lap_details:
        lap_sum = sum(float(lap["distance_m"]) for lap in lap_details if lap.get("distance_m"))
        if lap_sum > 0 and abs(target_d - lap_sum) > lap_sum * 0.005:
            lap_scale = target_d / lap_sum
            if 0.45 <= lap_scale <= 2.25:
                for lap in lap_details:
                    if lap.get("distance_m") is not None:
                        lap["distance_m"] = round(float(lap["distance_m"]) * lap_scale, 2)

    info["dist_scale"] = round(dist_scale, 4)
    info["speed_scale"] = round(speed_scale, 4)
    info["applied"] = bool(jump_stripped or dist_scale != 1.0 or speed_scale != 1.0)
    return info


def calibrate(parsed, summary, profile):
    points = [point.copy() for point in parsed["samples"]]
    lap_details = [dict(lap) for lap in (parsed.get("lap_details") or [])]
    logs = []
    session_meta = dict(parsed.get("session_meta") or {})
    device_profile = parsed.get("device_profile") or {}
    external_hr = session_meta.get("hr_source") == "external_strap"
    actual_type = summary.get("subtype") or parsed["subtype"]

    def log(step, count, detail, before=None, after=None):
        logs.append(
            {
                "step": step,
                "version": CALIBRATION_VERSION,
                "applied": bool(count),
                "affected_ratio": round(count / max(1, len(points)), 4),
                "detail": detail,
                "before": before,
                "after": after,
            }
        )

    raw = parsed["raw_distance"]
    official = summary.get("distance_m")
    duration = parsed["duration"] or summary.get("duration_s") or 0
    raw_tread_speeds = None
    raw_tread_strides = None
    raw_tread_powers = None
    tread_info = None
    treadmill_cal_meta = None
    if actual_type == "treadmill_run":
        raw_tread_speeds = [pt.get("speed") for pt in points]
        raw_tread_strides = [pt.get("stride_mm") for pt in points]
        raw_tread_powers = [pt.get("power") for pt in points]
        distance = (
            float(official)
            if raw and official and abs(official - raw) > raw * 0.005
            else float(raw or official or 0)
        )
        tread_info = reconcile_treadmill_stream(
            points,
            distance,
            duration_s=duration,
            lap_details=lap_details,
        )
        if tread_info["applied"]:
            eff_scale = tread_info["speed_scale"] if tread_info["speed_scale"] != 1.0 else tread_info["dist_scale"]
            before_m = tread_info["raw_stream_m"] or raw
            jump_note = "（已剔除末尾跳变点）" if tread_info["terminal_jump_stripped"] else ""
            log(
                "distance",
                len(points),
                f"跑步机校准还原：按总距比例 ×{eff_scale:.3f} 重算每秒配速、步幅与分段{jump_note}",
                before_m,
                distance,
            )
        else:
            log("distance", 0, "跑步机轨迹与校准总距一致，无需缩放", raw, distance)
    else:
        scale = official / raw if raw and official and abs(official - raw) > raw * 0.01 else 1.0
        distance = raw * scale if raw else (official or 0)
        if scale != 1.0:
            for point in points:
                for key in ("speed", "distance", "stride_mm"):
                    if point.get(key) is not None:
                        point[key] *= scale
            for lap in lap_details:
                if lap.get("distance_m") is not None:
                    lap["distance_m"] = round(float(lap["distance_m"]) * scale, 2)
        log("distance", len(points) if scale != 1 else 0, "以官方校准距离对齐", raw, distance)

    # Compute GPS speed smoothing & elevation/grade/GAP first so HR anomaly detection
    # can compare true metabolic effort (Power / Strava GAP / slope) instead of raw flat speed.
    anchor = None
    speeds = deque()
    jumps = 0
    for point in points:
        if point["lat"] is not None and point["lon"] is not None:
            elapsed = point["time"] - anchor["time"] if anchor else 0
            if anchor and elapsed > 0 and haversine(anchor, point) / elapsed > 8.5:
                point["lat"] = point["lon"] = point["speed"] = None
                jumps += 1
            else:
                anchor = point
        while speeds and point["time"] - speeds[0][0] > 5:
            speeds.popleft()
        if point["speed"] is not None:
            speeds.append((point["time"], point["speed"]))
            point["speed"] = median(value for _, value in speeds)

    altitudes = [pt["alt"] for pt in points]
    has_alt = any(value is not None for value in altitudes)
    base = grade_anchor = grade = None
    for index, point in enumerate(points):
        point["rise"] = point["fall"] = 0
        if point["alt"] is not None:
            level = mean(value for value in altitudes[max(0, index - 3) : index + 4] if value is not None)
            point["alt"] = level
            if base is None:
                base = level
            if abs(level - base) >= 2.5:
                point["rise"], point["fall"] = max(0, level - base), max(0, base - level)
                base = level
            travelled = point["distance"]
            if travelled is not None:
                if grade_anchor is None:
                    grade_anchor = (travelled, level)
                    grade = 0.0
                elif travelled - grade_anchor[0] >= 50:
                    grade = (level - grade_anchor[1]) / (travelled - grade_anchor[0])
                    grade_anchor = (travelled, level)
        # On flat/barometer-less runs (e.g. treadmill), treat grade as 0.0 so GAP equals speed
        point["grade"] = grade if point["alt"] is not None else (0.0 if not has_alt else None)
        point["gap"] = gap_speed(point["speed"], point["grade"])

    # Prefer explicit user max_hr (when non-default or accompanied by zones/LTHR); otherwise device_profile
    effective_rest_hr, effective_max_hr, _, _ = _resolve_physiology(profile, device_profile)
    hr_cleaned_count = clean_heart(points, effective_max_hr, external_hr=external_hr)
    hr_reconstructed_count = sum(1 for pt in points if pt.get("hr_reconstructed"))
    hr_cleaned_ratio = round(hr_cleaned_count / max(1, len(points)), 4)

    # Apply treadmill-specific post-HR calibration:
    # 1. Manual segment speed calibration (user override) if provided in summary
    # 2. Pure-automatic physiological-prior hinged warp to correct nonlinear wrist drift at fast speeds
    if actual_type == "treadmill_run" and points:
        manual_cfg = summary.get("treadmill_calibration")
        before_m = (tread_info or {}).get("raw_stream_m") or raw
        jump_note = "（已剔除末尾跳变点）" if (tread_info or {}).get("terminal_jump_stripped") else ""
        manual_applied = False
        if (
            isinstance(manual_cfg, dict)
            and manual_cfg.get("mode") in {"distance_segments", "time_segments"}
            and manual_cfg.get("segments")
        ):
            try:
                manual_res = apply_manual_treadmill_segments(
                    points,
                    manual_cfg,
                    default_distance_m=distance,
                    raw_speeds=raw_tread_speeds,
                    raw_strides=raw_tread_strides,
                    raw_powers=raw_tread_powers,
                    lap_details=lap_details,
                )
            except (ValueError, TypeError):
                manual_res = {"applied": False}
            if manual_res.get("applied"):
                manual_applied = True
                distance = float(manual_res["distance_m"])
                for point in points:
                    point["gap"] = gap_speed(point["speed"], point["grade"])
                for pkey in ("avg_power_w", "normalized_power_w", "max_power_w"):
                    session_meta.pop(pkey, None)
                mode_label = "按距离分段" if manual_res["mode"] == "distance_segments" else "按时间平台"
                seg_n = len(manual_res["segments"])
                logs[0] = {
                    "step": "distance",
                    "version": CALIBRATION_VERSION,
                    "applied": True,
                    "affected_ratio": 1.0,
                    "detail": (
                        f"跑步机手动分段校准（{mode_label}，共 {seg_n} 段）："
                        f"已按实设时速重建每秒配速、步幅、功率与分段"
                    ),
                    "before": before_m,
                    "after": distance,
                }
                treadmill_cal_meta = {
                    "mode": manual_res["mode"],
                    "method": manual_res["mode"],
                    "distance_m": distance,
                    "raw_stream_m": before_m,
                    "segments": manual_res["segments"],
                }

        if not manual_applied:
            warp = fit_treadmill_physio_warp(
                points,
                distance,
                raw_speeds=raw_tread_speeds,
                rest_hr=effective_rest_hr,
                max_hr=effective_max_hr,
            )
            if warp.get("applied"):
                apply_physio_warp(
                    points,
                    distance,
                    warp,
                    raw_speeds=raw_tread_speeds,
                    raw_strides=raw_tread_strides,
                    raw_powers=raw_tread_powers,
                    lap_details=lap_details,
                )
                # Keep gentle 5s median smoothing on speed while preserving exact integrated distance
                smooth_q = deque()
                for point in points:
                    while smooth_q and point["time"] - smooth_q[0][0] > 5:
                        smooth_q.popleft()
                    if point["speed"] is not None:
                        smooth_q.append((point["time"], point["speed"]))
                        point["speed"] = median(value for _, value in smooth_q)
                    point["gap"] = gap_speed(point["speed"], point["grade"])
                for pkey in ("avg_power_w", "normalized_power_w", "max_power_w"):
                    session_meta.pop(pkey, None)
                logs[0] = {
                    "step": "distance",
                    "version": CALIBRATION_VERSION,
                    "applied": True,
                    "affected_ratio": 1.0,
                    "detail": (
                        f"跑步机生理先验纠偏：识别高速段非线性漂移（拐点 {warp['hinge_kmh']:.1f} km/h，"
                        f"斜率 ×{warp['slope_k']:.2f}，心率拟合 RMSE {warp['base_rmse']:.1f}→{warp['opt_rmse']:.1f} bpm），"
                        f"重建每秒配速、步幅、功率与分段{jump_note}"
                    ),
                    "before": before_m,
                    "after": distance,
                }
                treadmill_cal_meta = {
                    "mode": "auto",
                    "method": "auto_physio",
                    "raw_stream_m": before_m,
                    **warp,
                }
            else:
                treadmill_cal_meta = {
                    "mode": "auto",
                    "method": "auto_linear",
                    "dist_scale": (tread_info or {}).get("dist_scale", 1.0),
                    "speed_scale": (tread_info or {}).get("speed_scale", 1.0),
                    "raw_stream_m": before_m,
                }
    if hr_reconstructed_count:
        hr_detail = (
            f"双路心率交叉校验：以腕式光电无损修复 {hr_reconstructed_count} 秒胸带漂移段，"
            f"其余异常段已掩蔽并保留动力学负荷插补"
        )
    elif hr_cleaned_count:
        hr_detail = "结合功率/GAP 动力学模型掩蔽开跑传感器漂移、尖峰与锁步频段，并插补负荷"
    else:
        hr_detail = "心率序列与地形/功率动力学匹配，未检测到锁步频或传感器漂移"
    log("heart_rate", hr_cleaned_count, hr_detail)
    log("gps", jumps, "过滤跳点；有效速度取 5 秒中值")
    log("elevation", sum(value is not None for value in altitudes), "7 点平滑、2.5m 滞回、50m 坡度（Strava 经验 GAP）")

    hint = None
    if (
        actual_type == "road_run"
        and distance >= 3000
        and sum(pt["rise"] for pt in points) * 1000 / distance > 25
    ):
        hint = "suspected_trail_run"
    elif points and not any(pt["lat"] is not None for pt in points):
        cadences = [pt["spm"] for pt in points if pt["spm"]]
        if cadences and max(cadences) - min(cadences) < 25:
            hint = "indoor_treadmill"
    log("subtype", len(points) if hint else 0, hint or "未见明显误标")

    segments = []
    laps = parsed.get("laps") or []
    use_lap_groups = _has_structured_laps(lap_details, laps)
    typical = median([pt["speed"] for pt in points if pt["speed"]] or [0])
    typical_hr = median([pt["hr"] for pt in points if pt["hr"]] or [0])
    lap_index = 0

    for point in points:
        while use_lap_groups and lap_index + 1 < len(laps) and point["time"] > laps[lap_index][1]:
            lap_index += 1
        fraction = (point["time"] - parsed["start"]) / max(duration, 1)
        speed = point["speed"] or 0
        intense_hr = typical_hr and point["hr"] and point["hr"] >= typical_hr + 12 and speed > typical * 1.08
        if use_lap_groups and lap_index < len(lap_details) and lap_details[lap_index].get("intensity") in {
            "warmup",
            "cooldown",
            "rest",
            "recovery",
        }:
            raw_int = lap_details[lap_index]["intensity"]
            phase = "warmup" if raw_int == "warmup" else "cooldown" if raw_int == "cooldown" else "recovery"
        elif (speed > typical * 1.23 and typical) or intense_hr:
            phase = "interval"
        elif fraction < 0.16 and speed < typical * 0.93:
            phase = "warmup"
        elif fraction > 0.84 and speed < typical * 0.93:
            phase = "cooldown"
        else:
            phase = "main"
        point["phase"] = phase
        group = lap_index if use_lap_groups else phase
        if not segments or segments[-1]["group"] != group:
            segments.append(
                {"group": group, "type": phase, "start_s": point["time"] - parsed["start"], "duration_s": 0}
            )
        segments[-1]["duration_s"] += point["dt"]

    # Drop degenerate sub-10s micro-segments unless it's the only segment
    if len(segments) > 1:
        segments = [seg for seg in segments if seg["duration_s"] >= 10] or segments[:1]
    log(
        "segments",
        len(points) if segments else 0,
        "结构化计圈分段" if use_lap_groups else "按配速与心率阶跃自动切分训练阶段",
        None,
        len(segments),
    )

    splits = kilometer_splits(points, distance, actual_type)
    metrics = features(
        points,
        distance,
        duration,
        profile,
        segments,
        splits,
        session_meta=session_meta,
        device_profile=device_profile,
        hr_cleaned_ratio=hr_cleaned_ratio,
        subtype=actual_type,
        lap_details=lap_details,
    )
    metrics["splits_version"] = SPLITS_VERSION
    metrics["workout_steps"] = parsed.get("workout_steps", [])
    if treadmill_cal_meta is not None:
        metrics["treadmill_calibration"] = treadmill_cal_meta
    hr_ratio = sum(pt["dt"] for pt in points if pt["hr"]) / max(1, duration)
    grade_letter = "A" if hr_ratio >= 0.85 and anchor else "B" if hr_ratio >= 0.5 or anchor else "C"
    step = max(1, math.ceil(len(points) / 1500))
    overview = points[::step]
    if points and overview[-1] is not points[-1]:
        overview.append(points[-1])
    return {
        "distance": distance,
        "duration": duration,
        "subtype": actual_type,
        "grade": grade_letter,
        "logs": logs,
        "metrics": metrics,
        "series": overview,
        "full_series": points,
    }
