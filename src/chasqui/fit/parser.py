from datetime import UTC, datetime
from math import isfinite

import fitdecode

from chasqui.config import PublicError


class NotRunning(Exception):
    pass


def seconds(value):
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()
    return value


def number(value):
    return float(value) if isinstance(value, (float, int)) and isfinite(value) else None


def workout_step(frame):
    step = {}
    for field in frame.fields:
        if field.def_num not in (0, 1, 2, 3, 4, 5, 6, 7, 254) or not field.name:
            continue
        if not isinstance(field.value, str) and number(field.value) is None:
            continue
        step[field.name] = {"value": field.value, "unit": field.units} if field.units else field.value
    return step


def subtype(value):
    label = str(value or "").lower()
    if "trail" in label or "ultra" in label:
        return "trail_run"
    if "treadmill" in label:
        return "treadmill_run"
    if "track" in label and "indoor" not in label:
        return "track_run"
    if label in ("", "running", "road", "road_run", "generic", "street"):
        return "road_run"
    return "other_run"


def _extract_zone_bounds(raw_bounds):
    if not isinstance(raw_bounds, (tuple, list)):
        return None
    cleaned = [int(v) for v in raw_bounds if isinstance(v, (int, float)) and 30 < v < 240]
    # Garmin session time_in_zone stores 6 upper bounds (Z0..Z5) -> middle 4 separate Z1..Z5
    if len(cleaned) == 6 and cleaned == sorted(cleaned):
        return cleaned[1:5]
    if len(cleaned) == 5 and cleaned == sorted(cleaned):
        return cleaned[:4]
    if len(cleaned) == 4 and cleaned == sorted(cleaned):
        return cleaned
    return None


def _reconcile_split_timer(samples, session_timer):
    """Some exporters omit timer events. Only deduct pauses evidenced by the session timer."""
    recorded = sum(p.get("timer_dt", p["dt"]) for p in samples)
    stopped = recorded - session_timer
    if stopped <= 1:  # record timestamps are whole seconds
        return
    # Prefer recording gaps at a fixed distance. Ordinary repeated 1 Hz fixes
    # are common while running and do not on their own establish a timer pause.
    previous = 0.0
    gaps = []
    for point in samples:
        span = point.get("timer_dt", point["dt"])
        if span > 1 and point["distance"] is not None and point["distance"] == previous:
            gaps.append((span, point))
        previous = point["distance"]
    for span, point in sorted(gaps, key=lambda item: item[0], reverse=True):
        deduction = min(span, stopped)
        point["timer_dt"] = span - deduction
        recorded -= deduction
        stopped -= deduction
        if stopped <= 0:
            return
    # The location of any remaining pause is unknown; keep the timer total and relative split times.
    fraction = session_timer / recorded
    for point in samples:
        point["timer_dt"] = point.get("timer_dt", point["dt"]) * fraction


def read_fit(path):
    samples, laps, events, sessions = [], [], [], []
    lap_details = []
    workout_steps = []
    workout_name = None
    msg140_vo2 = None
    kind = None
    device_product = None
    external_hr = False
    device_profile = {}
    try:
        with fitdecode.FitReader(str(path), error_handling=fitdecode.ErrorHandling.RAISE) as reader:
            for frame in reader:
                if not isinstance(frame, fitdecode.FitDataMessage):
                    continue
                fields = {field.name: field.value for field in frame.fields if field.value is not None}
                timestamp = seconds(fields.get("timestamp"))
                if frame.name == "file_id":
                    kind = fields.get("type")
                    if fields.get("garmin_product") is not None:
                        device_product = str(fields["garmin_product"])
                elif frame.name == "device_info":
                    if (
                        device_product is None
                        and fields.get("device_index") == "creator"
                        and fields.get("garmin_product") is not None
                    ):
                        device_product = str(fields["garmin_product"])
                    ble_type = str(fields.get("ble_device_type") or "").lower()
                    ant_type = str(fields.get("device_type") or "").lower()
                    source = str(fields.get("source_type") or "").lower()
                    if source in {"antplus", "bluetooth_low_energy", "bluetooth"} and (
                        "heart_rate" in ble_type or "heart_rate" in ant_type
                    ):
                        external_hr = True
                elif frame.name == "zones_target":
                    if (val := number(fields.get("max_heart_rate"))) and 100 <= val <= 240:
                        device_profile["max_hr"] = round(val)
                    if (val := number(fields.get("threshold_heart_rate"))) and 80 <= val <= 230:
                        device_profile["threshold_hr"] = round(val)
                    if (val := number(fields.get("functional_threshold_power"))) and 50 <= val <= 1000:
                        device_profile["ftp_w"] = round(val, 1)
                elif frame.name == "user_profile":
                    if (val := number(fields.get("resting_heart_rate"))) and 25 <= val <= 120:
                        device_profile["rest_hr"] = round(val)
                    if (val := number(fields.get("weight"))) and 25 <= val <= 200:
                        device_profile["weight_kg"] = round(val, 1)
                elif frame.name == "time_in_zone" and fields.get("reference_mesg") == "session":
                    if (val := number(fields.get("max_heart_rate"))) and 100 <= val <= 240:
                        device_profile.setdefault("max_hr", round(val))
                    if (val := number(fields.get("resting_heart_rate"))) and 25 <= val <= 120:
                        device_profile.setdefault("rest_hr", round(val))
                    if (val := number(fields.get("threshold_heart_rate"))) and 80 <= val <= 230:
                        device_profile.setdefault("threshold_hr", round(val))
                    if (val := number(fields.get("functional_threshold_power"))) and 50 <= val <= 1000:
                        device_profile.setdefault("ftp_w", round(val, 1))
                    if bounds := _extract_zone_bounds(fields.get("hr_zone_high_boundary")):
                        device_profile["hr_zone_bounds"] = bounds
                elif frame.name == "session":
                    sessions.append(fields)
                elif frame.name == "workout":
                    if fields.get("wkt_name"):
                        workout_name = str(fields["wkt_name"]).strip()[:120]
                elif frame.name == "workout_step":
                    workout_steps.append(workout_step(frame))
                elif frame.name == "unknown_140":
                    if (val := number(fields.get("unknown_7"))) and val > 0:
                        est_vo2 = val * 3.5 / 65536.0
                        if 20.0 <= est_vo2 <= 90.0:
                            msg140_vo2 = round(est_vo2, 2)
                elif frame.name == "event" and timestamp and fields.get("event") == "timer":
                    events.append((timestamp, str(fields.get("event_type"))))
                elif frame.name == "lap" and fields.get("start_time"):
                    lap_start = seconds(fields["start_time"])
                    lap_elapsed = number(fields.get("total_elapsed_time")) or number(
                        fields.get("total_timer_time")
                    )
                    # Modern Garmin devices (e.g. FR255) often write session start_time into lap.timestamp;
                    # derive true lap end time from total_elapsed_time whenever timestamp <= lap_start.
                    if timestamp and timestamp > lap_start:
                        lap_end = timestamp
                    elif lap_elapsed and lap_elapsed > 0:
                        lap_end = lap_start + lap_elapsed
                    else:
                        lap_end = lap_start
                    laps.append((lap_start, lap_end))
                    lap_details.append(
                        {
                            "start": lap_start,
                            "end": lap_end,
                            "trigger": str(fields.get("lap_trigger") or ""),
                            "intensity": str(fields.get("intensity") or ""),
                            "distance_m": number(fields.get("total_distance")),
                            "timer_s": number(fields.get("total_timer_time")),
                            "avg_hr": number(fields.get("avg_heart_rate")),
                            "max_hr": number(fields.get("max_heart_rate")),
                            "avg_power": number(fields.get("avg_power")),
                            "normalized_power": number(fields.get("normalized_power")),
                        }
                    )
                elif frame.name == "record" and timestamp:
                    if len(samples) >= 250000:
                        raise PublicError("单条活动采样量超限")
                    cadence = number(fields.get("cadence"))
                    raw_hr_w = number(fields.get("unknown_136"))
                    samples.append(
                        {
                            "time": timestamp,
                            "distance": number(fields.get("distance")),
                            "speed": number(fields.get("enhanced_speed", fields.get("speed"))),
                            "alt": number(fields.get("enhanced_altitude", fields.get("altitude"))),
                            "hr": number(fields.get("heart_rate")),
                            "hr_wrist": raw_hr_w if (raw_hr_w is not None and 30 <= raw_hr_w <= 240) else None,
                            "spm": 2 * (cadence + (number(fields.get("fractional_cadence")) or 0))
                            if cadence
                            else None,
                            "lat": number(fields.get("position_lat")),
                            "lon": number(fields.get("position_long")),
                            "gct_ms": number(fields.get("stance_time")),
                            "vertical_mm": number(fields.get("vertical_oscillation")),
                            "vertical_ratio": number(fields.get("vertical_ratio")),
                            "stride_mm": number(fields.get("step_length")),
                            "power": number(fields.get("power")),
                            "respiration": number(fields.get("enhanced_respiration_rate")),
                            "temp_c": number(fields.get("temperature")),
                        }
                    )
    except (fitdecode.FitError, EOFError, ValueError, TypeError, OSError):
        raise PublicError("FIT 文件损坏或格式不受支持") from None
    if kind != "activity" or not sessions or any(item.get("sport") != "running" for item in sessions):
        raise NotRunning()
    session = sessions[0]
    samples.sort(key=lambda point: point["time"])
    start = seconds(session.get("start_time")) or (samples[0]["time"] if samples else None)
    if not start:
        raise PublicError("FIT 缺少开始时间")
    events.sort()
    active, index, previous = True, 0, start
    sparse = []
    for point in samples:
        stamp = point["time"]
        cursor, moving = previous, 0
        while index < len(events) and events[index][0] <= stamp:
            moment, action = events[index]
            if active:
                moving += max(0, moment - cursor)
            cursor = max(cursor, moment)
            if action == "start":
                active = True
            elif action.startswith("stop"):
                active = False
            index += 1
        timer_dt = moving + (max(0, stamp - cursor) if active else 0)
        point["dt"] = timer_dt if stamp - previous <= 60 else 0
        if stamp - previous > 60:
            point["timer_dt"] = timer_dt
            sparse.append(point)
        previous = stamp
        for field in ("lat", "lon"):
            if point[field] is not None:
                point[field] *= 180 / 2**31
    if not events:
        total_timer = sum(item.get("total_timer_time", 0) for item in sessions)
        if total_timer:
            _reconcile_split_timer(samples, total_timer)
        else:
            for point in sparse:
                point["timer_dt"] = 0
    session_meta = {
        "device_product": device_product,
        "hr_source": "external_strap" if external_hr else "wrist_optical",
        "avg_power_w": number(session.get("avg_power")),
        "max_power_w": number(session.get("max_power")),
        "normalized_power_w": number(session.get("normalized_power")),
        "total_work_j": number(session.get("total_work")),
        "avg_respiration_rate": number(session.get("enhanced_avg_respiration_rate")),
        "max_respiration_rate": number(session.get("enhanced_max_respiration_rate")),
        "aerobic_training_effect": number(session.get("total_training_effect")),
        "anaerobic_training_effect": number(session.get("total_anaerobic_training_effect")),
        "garmin_training_load": number(session.get("training_load_peak")),
        "total_calories": number(session.get("total_calories")),
        "total_strides": number(session.get("total_strides")),
        "baro_ascent_m": number(session.get("total_ascent")),
        "baro_descent_m": number(session.get("total_descent")),
        "workout_rpe": number(session.get("workout_rpe")),
        "workout_feel": number(session.get("workout_feel")),
        "workout_name": workout_name,
        "has_structured_workout": bool(workout_steps) if workout_steps else None,
        "device_vo2max": msg140_vo2,
    }
    session_meta = {key: val for key, val in session_meta.items() if val is not None}
    return {
        "start": start,
        "subtype": subtype(session.get("sub_sport")),
        "raw_distance": sum(item.get("total_distance", 0) for item in sessions)
        or max((point["distance"] or 0 for point in samples), default=0),
        "duration": sum(item.get("total_timer_time", 0) for item in sessions) or sum(p["dt"] for p in samples),
        "elapsed": sum(item.get("total_elapsed_time", 0) for item in sessions),
        "samples": samples,
        "laps": sorted(laps),
        "lap_details": sorted(lap_details, key=lambda item: item["start"]),
        "workout_steps": workout_steps,
        "session_meta": session_meta,
        "device_profile": device_profile,
    }
