"""Treadmill speed calibration: automatic physiological-prior warp & manual segment reconstruction."""

import itertools
import math
from statistics import mean, median

from chasqui.fit.features import vo2_from_speed_m_per_min


def _timer_dt(point):
    return max(0.0, float(point.get("timer_dt", point.get("dt", 0.0)) or 0.0))


def _raw_speeds_fallback(points, raw_speeds=None):
    """Extract clean non-negative 1Hz raw watch speeds, deriving from distance diffs if absent."""
    n = len(points)
    if raw_speeds is not None and len(raw_speeds) == n:
        return [max(0.0, float(v or 0.0)) for v in raw_speeds]
    out = [max(0.0, float(pt.get("speed") or 0.0)) for pt in points]
    if any(v > 0 for v in out):
        return out
    prev_d = None
    for i, pt in enumerate(points):
        d = pt.get("distance")
        dt = _timer_dt(pt)
        if d is not None and prev_d is not None and dt > 0:
            spd = (float(d) - prev_d) / dt
            if 0.0 <= spd <= 9.0:
                out[i] = spd
        if d is not None:
            prev_d = float(d)
    return out


def _cum_timer(points):
    cum = []
    acc = 0.0
    for pt in points:
        acc += _timer_dt(pt)
        cum.append(acc)
    return cum


def _quantile(sorted_vals, q):
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, int(len(sorted_vals) * q)))
    return sorted_vals[idx]


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = mean(xs), mean(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 1e-12 or vy <= 1e-12:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(vx * vy)


def recompute_lap_distances(points, lap_details):
    """Align lap `distance_m` with reconstructed cumulative distance stream."""
    if not points or not lap_details:
        return
    times = [float(pt["time"]) for pt in points]
    dists = [float(pt["distance"]) if pt.get("distance") is not None else 0.0 for pt in points]
    if not any(d > 0 for d in dists):
        return

    def dist_at(target_t):
        if target_t <= times[0]:
            return dists[0]
        if target_t >= times[-1]:
            return dists[-1]
        lo, hi = 0, len(times) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if times[mid] <= target_t:
                lo = mid
            else:
                hi = mid
        span = times[hi] - times[lo]
        if span <= 0:
            return dists[lo]
        frac = (target_t - times[lo]) / span
        return dists[lo] + frac * (dists[hi] - dists[lo])

    for lap in lap_details:
        start_t, end_t = lap.get("start"), lap.get("end")
        if start_t is not None and end_t is not None and end_t > start_t:
            lap["distance_m"] = round(max(0.0, dist_at(float(end_t)) - dist_at(float(start_t))), 2)


def detect_treadmill_plateaus(points, *, raw_speeds=None, min_seg_s=75.0):
    """Detect piecewise-constant treadmill speed plateaus from 1Hz speed stream."""
    n = len(points)
    if n < 30:
        return []
    raw_v = _raw_speeds_fallback(points, raw_speeds)
    cum_t = _cum_timer(points)
    total_t = cum_t[-1]
    if total_t < 30.0:
        return []

    sm = [median(raw_v[max(0, i - 5) : min(n, i + 6)]) for i in range(n)]
    run_start = next((i for i, v in enumerate(sm) if v >= 1.5), 0)
    run_end = n - 1
    while run_end > run_start and sm[run_end] < 1.2:
        run_end -= 1

    win = 25
    scores = [0.0] * n
    for i in range(run_start + win, max(run_start + win, run_end - win)):
        pre = median(sm[i - win : i])
        post = median(sm[i : i + win])
        base = max(1.5, min(pre, post))
        diff = abs(post - pre)
        if diff >= 0.25 and diff / base >= 0.085:
            scores[i] = diff

    cuts = [run_start]
    i = run_start + win
    while i < run_end - win:
        if scores[i] > 0:
            j_end = min(run_end - win, i + 45)
            best_j = max(range(i, j_end), key=lambda k: scores[k])
            if (
                cum_t[best_j] - cum_t[cuts[-1]] >= min_seg_s
                and cum_t[run_end] - cum_t[best_j] >= min_seg_s
            ):
                r_lo = max(cuts[-1] + 20, best_j - 15)
                r_hi = min(run_end - 20, best_j + 15)
                pre_v = median(sm[max(cuts[-1], best_j - 35) : max(cuts[-1] + 1, best_j - 10)])
                post_v = median(sm[min(run_end - 1, best_j + 10) : min(run_end, best_j + 35)])
                mid_v = 0.5 * (pre_v + post_v)
                refined = min(range(r_lo, r_hi + 1), key=lambda k: abs(sm[k] - mid_v))
                cuts.append(refined)
                i = refined + int(min_seg_s)
                continue
        i += 1
    cuts.append(run_end + 1)

    segs = []
    for a, b in itertools.pairwise(cuts):
        pad_l = min(15, max(0, (b - a) // 4))
        pad_r = min(10, max(0, (b - a) // 4))
        interior = [raw_v[k] for k in range(a + pad_l, max(a + pad_l + 1, b - pad_r)) if raw_v[k] >= 1.2]
        med_v = median(interior) if interior else (median(raw_v[a:b]) if b > a else 0.0)
        segs.append([a, b, med_v])

    merged = True
    while merged and len(segs) > 1:
        merged = False
        for idx in range(len(segs) - 1):
            v1, v2 = segs[idx][2], segs[idx + 1][2]
            if min(v1, v2) > 0 and abs(v1 - v2) / min(v1, v2) < 0.065:
                a, b = segs[idx][0], segs[idx + 1][1]
                pad_l = min(15, max(0, (b - a) // 4))
                pad_r = min(10, max(0, (b - a) // 4))
                interior = [
                    raw_v[k] for k in range(a + pad_l, max(a + pad_l + 1, b - pad_r)) if raw_v[k] >= 1.2
                ]
                segs[idx : idx + 2] = [[a, b, median(interior) if interior else 0.5 * (v1 + v2)]]
                merged = True
                break

    if segs:
        segs[0][0] = 0
        segs[-1][1] = n

    plateaus = []
    for idx, (a, b, med_v) in enumerate(segs, 1):
        start_s = 0.0 if idx == 1 else cum_t[a]
        end_s = cum_t[b - 1]
        hrs = [float(points[k]["hr"]) for k in range(a, b) if points[k].get("hr")]
        plateaus.append(
            {
                "index": idx,
                "idx_start": a,
                "idx_end": b,
                "start_s": round(start_s, 1),
                "end_s": round(end_s, 1),
                "duration_s": round(max(0.0, end_s - start_s), 1),
                "watch_speed_ms": round(med_v, 4),
                "watch_speed_kmh": round(med_v * 3.6, 2),
                "avg_hr": round(mean(hrs), 1) if hrs else None,
            }
        )
    return plateaus


def _physiological_beta_prior(avg_speed_ms, mean_hr, rest_hr, max_hr):
    """Estimate personal HR-vs-speed sensitivity (bpm per m/s) via Daniels + Swain HRR."""
    span = max(80.0, min(160.0, float(max_hr) - float(rest_hr)))
    fallback = max(18.0, min(36.0, 0.21 * span))
    if not (1.8 <= avg_speed_ms <= 6.5) or mean_hr is None:
        return fallback
    hrr = (mean_hr - rest_hr) / span
    eff_hrr = (hrr - 0.14) / 0.86
    if not (0.30 <= eff_hrr <= 0.96):
        return fallback
    vo2 = vo2_from_speed_m_per_min(avg_speed_ms * 60.0)
    if vo2 <= 14.0:
        return fallback
    dvo2_dv = 10.9355 + 0.7488 * avg_speed_ms
    steady_beta = ((mean_hr - rest_hr - 0.14 * span) / (vo2 - 3.5)) * dvo2_dv
    # Dynamic interval/progressive HR kinetics are mildly attenuated relative to infinite steady state
    return max(18.0, min(38.0, 0.92 * steady_beta))


def fit_treadmill_physio_warp(points, target_distance_m, *, raw_speeds=None, rest_hr=60, max_hr=190):
    """Fit a 2-parameter hinged nonlinear wrist-speed calibration curve anchored to HR kinetics.

    Model:
        f(v; v_h, k) = v                       if v <= v_h
                     = v_h + k * (v - v_h)     if v > v_h
        v_cal(t)     = c * f(v_raw(t); v_h, k), with c uniquely fixed by integral(v_cal) == target_distance_m.

    Designed for zero false positives on steady runs or stuck/missing HR streams.
    """
    no_op = {"applied": False}
    n = len(points)
    if n < 180 or not target_distance_m or target_distance_m <= 0:
        return no_op

    target_d = float(target_distance_m)
    raw_v = _raw_speeds_fallback(points, raw_speeds)
    dts = [_timer_dt(pt) for pt in points]
    total_dt = sum(dts)
    if total_dt < 480.0:
        return no_op

    speed_dt = sum(dt for v, dt in zip(raw_v, dts) if v > 0 and dt > 0)
    if speed_dt < total_dt * 0.70:
        return no_op

    pos_v = sorted(v for v in raw_v if v >= 1.8)
    if len(pos_v) < n * 0.55:
        return no_op
    p10, p90 = _quantile(pos_v, 0.10), _quantile(pos_v, 0.90)
    if p90 / max(1.0, p10) < 1.22:
        return no_op

    # Downsample to ~220 bins (~5-15s each) for fast, deterministic MAP optimization
    step = max(1, round(n / 220))
    cum_t = _cum_timer(points)
    hr_cap = min(225.0, float(max_hr) + 12.0)
    b_v, b_dt, b_hr, b_th = [], [], [], []
    for i in range(0, n, step):
        j_end = min(n, i + step)
        dt_sum = sum(dts[i:j_end])
        if dt_sum <= 0:
            continue
        v_avg = sum(raw_v[k] * dts[k] for k in range(i, j_end)) / dt_sum
        hrs = [
            float(points[k]["hr"])
            for k in range(i, j_end)
            if points[k].get("hr") is not None
            and not points[k].get("hr_masked")
            and 50.0 < float(points[k]["hr"]) <= hr_cap
        ]
        b_v.append(v_avg)
        b_dt.append(dt_sum)
        b_hr.append(mean(hrs) if hrs else None)
        b_th.append(cum_t[min(n - 1, (i + j_end - 1) // 2)] / 3600.0)

    valid_idx = [i for i, h in enumerate(b_hr) if h is not None and b_th[i] * 3600.0 >= 120.0]
    if len(valid_idx) < max(25, int(len(b_v) * 0.55)):
        return no_op

    valid_hrs = sorted(b_hr[i] for i in valid_idx)
    if _quantile(valid_hrs, 0.90) - _quantile(valid_hrs, 0.10) < 10.0:
        return no_op

    beta_prior = _physiological_beta_prior(target_d / total_dt, mean(valid_hrs), rest_hr, max_hr)
    m_bins = len(b_v)
    nv = len(valid_idx)
    ts_v = [b_th[i] for i in valid_idx]
    hs_v = [b_hr[i] for i in valid_idx]
    mt = mean(ts_v)
    mh = mean(hs_v)
    w_hr = 1.0 / (nv * 9.0)
    stt = sum((t - mt) ** 2 for t in ts_v) * w_hr + 1.0 / 9.0
    sth = sum((t - mt) * (h - mh) for t, h in zip(ts_v, hs_v)) * w_hr + 3.0 / 9.0

    def evaluate(vh, ks):
        w = [v if v <= vh else vh + ks * (v - vh) for v in b_v]
        raw_int = sum(w[i] * b_dt[i] for i in range(m_bins))
        if raw_int <= 0:
            return None
        c = target_d / raw_int
        if not (0.50 <= c <= 1.85):
            return None
        vs = [c * wi for wi in w]
        # Asymmetric 1st-order aerobic HR kinetics (faster rise than post-effort recovery)
        u = [0.0] * m_bins
        x = vs[0]
        u[0] = x
        for i in range(1, m_bins):
            dt = min(25.0, b_dt[i])
            tau = 38.0 if vs[i] >= x else 60.0
            x += (1.0 - math.exp(-dt / tau)) * (vs[i] - x)
            u[i] = x
        us_v = [u[i] for i in valid_idx]
        mu = mean(us_v)
        suu = sum((x_i - mu) ** 2 for x_i in us_v) * w_hr + 1.0 / 36.0
        sut = sum((x_i - mu) * (t_i - mt) for x_i, t_i in zip(us_v, ts_v)) * w_hr
        suh = sum((x_i - mu) * (h_i - mh) for x_i, h_i in zip(us_v, hs_v)) * w_hr + beta_prior / 36.0
        det = suu * stt - sut * sut
        if det <= 1e-12:
            b, g = beta_prior, 3.0
        else:
            b = max(16.0, min(42.0, (stt * suh - sut * sth) / det))
            g = max(0.0, min(10.0, (suu * sth - sut * suh) / det))
        alpha = mh - b * mu - g * mt
        mse = sum((hs_v[j] - (alpha + b * us_v[j] + g * ts_v[j])) ** 2 for j in range(nv)) / nv
        loss = (
            mse / 9.0
            + ((b - beta_prior) / 6.0) ** 2
            + ((g - 3.0) / 3.0) ** 2
            + (math.log(ks) / 1.1) ** 2
        )
        return loss, math.sqrt(mse), b, g, c, us_v

    base = evaluate(99.0, 1.0)
    if base is None:
        return no_op
    # Ensure HR actually tracks running speed positively before attempting nonlinear speed warp
    if _pearson(base[5], hs_v) < 0.45:
        return no_op

    best = (base[0], 99.0, 1.0, base[1], base[2], base[3], base[4])

    q_hinges = [_quantile(pos_v, q) for q in (0.30, 0.45, 0.60, 0.72)]
    lin_hinges = [p10 + (p90 - p10) * frac for frac in (0.25, 0.40, 0.55, 0.70)]
    hinges = sorted({round(v, 2) for v in (*q_hinges, *lin_hinges) if p10 + 0.10 <= v <= p90 - 0.15})

    for vh in hinges:
        for ki in range(30, 136, 5):
            ks = ki / 100.0
            res = evaluate(vh, ks)
            if res and res[0] < best[0]:
                best = (res[0], vh, ks, res[1], res[2], res[3], res[4])

    # Local 0.01 refinement around winning slope
    if best[2] != 1.0 and best[1] < 50.0:
        win_vh, win_k = best[1], best[2]
        for delta in (-0.04, -0.02, -0.01, 0.01, 0.02, 0.04):
            ks = round(win_k + delta, 2)
            if 0.30 <= ks <= 1.35:
                res = evaluate(win_vh, ks)
                if res and res[0] < best[0]:
                    best = (res[0], win_vh, ks, res[1], res[2], res[3], res[4])

    loss_imp = base[0] - best[0]
    rmse_imp = base[1] - best[3]
    applied = bool(
        abs(best[2] - 1.0) >= 0.12
        and loss_imp >= 0.25
        and (
            rmse_imp >= 0.30
            or (base[2] < beta_prior * 0.85 and best[4] > base[2] + 2.0 and rmse_imp >= -0.05)
        )
    )
    return {
        "applied": applied,
        "hinge_ms": round(best[1], 4) if applied else None,
        "hinge_kmh": round(best[1] * 3.6, 1) if applied else None,
        "slope_k": round(best[2], 3) if applied else 1.0,
        "base_scale": round(best[6], 4) if applied else round(base[4], 4),
        "base_rmse": round(base[1], 2),
        "opt_rmse": round(best[3], 2),
        "base_beta": round(base[2], 2),
        "opt_beta": round(best[4], 2),
        "drift_bpm_h": round(best[5], 2),
        "beta_prior": round(beta_prior, 2),
    }


def _write_reconstructed_speeds(
    points, new_speeds, target_distance_m, *, raw_speeds, raw_strides=None, raw_powers=None, lap_details=None
):
    """Apply reconstructed 1Hz speeds, cumulative distance, stride, power, and lap distances in place."""
    n = len(points)
    dts = [_timer_dt(pt) for pt in points]
    integrated = sum(new_speeds[i] * dts[i] for i in range(n))
    norm = (float(target_distance_m) / integrated) if integrated > 0 and target_distance_m > 0 else 1.0
    final_speeds = [s * norm for s in new_speeds]

    cum = 0.0
    target_d = float(target_distance_m)
    for i, pt in enumerate(points):
        v_new = final_speeds[i]
        v_raw = raw_speeds[i] if i < len(raw_speeds) else 0.0
        cum = min(target_d, cum + v_new * dts[i])
        pt["speed"] = v_new
        pt["distance"] = cum
        if pt.get("grade") is not None:
            pt["gap"] = v_new
        ratio = (v_new / v_raw) if (v_raw > 0.3 and v_new > 0) else 1.0
        clamped_ratio = max(0.45, min(2.25, ratio))
        if raw_strides is not None and i < len(raw_strides) and raw_strides[i] is not None:
            pt["stride_mm"] = float(raw_strides[i]) * clamped_ratio
        elif pt.get("stride_mm") is not None and v_raw > 0.3:
            pt["stride_mm"] = float(pt["stride_mm"]) * clamped_ratio
        if raw_powers is not None and i < len(raw_powers) and raw_powers[i] is not None:
            pt["power"] = float(raw_powers[i]) * clamped_ratio if float(raw_powers[i]) > 20 else float(raw_powers[i])
        elif pt.get("power") is not None and float(pt["power"]) > 20 and v_raw > 0.3:
            pt["power"] = float(pt["power"]) * clamped_ratio

    if points and target_d > 0 and integrated > 0:
        points[-1]["distance"] = target_d
    recompute_lap_distances(points, lap_details)
    return final_speeds


def apply_physio_warp(
    points, target_distance_m, warp, *, raw_speeds=None, raw_strides=None, raw_powers=None, lap_details=None
):
    """Reconstruct 1Hz treadmill speed, distance, stride, power, and laps using fitted physiological warp."""
    if not points or not warp or not warp.get("applied"):
        return False
    raw_v = _raw_speeds_fallback(points, raw_speeds)
    vh = float(warp["hinge_ms"])
    ks = float(warp["slope_k"])
    warped = [(v if v <= vh else vh + ks * (v - vh)) for v in raw_v]
    _write_reconstructed_speeds(
        points,
        warped,
        float(target_distance_m),
        raw_speeds=raw_v,
        raw_strides=raw_strides,
        raw_powers=raw_powers,
        lap_details=lap_details,
    )
    return True


def validate_treadmill_calibration(config, *, duration_s=None):
    """Validate and normalize a treadmill calibration payload; raise ValueError/TypeError on invalid input."""
    if not isinstance(config, dict):
        raise TypeError("跑步机校准配置格式不正确")
    mode = str(config.get("mode") or "auto")
    if mode not in {"auto", "distance_segments", "time_segments"}:
        raise ValueError("不支持的跑步机校准模式")
    if mode == "auto":
        return {"mode": "auto"}

    raw_segs = config.get("segments")
    if not isinstance(raw_segs, list) or not raw_segs:
        raise ValueError("手动分段校准至少需要提供 1 个分段")
    if len(raw_segs) > 40:
        raise ValueError("手动分段数量不能超过 40 段")

    normalized = []
    if mode == "distance_segments":
        total_dist = 0.0
        for idx, seg in enumerate(raw_segs, 1):
            if not isinstance(seg, dict):
                raise TypeError(f"第 {idx} 段格式不正确")
            dist = float(seg.get("distance_m") or 0.0)
            spd = float(seg.get("speed_kmh") or 0.0)
            if not (50.0 <= dist <= 100000.0):
                raise ValueError(f"第 {idx} 段距离需在 0.05–100 km 之间")
            if not (3.0 <= spd <= 26.0):
                raise ValueError(f"第 {idx} 段时速需在 3.0–26.0 km/h 之间")
            total_dist += dist
            normalized.append({"distance_m": round(dist, 1), "speed_kmh": round(spd, 2)})
        if total_dist < 100.0:
            raise ValueError("分段总距离过短（至少 0.1 km）")
        out = {"mode": "distance_segments", "segments": normalized}
        if config.get("total_distance_m") is not None:
            td = float(config["total_distance_m"])
            if td > 0:
                out["total_distance_m"] = round(td, 1)
        return out

    # time_segments
    prev_end = -1.0
    for idx, seg in enumerate(raw_segs, 1):
        if not isinstance(seg, dict):
            raise TypeError(f"第 {idx} 段格式不正确")
        start_s = float(seg.get("start_s") if seg.get("start_s") is not None else -1.0)
        end_s = float(seg.get("end_s") if seg.get("end_s") is not None else -1.0)
        spd = float(seg.get("speed_kmh") or 0.0)
        if start_s < 0 or end_s <= start_s:
            raise ValueError(f"第 {idx} 段起止时间无效")
        if prev_end >= 0 and start_s < prev_end - 1.0:
            raise ValueError(f"第 {idx} 段与前一段存在时间重叠")
        if not (3.0 <= spd <= 26.0):
            raise ValueError(f"第 {idx} 段时速需在 3.0–26.0 km/h 之间")
        prev_end = end_s
        normalized.append(
            {"start_s": round(start_s, 1), "end_s": round(end_s, 1), "speed_kmh": round(spd, 2)}
        )
    if duration_s and duration_s > 0 and prev_end < duration_s * 0.5:
        raise ValueError("时间分段未覆盖足够长的跑步时长")
    out = {"mode": "time_segments", "segments": normalized}
    if config.get("total_distance_m") is not None:
        td = float(config["total_distance_m"])
        if td > 0:
            out["total_distance_m"] = round(td, 1)
    return out


def _detect_startup_ramp(raw_v, dts):
    """Return (ramp_end_idx, init_med_speed, eff_ramp_full_speed_s, ramp_wall_dt)."""
    n = len(raw_v)
    first_run = next((i for i, v in enumerate(raw_v) if v >= 1.5), 0)
    init_window = [v for v in raw_v[first_run : min(n, first_run + 120)] if v >= 1.5]
    init_med = median(init_window) if init_window else 2.5
    ramp_end = first_run
    while ramp_end < min(n, first_run + 45) and raw_v[ramp_end] < init_med * 0.85:
        ramp_end += 1
    eff_ramp_s = sum((raw_v[i] / init_med if raw_v[i] > 0 else 0.0) * dts[i] for i in range(ramp_end))
    ramp_wall = sum(dts[:ramp_end])
    return ramp_end, init_med, eff_ramp_s, ramp_wall


def apply_manual_treadmill_segments(
    points,
    config,
    *,
    default_distance_m=None,
    raw_speeds=None,
    raw_strides=None,
    raw_powers=None,
    lap_details=None,
):
    """Reconstruct exact 1Hz treadmill speed, distance, stride & power from user-provided segments."""
    if not points:
        return {"applied": False}
    norm_cfg = validate_treadmill_calibration(config)
    mode = norm_cfg["mode"]
    if mode == "auto":
        return {"applied": False}

    n = len(points)
    raw_v = _raw_speeds_fallback(points, raw_speeds)
    dts = [_timer_dt(pt) for pt in points]
    cum_t = _cum_timer(points)
    total_t = cum_t[-1]
    if total_t <= 0:
        return {"applied": False}

    ramp_end, init_med, eff_ramp_s, ramp_wall = _detect_startup_ramp(raw_v, dts)
    segs = norm_cfg["segments"]
    new_speeds = [0.0] * n
    resolved = []

    if mode == "distance_segments":
        target_d = float(norm_cfg.get("total_distance_m") or sum(s["distance_m"] for s in segs))
        seg_sum_d = sum(s["distance_m"] for s in segs)
        d_scale = target_d / seg_sum_d if seg_sum_d > 0 else 1.0
        target_seg_dists = [s["distance_m"] * d_scale for s in segs]
        v_sets = [s["speed_kmh"] / 3.6 for s in segs]

        # Expected segment durations (absorbing startup standing & belt acceleration into segment 0)
        t_exp = []
        for k, (dk, vk) in enumerate(zip(target_seg_dists, v_sets)):
            if k == 0:
                d_ramp = vk * eff_ramp_s
                t_after_ramp = max(1.0, (dk - d_ramp) / vk)
                t_exp.append(ramp_wall + t_after_ramp)
            else:
                t_exp.append(dk / vk)

        rem_wall = max(1.0, total_t - ramp_wall)
        exp_rem = max(1.0, (t_exp[0] - ramp_wall) + sum(t_exp[1:]))
        t_scale = rem_wall / exp_rem
        bounds = [0.0]
        acc = ramp_wall + (t_exp[0] - ramp_wall) * t_scale
        bounds.append(acc)
        for dur in t_exp[1:-1]:
            acc += dur * t_scale
            bounds.append(acc)
        if len(segs) == 1:
            bounds = [0.0, total_t]
        else:
            bounds.append(total_t)

        # Snap internal speed-change boundaries to detected raw FIT transitions when close (±35s)
        plateaus = detect_treadmill_plateaus(points, raw_speeds=raw_v)
        fit_cuts = [pl["end_s"] for pl in plateaus[:-1]]
        for k in range(1, len(segs)):
            if abs(v_sets[k] - v_sets[k - 1]) < 0.12 or not fit_cuts:
                continue
            nearest = min(fit_cuts, key=lambda c: abs(c - bounds[k]))
            if abs(nearest - bounds[k]) <= 35.0 and bounds[k - 1] + 20.0 < nearest < bounds[k + 1] - 20.0:
                bounds[k] = nearest

        for k, (dk, seg) in enumerate(zip(target_seg_dists, segs)):
            b0, b1 = bounds[k], bounds[k + 1]
            idxs = [
                i
                for i in range(n)
                if (b0 <= cum_t[i] < b1) or (k == len(segs) - 1 and cum_t[i] >= b0)
            ]
            if not idxs:
                continue
            weights = []
            for i in idxs:
                if raw_v[i] <= 0.0 and i < ramp_end:
                    weights.append(0.0)
                elif k == 0 and i < ramp_end:
                    weights.append(raw_v[i] / init_med)
                else:
                    weights.append(1.0)
            eff_dt = sum(w * dts[i] for i, w in zip(idxs, weights))
            v_seg = (dk / eff_dt) if eff_dt > 0 else v_sets[k]
            for i, w in zip(idxs, weights):
                new_speeds[i] = v_seg * w
            resolved.append(
                {
                    "index": k + 1,
                    "start_s": round(b0, 1),
                    "end_s": round(b1, 1),
                    "duration_s": round(b1 - b0, 1),
                    "distance_m": round(dk, 1),
                    "speed_kmh": round(seg["speed_kmh"], 2),
                    "effective_speed_kmh": round(v_seg * 3.6, 2),
                }
            )
        final_dist = target_d
    else:
        # time_segments
        for k, seg in enumerate(segs):
            b0, b1 = float(seg["start_s"]), float(seg["end_s"])
            v_set = float(seg["speed_kmh"]) / 3.6
            is_last = k == len(segs) - 1
            for i in range(n):
                t_i = cum_t[i]
                in_seg = (b0 <= t_i < b1) or (is_last and t_i >= b0)
                if not in_seg:
                    continue
                if k == 0 and i < ramp_end:
                    new_speeds[i] = 0.0 if raw_v[i] <= 0.0 else v_set * (raw_v[i] / init_med)
                else:
                    new_speeds[i] = v_set
            resolved.append(
                {
                    "index": k + 1,
                    "start_s": round(b0, 1),
                    "end_s": round(min(total_t, b1), 1),
                    "duration_s": round(max(0.0, min(total_t, b1) - b0), 1),
                    "speed_kmh": round(seg["speed_kmh"], 2),
                }
            )

        # Fill any tiny uncovered gap between segments with nearest neighbor speed
        last_v = float(segs[0]["speed_kmh"]) / 3.6
        for i in range(n):
            if new_speeds[i] > 0:
                last_v = new_speeds[i]
            elif i >= ramp_end:
                new_speeds[i] = last_v

        integrated = sum(new_speeds[i] * dts[i] for i in range(n))
        explicit_d = norm_cfg.get("total_distance_m")
        if explicit_d and explicit_d > 0:
            final_dist = float(explicit_d)
        elif default_distance_m and default_distance_m > 0 and abs(integrated - default_distance_m) <= default_distance_m * 0.03:
            final_dist = float(default_distance_m)
        else:
            final_dist = round(integrated, 1)

    _write_reconstructed_speeds(
        points,
        new_speeds,
        final_dist,
        raw_speeds=raw_v,
        raw_strides=raw_strides,
        raw_powers=raw_powers,
        lap_details=lap_details,
    )
    return {
        "applied": True,
        "mode": mode,
        "distance_m": round(final_dist, 1),
        "segments": resolved,
    }
