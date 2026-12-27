import itertools
import math
from bisect import bisect_right
from collections import deque
from statistics import mean, median, pstdev

# Empirical HR-based GAP cost curve (Strava 2017):
# Accounts for real-world downhill eccentric braking (minimum ~0.88 around -10%, >= 1.00 steeper than -18%).
_STRAVA_GAP_KNOTS = (
    (-0.35, 1.40),
    (-0.30, 1.25),
    (-0.24, 1.11),
    (-0.18, 1.00),
    (-0.14, 0.92),
    (-0.10, 0.88),
    (-0.06, 0.90),
    (-0.03, 0.94),
    (0.00, 1.00),
    (0.03, 1.10),
    (0.06, 1.23),
    (0.10, 1.44),
    (0.15, 1.74),
    (0.20, 2.09),
    (0.25, 2.50),
    (0.30, 2.95),
    (0.35, 3.45),
)

# Standard recreational running economy bridge from physiological VO2max to Daniels VDOT race equivalent.
VO2MAX_TO_VDOT_FACTOR = 0.915


def weighted(points, key):
    valid = [(point[key], point["dt"]) for point in points if point.get(key) is not None and point["dt"] > 0]
    duration = sum(weight for _, weight in valid)
    return sum(value * weight for value, weight in valid) / duration if duration else None


def gap_speed(speed, grade):
    """Strava-style empirical HR-based Grade Adjusted Speed (m/s)."""
    if speed is None or grade is None:
        return None
    if grade == 0:
        return speed
    slope = max(-0.35, min(0.35, grade))
    for (x0, y0), (x1, y1) in itertools.pairwise(_STRAVA_GAP_KNOTS):
        if slope <= x1:
            t = (slope - x0) / (x1 - x0)
            return speed * (y0 + t * (y1 - y0))
    return speed * _STRAVA_GAP_KNOTS[-1][1]


def efficiency(points):
    paired = [pt for pt in points if pt.get("hr") and pt.get("gap") is not None]
    heart, speed = weighted(paired, "hr"), weighted(paired, "gap")
    return speed * 60 / heart if heart and speed is not None else None


def time_halves(points):
    halfway = sum(pt["dt"] for pt in points) / 2
    first, second = [], []
    elapsed = 0
    for point in points:
        left = min(point["dt"], max(0, halfway - elapsed))
        if left:
            first.append({**point, "dt": left})
        if point["dt"] > left:
            second.append({**point, "dt": point["dt"] - left})
        elapsed += point["dt"]
    return first, second


def vo2_from_speed_m_per_min(velocity_m_min):
    """Daniels & Gilbert (1979) metabolic oxygen cost of running (mL/kg/min)."""
    return -4.60 + 0.182258 * velocity_m_min + 0.000104 * velocity_m_min**2


def sustainable_vo2_fraction(minutes):
    """Daniels & Gilbert (1979) maximal sustainable VO2max fraction for race duration."""
    return 0.8 + 0.1894393 * math.exp(-0.012778 * minutes) + 0.2989558 * math.exp(-0.1932605 * minutes)


def estimate_vdot(distance, duration):
    if distance <= 0 or duration < 60:
        return None
    minutes = duration / 60
    velocity = distance / minutes
    oxygen = vo2_from_speed_m_per_min(velocity)
    fraction = sustainable_vo2_fraction(minutes)
    return max(0.0, oxygen / fraction)


def estimate_submax_vdot(gap_m_per_s, hr_reserve_pct, duration_s, race_vdot=None):
    """Upright-offset HRR submaximal VDOT estimate (Swain & Leutholtz 1997 / Cunha 2011).

    Accounts for the ~14% HRR upright running baseline offset above supine resting HR so easy
    aerobic runs are not artificially penalized relative to threshold efforts.
    """
    if gap_m_per_s is None or hr_reserve_pct is None or duration_s < 720:
        return None
    hrr = hr_reserve_pct / 100.0
    eff_hrr = (hrr - 0.14) / 0.86
    if not 0.42 <= eff_hrr <= 0.98:
        return None
    vo2 = vo2_from_speed_m_per_min(gap_m_per_s * 60.0)
    if vo2 <= 12.0:
        return None
    phys_vo2max = 3.5 + (vo2 - 3.5) / eff_hrr
    submax = phys_vo2max * VO2MAX_TO_VDOT_FACTOR
    # Only enforce a soft sanity ceiling against implausible optical glitches (never choke easy runs to 1.22x!)
    if race_vdot is not None and hrr >= 0.85:
        submax = min(submax, race_vdot * 1.15)
    return max(15.0, min(85.0, submax))


def vdot_to_ability_score(vdot):
    """Calibrated piecewise-smooth mapping from effective VDOT to 0-100 ability scale.

    Anchors: VDOT 25 -> 20, 35 -> 40, 45 -> 60, 50 -> 70, 55 -> 80, 62 -> 90, 72 -> 98.
    """
    if vdot is None:
        return None
    knots = [
        (15.0, 5.0),
        (25.0, 20.0),
        (35.0, 40.0),
        (45.0, 60.0),
        (50.0, 70.0),
        (55.0, 80.0),
        (62.0, 90.0),
        (72.0, 98.0),
        (85.0, 100.0),
    ]
    if vdot <= knots[0][0]:
        return knots[0][1]
    for (x0, y0), (x1, y1) in itertools.pairwise(knots):
        if vdot <= x1:
            t = (vdot - x0) / (x1 - x0)
            return round(y0 + t * (y1 - y0), 1)
    return 100.0


def _resolve_physiology(profile, device_profile):
    """Resolve effective physiological anchors.

    - `max_hr` is a stable biological constant: trust user profile if customized, else FIT device_profile.
    - `rest_hr` evolves with aerobic fitness: prefer per-activity FIT `rest_hr` when valid.
    - `threshold_hr` (LTHR): prefer user profile, else FIT (normalized if FIT had stale max_hr).
    """
    device_profile = device_profile or {}
    user_custom_max = bool(
        profile.get("zones")
        or profile.get("threshold_hr")
        or (profile.get("max_hr") and profile["max_hr"] != 190)
    )
    max_hr = (
        int(profile["max_hr"])
        if user_custom_max
        else int(device_profile.get("max_hr") or profile.get("max_hr") or 190)
    )

    dev_rest = device_profile.get("rest_hr")
    if dev_rest and 30 <= dev_rest <= max_hr - 30:
        rest_hr = int(dev_rest)
    else:
        rest_hr = int(profile.get("rest_hr") or 60)

    lthr = profile.get("threshold_hr")
    if not lthr and device_profile.get("threshold_hr"):
        dev_lthr = float(device_profile["threshold_hr"])
        dev_max = device_profile.get("max_hr")
        if dev_max and abs(dev_max - max_hr) > 5:
            dev_lthr = dev_lthr * (max_hr / float(dev_max))
        lthr = round(dev_lthr)

    zones = profile.get("zones") or []
    if not zones and device_profile.get("hr_zone_bounds"):
        dev_bounds = device_profile["hr_zone_bounds"]
        if len(dev_bounds) == 4 and dev_bounds[-1] < max_hr:
            zones = dev_bounds
    if not zones:
        zones = [rest_hr + (max_hr - rest_hr) * ratio for ratio in (0.60, 0.70, 0.80, 0.90)]

    return rest_hr, max_hr, lthr, zones


def _normalized_power(points):
    """Coggan 30-second rolling average fourth-power Normalized Power (NP) on active running samples."""
    win = deque()
    win_sum = 0.0
    fourth_sum = 0.0
    count = 0
    for pt in points:
        pwr = pt.get("power")
        if pwr is None or pwr <= 20 or pt["dt"] <= 0:
            continue
        win.append((pt["time"], pwr))
        win_sum += pwr
        while win and pt["time"] - win[0][0] > 30:
            win_sum -= win.popleft()[1]
        if win and pt["time"] - win[0][0] >= 25:
            avg30 = win_sum / len(win)
            fourth_sum += avg30**4
            count += 1
    return (fourth_sum / count) ** 0.25 if count >= 10 else None


def _banister_trimp(points, rest_hr, max_hr):
    """Banister (1991) exponential HRR TRIMP using kinetics-imputed HR for masked openings."""
    span = max(20.0, float(max_hr - rest_hr))
    total = 0.0
    has_hr = False
    for pt in points:
        hr = pt.get("hr") or pt.get("hr_filled")
        if hr and pt["dt"] > 0:
            has_hr = True
            hrr = max(0.0, min(1.05, (hr - rest_hr) / span))
            total += (pt["dt"] / 60.0) * hrr * 0.64 * math.exp(1.92 * hrr)
    return round(total, 1) if has_hr else None


def _steady_state_vo2max(points, rest_hr, max_hr, subtype):
    """Firstbeat-style steady-state segment submaximal VO2max & VDOT estimation.

    Extracts 120s steady running windows (after warmup, low speed CV, stable HR, mild grade)
    and extrapolates via upright-offset HRR. Returns (vo2max, vdot, vdot_sd, n_windows, mean_hrr).
    """
    n = len(points)
    if n < 20:
        return None, None, None, 0, None
    t0 = points[0]["time"]
    dur = points[-1]["time"] - t0
    if dur < 300:
        return None, None, None, 0, None
    start_after = 300.0 if dur >= 1200 else 180.0
    max_abs_grade = 0.05 if subtype == "trail_run" else 0.04
    span = max(30.0, float(max_hr - rest_hr))

    wins = []
    i = 0
    while i < n:
        if points[i]["time"] - t0 < start_after:
            i += 1
            continue
        j = i
        while j < n and points[j]["time"] - points[i]["time"] < 120.0:
            j += 1
        win_span = points[j - 1]["time"] - points[i]["time"] if j > i else 0.0
        if j - i < 8 or win_span < 95:
            break

        spds, gaps, hrs, grades = [], [], [], []
        valid_dt = 0.0
        for k in range(i, j):
            pt = points[k]
            if pt["dt"] <= 0:
                continue
            s = pt.get("speed")
            g = pt.get("gap")
            h = pt.get("hr")
            if s is not None and g is not None and h is not None and s >= 2.0:
                spds.append(s)
                gaps.append(g)
                hrs.append(h)
                grades.append(pt.get("grade") or 0.0)
                valid_dt += pt["dt"]

        if len(hrs) >= 8 and valid_dt >= 85.0:
            ms, mg, mh = mean(spds), mean(gaps), mean(hrs)
            if (
                pstdev(spds) / max(0.1, ms) <= 0.065
                and pstdev(hrs) <= 5.5
                and mean(abs(g) for g in grades) <= max_abs_grade
            ):
                hrr = (mh - rest_hr) / span
                eff_hrr = (hrr - 0.14) / 0.86
                vo2 = vo2_from_speed_m_per_min(mg * 60.0)
                if 0.42 <= eff_hrr <= 0.98 and vo2 > 14.0:
                    vo2max = 3.5 + (vo2 - 3.5) / eff_hrr
                    if 22.0 <= vo2max <= 85.0:
                        w = max(0.3, (eff_hrr - 0.35) ** 1.4)
                        wins.append((vo2max, w, hrr))

        next_t = points[i]["time"] + 60.0
        while i < n and points[i]["time"] < next_t:
            i += 1

    if not wins:
        return None, None, None, 0, None

    med = median(item[0] for item in wins)
    filtered = [item for item in wins if abs(item[0] - med) <= 4.5] or wins
    tw = sum(item[1] for item in filtered)
    est_vo2max = sum(item[0] * item[1] for item in filtered) / tw
    mean_hrr = sum(item[2] * item[1] for item in filtered) / tw
    est_vdot = est_vo2max * VO2MAX_TO_VDOT_FACTOR

    base_sd = 2.2 if mean_hrr >= 0.72 else (3.4 if mean_hrr >= 0.60 else 5.0)
    count_factor = max(0.75, min(1.5, 3.0 / math.sqrt(len(filtered))))
    subtype_factor = 1.6 if subtype == "treadmill_run" else (3.0 if subtype == "trail_run" else 1.0)
    est_sd = round(base_sd * count_factor * subtype_factor, 2)
    return round(est_vo2max, 2), round(est_vdot, 2), est_sd, len(filtered), round(mean_hrr * 100.0, 1)


def _regularized_cardiac_drift(points, max_hr):
    """Effort-aligned cardiac drift via Bayesian ridge regression around physiological prior slope.

    Eliminates the ratio-decoupling artifact on progressive runs (where rising output hides HR drift)
    and stabilizes collinearity on tempo/short workouts. Returns (drift_bpm_per_h, drift_pct).
    """
    if len(points) < 400:
        return None, None
    t0 = points[0]["time"]
    dur = points[-1]["time"] - t0
    if dur < 1500:
        return None, None

    start_s = 600.0 if dur >= 2100 else 420.0
    end_s = dur - 60.0
    work_pts = [
        (i, pt)
        for i, pt in enumerate(points)
        if start_s <= (pt["time"] - t0) <= end_s
        and pt["dt"] > 0
        and pt.get("hr") is not None
        and (pt.get("speed") or 0) >= 1.8
    ]
    if len(work_pts) < 300:
        return None, None

    use_pwr = sum(1 for _, pt in work_pts if (pt.get("power") or 0) > 50) >= 0.80 * len(work_pts)
    tau = 45.0
    eff = []
    x = None
    for pt in points:
        val = pt["power"] if (use_pwr and (pt.get("power") or 0) > 20) else (pt.get("gap") or pt.get("speed") or 0.0)
        if x is None:
            x = val
        dt = max(0.0, min(10.0, float(pt.get("dt") or 0.0)))
        if dt > 0:
            x += (1.0 - math.exp(-dt / tau)) * (val - x)
        eff.append(x)

    es = [eff[i] for i, _ in work_pts]
    hs = [points[i]["hr"] for i, _ in work_pts]
    ts_h = [(points[i]["time"] - t0) / 3600.0 for i, _ in work_pts]
    work_h = ts_h[-1] - ts_h[0]
    if work_h < 0.25:
        return None, None

    e_bar, h_bar, t_bar = mean(es), mean(hs), mean(ts_h)
    hr_floor = 0.50 * max_hr
    b0 = (
        max(0.05, (h_bar - hr_floor) / max(1.0, e_bar))
        if use_pwr
        else max(8.0, (h_bar - hr_floor) / max(0.5, e_bar))
    )

    e_c = [e - e_bar for e in es]
    t_c = [t - t_bar for t in ts_h]
    y_p = [(h - h_bar) - b0 * ec for h, ec in zip(hs, e_c)]
    s_ee = sum(ec * ec for ec in e_c)
    s_tt = sum(tc * tc for tc in t_c)
    s_et = sum(ec * tc for ec, tc in zip(e_c, t_c))
    s_ey = sum(ec * yp for ec, yp in zip(e_c, y_p))
    s_ty = sum(tc * yp for tc, yp in zip(t_c, y_p))

    lam = len(work_pts) * (25.0**2 if use_pwr else 0.25**2)
    det = (s_ee + lam) * s_tt - s_et * s_et
    if det <= 1e-12:
        return None, None

    c_drift = (-s_et * s_ey + (s_ee + lam) * s_ty) / det
    drift_pct = (c_drift * work_h / max(1.0, h_bar)) * 100.0
    return round(c_drift, 2), round(drift_pct, 2)


def _mean_max_curves(points, durations=(180, 300, 600, 1200, 1800, 2700)):
    """Compute best rolling average GAP speed (m/s) & power (W) over canonical durations."""
    spds, pwrs = [], []
    for pt in points:
        if pt["dt"] > 0:
            spd = pt.get("gap") or pt.get("speed") or 0.0
            spd = min(6.2, max(0.0, spd))
            pwr = pt.get("power") if (pt.get("power") or 0) > 20 else 0.0
            steps = max(1, min(5, round(pt["dt"])))
            spds.extend([spd] * steps)
            pwrs.extend([pwr] * steps)
    n = len(spds)
    if n < durations[0]:
        return {}, {}, None

    ps = [0.0] * (n + 1)
    pp = [0.0] * (n + 1)
    for i in range(n):
        ps[i + 1] = ps[i] + spds[i]
        pp[i + 1] = pp[i] + pwrs[i]

    mmp_speed, mmp_power = {}, {}
    best_mmp_vdot = None
    for d in durations:
        if n >= d:
            best_s = max((ps[i + d] - ps[i]) / d for i in range(n - d + 1))
            if best_s > 1.5:
                mmp_speed[str(d)] = round(best_s, 3)
                if d >= 300:
                    vd = estimate_vdot(best_s * d, d)
                    if vd:
                        best_mmp_vdot = max(best_mmp_vdot or 0.0, vd)
            best_p = max((pp[i + d] - pp[i]) / d for i in range(n - d + 1))
            if best_p > 50:
                mmp_power[str(d)] = round(best_p, 1)

    return mmp_speed, mmp_power, (round(best_mmp_vdot, 2) if best_mmp_vdot else None)


def _summarize_workout_blocks(lap_details):
    """Merge consecutive structured laps of identical intensity into compact logical blocks."""
    if not lap_details:
        return None
    intensities = {str(lap.get("intensity") or "") for lap in lap_details}
    if not (intensities & {"warmup", "cooldown", "recovery", "rest", "interval"}):
        return None
    blocks = []
    for lap in lap_details:
        inten = str(lap.get("intensity") or "active")
        dt = float(lap.get("timer_s") or max(0.0, (lap.get("end") or 0) - (lap.get("start") or 0)))
        dm = float(lap.get("distance_m") or 0.0)
        hr = lap.get("avg_hr")
        if dt <= 0:
            continue
        if blocks and blocks[-1]["intensity"] == inten:
            b = blocks[-1]
            b["duration_s"] += dt
            b["distance_m"] += dm
            if hr:
                b["_hr_s"] += hr * dt
                b["_hr_w"] += dt
        else:
            blocks.append(
                {
                    "intensity": inten,
                    "duration_s": dt,
                    "distance_m": dm,
                    "_hr_s": (hr * dt) if hr else 0.0,
                    "_hr_w": dt if hr else 0.0,
                }
            )
    out = []
    for b in blocks:
        hr_w = b.pop("_hr_w")
        hr_s = b.pop("_hr_s")
        b["duration_s"] = round(b["duration_s"], 1)
        b["distance_m"] = round(b["distance_m"], 1)
        b["avg_hr"] = round(hr_s / hr_w, 1) if hr_w > 0 else None
        b["avg_speed_m_s"] = round(b["distance_m"] / b["duration_s"], 3) if b["duration_s"] > 0 else None
        out.append(b)
    return out or None


def features(
    points,
    distance,
    duration,
    profile,
    segments,
    splits,
    session_meta=None,
    device_profile=None,
    hr_cleaned_ratio=0.0,
    subtype="road_run",
    lap_details=None,
):
    session_meta = session_meta or {}
    device_profile = device_profile or {}
    rest, maximum, lthr, bounds = _resolve_physiology(profile, device_profile)

    heart, cadence = weighted(points, "hr"), weighted(points, "spm")
    zones = [0.0] * 5
    for point in points:
        if point["hr"]:
            zones[bisect_right(bounds, point["hr"])] += point["dt"]

    work = [pt for pt in points if pt.get("phase") not in {"warmup", "cooldown"}] or points
    early, late = time_halves(work)
    ef1, ef2 = efficiency(early), efficiency(late)
    ratio_decoupling = (
        round(100 * (ef1 - ef2) / ef1, 2) if (duration >= 900 and ef1 and ef2 is not None) else None
    )
    drift_bpm_per_h, drift_pct = _regularized_cardiac_drift(points, maximum)
    aerobic_decoupling = drift_pct if drift_pct is not None else ratio_decoupling

    uphill = [pt for pt in points if (pt.get("grade") or 0) >= 0.04 and pt["dt"] > 0]
    climbing_time = sum(pt["dt"] for pt in uphill)
    downhill = [pt for pt in points if (pt.get("grade") or 0) <= -0.04 and pt["dt"] > 0]
    descending_time = sum(pt["dt"] for pt in downhill)
    ascent = sum(pt.get("rise", 0) for pt in points)
    descent = sum(pt.get("fall", 0) for pt in points)
    alt_ok = any(pt.get("alt") is not None for pt in points)
    gap = weighted(points, "gap")
    avg_speed = distance / duration if distance and duration else weighted(points, "speed")

    # Strictly paired clean-HR samples for HR-reserve & fallback submax VDOT
    paired_hr_pts = [pt for pt in points if pt.get("hr") and pt["dt"] > 0]
    paired_gap = weighted(paired_hr_pts, "gap") or weighted(paired_hr_pts, "speed") or gap or avg_speed
    hr_reserve_pct = 100 * (heart - rest) / max(20.0, maximum - rest) if heart else None

    # Daniels race VDOT + Firstbeat-style steady-state VDOT (no easy-run choke!)
    vdot = estimate_vdot(distance, duration)
    gap_distance = gap * duration if gap and duration else distance
    gap_vdot = estimate_vdot(gap_distance, duration)
    ss_vo2max, ss_vdot, ss_vdot_sd, ss_windows, ss_hrr = _steady_state_vo2max(points, rest, maximum, subtype)
    submax_vdot = ss_vdot if ss_vdot is not None else estimate_submax_vdot(paired_gap, hr_reserve_pct, duration, gap_vdot or vdot)

    base_race = gap_vdot or vdot
    if subtype == "trail_run":
        effective_vdot = submax_vdot or base_race
    elif submax_vdot is not None and base_race is not None:
        # Never let a slow easy jog's race_vdot pull down steady-state aerobic fitness;
        # only blend toward race_vdot on genuinely hard near-maximal efforts (HRR >= 84%) or when race_vdot exceeds submax.
        hrr_frac = (hr_reserve_pct or 70.0) / 100.0
        if base_race >= submax_vdot:
            effective_vdot = 0.55 * base_race + 0.45 * submax_vdot
        elif hrr_frac >= 0.84:
            race_w = min(0.75, (hrr_frac - 0.80) * 4.0)
            effective_vdot = race_w * base_race + (1.0 - race_w) * submax_vdot
        else:
            effective_vdot = submax_vdot
    else:
        effective_vdot = submax_vdot or base_race

    # Cadence & pace variability
    deviation = weighted(
        [{**pt, "sq": (pt["spm"] - cadence) ** 2 if pt["spm"] and cadence else None} for pt in points], "sq"
    )
    work_speed = weighted(work, "speed")
    speed_var = weighted(
        [
            {**pt, "sq": (pt["speed"] - work_speed) ** 2 if pt.get("speed") and work_speed else None}
            for pt in work
        ],
        "sq",
    )
    pace_cv = math.sqrt(speed_var) / work_speed if work_speed and speed_var is not None else None

    vertical_mm, stride_mm = weighted(points, "vertical_mm"), weighted(points, "stride_mm")
    first_speed, last_speed = weighted(early, "speed"), weighted(late, "speed")
    split_ratio = (first_speed / last_speed) if first_speed and last_speed and last_speed > 0 else None

    # Running Power & Coggan metrics (exclude 0W walking dropouts!)
    active_pwr_pts = [pt for pt in points if (pt.get("power") or 0) > 20 and pt["dt"] > 0]
    avg_power = weighted(active_pwr_pts, "power") or session_meta.get("avg_power_w")
    norm_power = session_meta.get("normalized_power_w") or _normalized_power(points)
    max_power = session_meta.get("max_power_w") or max(
        (pt["power"] for pt in active_pwr_pts), default=None
    )
    ftp_w = device_profile.get("ftp_w")
    weight_kg = device_profile.get("weight_kg")
    intensity_factor = (norm_power / ftp_w) if norm_power and ftp_w and ftp_w > 0 else None
    variability_index = (norm_power / avg_power) if norm_power and avg_power and avg_power > 0 else None
    power_ef = (norm_power / heart) if norm_power and heart else None
    power_w_per_kg = (avg_power / weight_kg) if avg_power and weight_kg and weight_kg > 0 else None
    running_ecor = (
        (avg_power / (weight_kg * avg_speed))
        if avg_power and weight_kg and avg_speed and avg_speed > 0
        else None
    )
    rtss = (
        round((duration * norm_power * intensity_factor) / (ftp_w * 36.0), 1)
        if duration and norm_power and intensity_factor and ftp_w
        else None
    )

    # Respiration & Imputed-HR Banister TRIMP
    avg_resp = weighted(points, "respiration") or session_meta.get("avg_respiration_rate")
    max_resp = session_meta.get("max_respiration_rate") or max(
        (pt["respiration"] for pt in points if pt.get("respiration") and pt["dt"]), default=None
    )
    banister_trimp = _banister_trimp(points, rest, maximum)
    edwards_load = sum((index + 1) * seconds / 60 for index, seconds in enumerate(zones)) if sum(zones) else None
    # Unified training_load prioritizes imputed-HR Banister TRIMP > rTSS > Edwards
    training_load = banister_trimp if banister_trimp is not None else (rtss if rtss is not None else edwards_load)

    # Single-run MMP curves (extracted for all running subtypes; road 90d speed floor filters trail separately)
    mmp_speed, mmp_power, best_mmp_vdot = _mean_max_curves(points)
    workout_blocks = _summarize_workout_blocks(lap_details)

    result = {
        "avg_pace_s_per_km": 1000 * duration / distance if distance else None,
        "avg_gap_s_per_km": 1000 / gap if gap else None,
        "avg_hr": heart,
        "max_hr": max((pt["hr"] for pt in points if pt["hr"] and pt["dt"]), default=None),
        "hr_reserve_pct": hr_reserve_pct,
        "hr_zones_s": zones if sum(zones) else None,
        "effective_rest_hr": rest,
        "effective_max_hr": maximum,
        "effective_lthr": lthr,
        "efficiency_factor": efficiency(work),
        "aerobic_decoupling_pct": aerobic_decoupling,
        "cardiac_drift_bpm_per_h": drift_bpm_per_h,
        "ratio_decoupling_pct": ratio_decoupling,
        "avg_cadence": cadence,
        "cadence_cv": math.sqrt(deviation) / cadence if cadence and deviation is not None else None,
        "pace_cv": pace_cv,
        "split_ratio": split_ratio,
        "avg_stride_length_m": stride_mm / 1000 if stride_mm is not None else None,
        "gct_ms": weighted(points, "gct_ms"),
        "vertical_oscillation_cm": vertical_mm / 10 if vertical_mm is not None else None,
        "vertical_ratio_pct": weighted(points, "vertical_ratio"),
        "elevation_gain_m": ascent if alt_ok else None,
        "elevation_loss_m": descent if alt_ok else None,
        "climbing_vam_m_per_h": 3600 * sum(pt["rise"] for pt in uphill) / climbing_time
        if climbing_time
        else None,
        "descending_vam_m_per_h": 3600 * sum(pt["fall"] for pt in downhill) / descending_time
        if descending_time
        else None,
        "climb_density_m_km": 1000 * ascent / distance if alt_ok and distance else None,
        "descent_density_m_km": 1000 * descent / distance if alt_ok and distance else None,
        "itra_eq_km": round((distance / 1000.0) + ((ascent if alt_ok else 0.0) / 100.0), 1)
        if distance
        else None,
        "late_fade_pct": 100 * (first_speed - last_speed) / first_speed
        if first_speed and last_speed is not None
        else None,
        "estimated_vdot": vdot,
        "submax_vdot": submax_vdot,
        "steady_state_vo2max": ss_vo2max,
        "steady_state_vdot": ss_vdot,
        "steady_state_vdot_sd": ss_vdot_sd,
        "steady_state_windows": ss_windows,
        "steady_state_hrr_pct": ss_hrr,
        "best_mmp_vdot": best_mmp_vdot,
        "mmp_gap_speed_m_s": mmp_speed or None,
        "mmp_power_w": mmp_power or None,
        "effective_vdot": effective_vdot,
        "reference_anchor": vdot_to_ability_score(effective_vdot),
        "training_load": training_load,
        "banister_trimp": banister_trimp,
        "avg_power_w": avg_power,
        "normalized_power_w": norm_power,
        "max_power_w": max_power,
        "ftp_w": ftp_w,
        "intensity_factor": intensity_factor,
        "variability_index": variability_index,
        "power_ef": power_ef,
        "power_w_per_kg": power_w_per_kg,
        "running_ecor_j_kg_m": running_ecor,
        "rtss": rtss,
        "avg_respiration_rate": avg_resp,
        "max_respiration_rate": max_resp,
        "aerobic_training_effect": session_meta.get("aerobic_training_effect"),
        "anaerobic_training_effect": session_meta.get("anaerobic_training_effect"),
        "garmin_training_load": session_meta.get("garmin_training_load"),
        "workout_rpe": session_meta.get("workout_rpe"),
        "workout_feel": session_meta.get("workout_feel"),
        "workout_name": session_meta.get("workout_name"),
        "workout_blocks": workout_blocks,
        "total_calories": session_meta.get("total_calories"),
        "hr_cleaned_ratio": hr_cleaned_ratio,
        "hr_source": session_meta.get("hr_source"),
        "device_product": session_meta.get("device_product"),
        "device_profile": device_profile or None,
        "segments": segments,
        "splits": splits,
    }
    result["terrain_pace_s_km"] = {}
    for name, low, high in (("downhill", -2, -0.04), ("flat", -0.04, 0.04), ("uphill", 0.04, 2)):
        mean_spd = weighted(
            [pt for pt in points if pt.get("grade") is not None and low <= pt["grade"] < high], "speed"
        )
        result["terrain_pace_s_km"][name] = 1000 / mean_spd if mean_spd else None
    core_optional = {
        "avg_pace_s_per_km",
        "avg_gap_s_per_km",
        "avg_hr",
        "max_hr",
        "hr_reserve_pct",
        "hr_zones_s",
        "efficiency_factor",
        "aerobic_decoupling_pct",
        "avg_cadence",
        "avg_stride_length_m",
        "gct_ms",
        "vertical_oscillation_cm",
        "vertical_ratio_pct",
        "elevation_gain_m",
        "climbing_vam_m_per_h",
        "avg_power_w",
        "avg_respiration_rate",
    }
    result["missing_fields"] = {
        key: "传感器或有效样本不足" for key in core_optional if result.get(key) is None
    }
    return result
