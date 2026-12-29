import copy
import hashlib

import pytest
from conftest import make_fit

from chasqui.config import Profile
from chasqui.fit.calibration import calibrate, clean_heart
from chasqui.fit.features import efficiency, gap_speed, time_halves
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.scoring.engine import load_history


def test_fit_distance_and_missing(tmp_path):
    path = tmp_path / "record.fit"
    raw = make_fit(hr=None)
    path.write_bytes(raw)
    parsed = read_fit(path)
    result = calibrate(parsed, {"distance_m": 10200}, Profile().model_dump())
    assert result["distance"] == 10200 and len(result["logs"]) == 6
    assert result["metrics"]["avg_hr"] is result["metrics"]["efficiency_factor"] is None
    assert "avg_hr" in result["metrics"]["missing_fields"]
    assert result["metrics"]["avg_cadence"] == 164
    assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(raw).digest()
    path.write_bytes(make_fit(sport=2))
    with pytest.raises(NotRunning):
        read_fit(path)


def test_lock_and_geometry(tmp_path):
    points = [{"time": sec, "dt": 1, "hr": 160 + sec % 15, "spm": 160 + sec % 15} for sec in range(100)]
    points[0]["hr"] = 250
    assert clean_heart(points, 190) > 92
    assert points[0]["hr"] is None
    path = tmp_path / "hill.fit"
    path.write_bytes(make_fit())
    parsed = read_fit(path)
    for index, point in enumerate(parsed["samples"]):
        point.update(lat=35, lon=139 + index * 0.00002, alt=index * 1.5)
    parsed["samples"][100]["lat"] = 42
    before = copy.deepcopy(parsed)
    result = calibrate(parsed, {}, Profile().model_dump())
    assert parsed == before
    assert result["logs"][2]["applied"] and result["logs"][4]["detail"] == "suspected_trail_run"
    assert (
        result["metrics"]["climbing_vam_m_per_h"] > 0
        and result["metrics"]["aerobic_decoupling_pct"] is not None
    )


def test_weighted_metrics_and_load():
    assert gap_speed(3, 0) == 3 and gap_speed(3, 0.15) > 3
    points = [{"dt": 12, "gap": 3, "hr": 120}, {"dt": 18, "gap": 4, "hr": 180}]
    assert efficiency(points) == pytest.approx(3.6 * 60 / 156)
    early, late = time_halves(points)
    assert sum(pt["dt"] for pt in early) == sum(pt["dt"] for pt in late) == 15
    history = load_history(
        [
            {"activity_id": "first", "start_time_local": "2025-01-01", "training_load": 80},
            {"activity_id": "second", "start_time_local": "2025-01-03", "training_load": 10},
        ]
    )
    assert history["first"]["atl_snapshot"] > history["first"]["ctl_snapshot"]
    assert (
        history["second"]["tsb_snapshot"]
        == history["second"]["ctl_snapshot"] - history["second"]["atl_snapshot"]
    )


def test_km_splits_keep_active_time_at_repeated_fixes_and_boundaries():
    from chasqui.fit.splits import kilometer_splits

    def point(distance, dt, grade=0.0, **extra):
        return {"distance": distance, "dt": dt, "grade": grade, "alt": 100.0, **extra}

    points = [
        point(0, 0), point(500, 150, 0.10), point(500, 40),
        point(1000, 150, 0.10), point(1000, 20), point(1000, 0),
        point(None, 20), point(1250, 0, timer_dt=60), point(1500, 80), point(1500, 10),
    ]
    first, tail = kilometer_splits(points, 1500, "road_run")
    assert first["time_s"] == first["pace_s_km"] == 340
    assert first["avg_gap_s_km"] == pytest.approx(340 / gap_speed(1, 0.1))
    assert tail["time_s"] == 190
    assert tail["avg_gap_s_km"] == tail["pace_s_km"] == 380
    assert tail["is_partial"]
    full, = kilometer_splits([point(1000, 330), point(1000, 6)], 1000, "road_run")
    assert full["time_s"] == 336


def test_km_splits_interpolate_missing_distance_and_use_calibrated_treadmill_length():
    from chasqui.fit.splits import kilometer_splits

    pts = [{"distance": x, "dt": dt} for x, dt in [(0, 0), (900, 270), (None, 30), (1100, 30)]]
    a, b = kilometer_splits(pts, 1100, "road_run")
    assert (a["time_s"], b["time_s"]) == (300, 30)
    assert a["avg_gap_s_km"] is None
    a, b = kilometer_splits([{"distance": 0, "dt": 0}, {"distance": 1500, "dt": 720}], 2000, "treadmill_run")
    assert a["distance_m"] == b["distance_m"] == 1000
    assert a["pace_s_km"] == b["pace_s_km"] == 360


def test_treadmill_calibrate_and_save_restores_splits_speed_gap_stride_and_laps():
    """Verify all Garmin treadmill 'Calibrate & Save' patterns reconstruct accurate pace, GAP, stride & splits."""
    from chasqui.fit.splits import kilometer_splits

    # 1. Classic Garmin Watch 'Calibrate & Save':
    #    session.total_distance = summary.distance_m = 5000 m, while records stayed at 0..4200 m (2.333 m/s, 7:08/km)
    t0 = 1_750_000_000.0
    duration_s = 1800  # 30:00 -> true pace = 6:00/km (360 s/km, 2.778 m/s)
    raw_speed = 4200.0 / duration_s
    samples = [
        {
            "time": t0 + sec,
            "dt": 0 if sec == 0 else 1,
            "distance": raw_speed * sec,
            "speed": raw_speed,
            "alt": None,
            "hr": 148.0,
            "hr_wrist": None,
            "spm": 172.0,
            "lat": None,
            "lon": None,
            "gct_ms": 248.0,
            "vertical_mm": 86.0,
            "vertical_ratio": 7.8,
            "stride_mm": 814.0,  # uncalibrated watch stride (~2.333 / (172/60) * 1000)
            "power": 240.0,
            "respiration": None,
            "temp_c": None,
        }
        for sec in range(duration_s + 1)
    ]
    parsed = {
        "start": t0,
        "subtype": "treadmill_run",
        "raw_distance": 5000.0,  # Garmin watch updated session.total_distance!
        "duration": float(duration_s),
        "elapsed": float(duration_s),
        "samples": samples,
        "laps": [(t0, t0 + 900), (t0 + 900, t0 + 1800)],
        "lap_details": [
            {"start": t0, "end": t0 + 900, "trigger": "manual", "intensity": "warmup", "distance_m": 2100.0, "timer_s": 900.0, "avg_hr": 142.0},
            {"start": t0 + 900, "end": t0 + 1800, "trigger": "manual", "intensity": "active", "distance_m": 2100.0, "timer_s": 900.0, "avg_hr": 154.0},
        ],
        "workout_steps": [],
        "session_meta": {},
        "device_profile": {},
    }
    before = copy.deepcopy(parsed)
    res = calibrate(parsed, {"distance_m": 5000.0}, Profile().model_dump())
    assert parsed == before  # must never mutate caller's parsed structure
    assert res["distance"] == pytest.approx(5000.0)
    assert res["logs"][0]["applied"] is True
    assert "跑步机校准还原" in res["logs"][0]["detail"]
    # Pace, GAP, stride, splits, and 1Hz series must all reflect the true 6:00/km (360 s/km) pace
    m = res["metrics"]
    assert m["avg_pace_s_per_km"] == pytest.approx(360.0, abs=0.5)
    assert m["avg_gap_s_per_km"] == pytest.approx(360.0, abs=1.0)
    assert m["avg_stride_length_m"] == pytest.approx(0.814 * (5000.0 / 4200.0), abs=0.01)
    assert len(m["splits"]) == 5
    for sp in m["splits"]:
        assert sp["distance_m"] == pytest.approx(1000.0, abs=1.0)
        assert sp["pace_s_km"] == pytest.approx(360.0, abs=1.5)
    assert res["full_series"][-1]["distance"] == pytest.approx(5000.0, abs=1.0)
    assert res["full_series"][900]["speed"] == pytest.approx(5000.0 / 1800.0, abs=0.02)
    # Structured workout blocks (from scaled lap_details) must also sum to 5000 m
    assert sum(b["distance_m"] for b in m["workout_blocks"]) == pytest.approx(5000.0, abs=1.0)

    # 2. Garmin firmware that overwrites ONLY the final record's distance (+800m teleport jump in 1s)
    jump_samples = copy.deepcopy(samples)
    jump_samples[-1]["distance"] = 5000.0  # jumped from 4197.7 m -> 5000.0 m in 1 s!
    res_jump = calibrate({**parsed, "samples": jump_samples}, {"distance_m": 5000.0}, Profile().model_dump())
    assert res_jump["logs"][0]["applied"] is True
    assert "剔除末尾跳变点" in res_jump["logs"][0]["detail"]
    assert len(res_jump["metrics"]["splits"]) == 5
    assert all(sp["pace_s_km"] == pytest.approx(360.0, abs=2.0) for sp in res_jump["metrics"]["splits"])

    # 3. Negative rollback jump (watch overestimated 5600m, user calibrated down to 5000m, final record rolled back)
    over_spd = 5600.0 / duration_s
    over_samples = [{**s, "distance": over_spd * i, "speed": over_spd} for i, s in enumerate(samples)]
    over_samples[-1]["distance"] = 5000.0
    res_roll = calibrate({**parsed, "samples": over_samples}, {"distance_m": 5000.0}, Profile().model_dump())
    assert len(res_roll["metrics"]["splits"]) == 5
    assert all(sp["pace_s_km"] == pytest.approx(360.0, abs=2.0) for sp in res_roll["metrics"]["splits"])
    assert res_roll["metrics"]["avg_gap_s_per_km"] == pytest.approx(360.0, abs=1.5)

    # 4. Variable-speed treadmill workout (slow first half 6:00/km true, fast second half 4:30/km true; watch reads 0.85x)
    #    First 18 min = 3.0 km true (watch 2.55 km), Next 9 min = 2.0 km true (watch 1.70 km) -> Total 5.0 km in 27 min
    var_samples = []
    cum_raw = 0.0
    for sec in range(1621):
        spd_true = (3000.0 / 1080.0) if sec <= 1080 else (2000.0 / 540.0)
        spd_raw = spd_true * 0.85
        if sec > 0:
            cum_raw += spd_raw
        var_samples.append({**samples[0], "time": t0 + sec, "dt": 0 if sec == 0 else 1, "distance": cum_raw, "speed": spd_raw})
    res_var = calibrate(
        {**parsed, "raw_distance": 5000.0, "duration": 1620.0, "elapsed": 1620.0, "samples": var_samples, "laps": [], "lap_details": []},
        {"distance_m": 5000.0},
        Profile().model_dump(),
    )
    var_splits = res_var["metrics"]["splits"]
    assert len(var_splits) == 5
    # First 3 km restore to ~360 s/km (6:00/km), last 2 km restore to ~270 s/km (4:30/km)!
    assert var_splits[0]["pace_s_km"] == pytest.approx(360.0, abs=2.0)
    assert var_splits[1]["pace_s_km"] == pytest.approx(360.0, abs=2.0)
    assert var_splits[2]["pace_s_km"] == pytest.approx(360.0, abs=2.0)
    assert var_splits[3]["pace_s_km"] == pytest.approx(270.0, abs=2.0)
    assert var_splits[4]["pace_s_km"] == pytest.approx(270.0, abs=2.0)

    # 5. Speed-only mismatch (watch scaled record.distance to 5000m, forgot to scale record.speed)
    spd_only = [{**s, "distance": (5000.0 / duration_s) * i, "speed": raw_speed} for i, s in enumerate(samples)]
    res_spd = calibrate({**parsed, "samples": spd_only}, {"distance_m": 5000.0}, Profile().model_dump())
    assert res_spd["metrics"]["avg_gap_s_per_km"] == pytest.approx(360.0, abs=1.0)

    # 6. Trailing distance=None pause sample still allows kilometer_splits to calibrate legacy treadmill stream
    pts_trailing_none = [
        {"distance": 0.0, "dt": 0},
        {"distance": 1500.0, "dt": 720},
        {"distance": None, "dt": 0},
    ]
    sp_a, sp_b = kilometer_splits(pts_trailing_none, 2000.0, "treadmill_run")
    assert sp_a["pace_s_km"] == pytest.approx(360.0) and sp_b["pace_s_km"] == pytest.approx(360.0)
