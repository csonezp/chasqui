from conftest import seed
from fastapi.testclient import TestClient

from chasqui.ai.local_algo import PRESETS, score_local
from chasqui.ai.providers import Executor
from chasqui.ai.schemas import BaselineReportOutput, SingleEvaluationOutput, WindowBatchEvaluationOutput
from chasqui.config import Profile, dump
from chasqui.fit.calibration import calibrate, clean_heart
from chasqui.scoring.engine import Engine, guard
from chasqui.server.app import create_app
from chasqui.server.task_manager import Context, TaskManager


def test_local_algo_provider_probe_and_all_presets(store):
    executor = Executor(store)
    cfg = store.settings("ai")["providers"]["local_algo"]
    probe = executor.probe("local_algo", cfg)
    assert probe["available"] is True and probe["isolation"] == "in-process-deterministic"

    sample_packet = {
        "subtype": "road_run",
        "distance_m": 10926.0,
        "duration_s": 3213.0,
        "metrics": {
            "avg_pace_s_per_km": 294.1,
            "avg_gap_s_per_km": 293.7,
            "avg_hr": 155.4,
            "max_hr": 166.0,
            "hr_reserve_pct": 73.4,
            "hr_zones_s": [24.0, 404.0, 2481.0, 297.0, 8.0],
            "efficiency_factor": 1.32,
            "aerobic_decoupling_pct": -0.9,
            "avg_cadence": 175.0,
            "cadence_cv": 0.033,
            "pace_cv": 0.039,
            "late_fade_pct": -5.3,
            "gct_ms": 248.9,
            "vertical_ratio_pct": 7.58,
            "vertical_oscillation_cm": 8.83,
            "normalized_power_w": 400.0,
            "avg_power_w": 397.6,
            "ftp_w": 403.0,
            "intensity_factor": 0.99,
            "variability_index": 1.006,
            "aerobic_training_effect": 4.6,
            "anaerobic_training_effect": 0.4,
            "effective_vdot": 47.7,
            "reference_anchor": 65.4,
        },
        "prior": None,
        "trail_count_90d": 0,
    }
    for preset in PRESETS:
        ev = score_local(dump({"data": sample_packet}), {"model": preset}, SingleEvaluationOutput)
        checked = guard(ev, None, 0)
        assert checked["run_type_inferred"] == "progression_run"
        assert 55 <= checked["single_scores"]["ability_score"] <= 80
        assert checked["single_scores"]["quality_score"] >= 85
        assert checked["overall_scores_update"]["road_delta"] == 0.0
        assert checked["overall_scores_update"]["trail_confidence"] == "low"
        assert "5k" in checked["overall_scores_update"]["estimated_race_times"]


def test_local_algo_recovery_protection_and_missing_hr(store):
    prior = {
        "road_ability_score": 72.0,
        "road_delta": 0.0,
        "road_five_dimensions": {
            "endurance": 72.0,
            "speed": 72.0,
            "aerobic_efficiency": 72.0,
            "running_economy": 72.0,
            "consistency": 72.0,
        },
        "trail_ability_score": 66.0,
        "trail_delta": 0.0,
        "trail_confidence": "low",
        "trail_breakdown": {
            "road_base": 72.0,
            "climbing": 60.0,
            "trail_gap_efficiency": 64.0,
            "mountain_endurance": 60.0,
        },
    }
    recovery_packet = {
        "subtype": "road_run",
        "distance_m": 6000.0,
        "duration_s": 2400.0,  # slow 6:40/km recovery jog
        "metrics": {
            "avg_pace_s_per_km": 400.0,
            "avg_hr": 136.0,
            "max_hr": 144.0,
            "hr_reserve_pct": 58.5,
            "hr_zones_s": [300.0, 2000.0, 100.0, 0.0, 0.0],
            "aerobic_decoupling_pct": 1.2,
            "pace_cv": 0.025,
            "late_fade_pct": 0.2,
            "avg_cadence": 170.0,
            "cadence_cv": 0.025,
            "effective_vdot": 38.0,
            "reference_anchor": 46.0,
        },
        "prior": prior,
        "trail_count_90d": 0,
    }
    ev = score_local(dump({"data": recovery_packet}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    checked = guard(ev, prior, 0)
    assert checked["run_type_inferred"] in {"recovery_run", "easy_run"}
    assert checked["single_scores"]["quality_score"] >= 80
    assert checked["overall_scores_update"]["road_delta"] >= 0.0

    # Missing HR & biomechanics should still succeed cleanly without crash or harsh penalty
    no_hr_packet = {
        "subtype": "trail_run",
        "distance_m": 15000.0,
        "duration_s": 6300.0,
        "metrics": {
            "avg_pace_s_per_km": 420.0,
            "avg_gap_s_per_km": 330.0,
            "avg_hr": None,
            "elevation_gain_m": 850.0,
            "climbing_vam_m_per_h": 720.0,
            "late_fade_pct": 3.5,
            "effective_vdot": 42.0,
        },
        "prior": prior,
        "trail_count_90d": 3,
    }
    ev_trail = score_local(dump({"data": no_hr_packet}), {"model": "trail_focus"}, SingleEvaluationOutput)
    checked_trail = guard(ev_trail, prior, 3)
    assert checked_trail["overall_scores_update"]["trail_confidence"] == "medium"
    assert checked_trail["single_scores"]["quality_breakdown"]["heart_rate_control"] == 80.0


def test_local_algo_full_replay_window_and_baseline(store, tmp_path):
    store.update("ai", {"active": "local_algo"})
    seed(store, tmp_path, 6)
    executor = Executor(store)
    manager = TaskManager(store, None, None, Engine(store, executor))
    task_id = manager.submit("full_replay", {"granularity": "window_batch", "window_size": 5})["task_id"]
    ctx = Context(manager, task_id)
    manager.engine.score(ctx, "full_replay", None, {"granularity": "window_batch", "window_size": 5})
    snaps = store.rows("SELECT road_ability_score FROM ability_snapshots WHERE is_current=1")
    assert len(snaps) == 6

    baseline = score_local(
        dump(
            {
                "data": {
                    "task": "历史初始化基线报告",
                    "count": 6,
                    "from": "2025-01-01",
                    "to": "2025-02-15",
                    "latest": {
                        "road_ability_score": 66.7,
                        "trail_ability_score": 62.2,
                        "trail_confidence": "low",
                        "road_five_dimensions": {
                            "endurance": 66.0,
                            "speed": 70.0,
                            "aerobic_efficiency": 68.0,
                            "running_economy": 75.0,
                            "consistency": 54.0,
                        },
                        "estimated_race_times": {"10k": "42:00 - 43:30", "half_marathon": "1:33:00 - 1:37:00"},
                    },
                }
            }
        ),
        {"model": "balanced_v1"},
        BaselineReportOutput,
    )
    assert "66.7" in baseline.headline and len(baseline.recommendations) >= 2

    # Window batch contract check
    w_out = score_local(
        dump(
            {
                "data": {
                    "ordered_activities": [
                        {"activity_id": "a1", "subtype": "road_run", "distance_m": 8000, "duration_s": 2400, "prior": None, "trail_count_90d": 0},
                        {"activity_id": "a2", "subtype": "road_run", "distance_m": 10000, "duration_s": 2900, "prior": None, "carry_from": "a1", "trail_count_90d": 0},
                    ]
                }
            }
        ),
        {"model": "balanced_v1"},
        WindowBatchEvaluationOutput,
    )
    assert [i.activity_id for i in w_out.items] == ["a1", "a2"]


def test_local_algo_http_endpoint_and_legacy_db_compat(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Simulate pre-upgrade DB containing only old 4 providers
        old_ai = app.state.store.settings("ai")
        old_ai["providers"].pop("local_algo")
        app.state.store.put("ai", old_ai)
        # Store.settings() must merge defaults seamlessly
        resp = client.get("/api/v1/settings")
        assert resp.status_code == 200 and "local_algo" in resp.json()["ai"]["providers"]
        # One-click sample test for local_algo passes out of the box
        test_resp = client.post("/api/v1/ai/providers/test", json={"provider": "local_algo"})
        assert test_resp.status_code == 200 and test_resp.json()["ok"] is True


def test_winter_opening_hr_artifact_and_garmin_auto_lap_segments():
    # Simulate 20-minute run where opening 6 minutes have elevated dry-strap/PPG HR (~170)
    # while running slower (3.1 m/s), then HR snaps down to 150 while speeding up (3.3 m/s).
    points = []
    for sec in range(1200):
        early = sec < 360
        points.append(
            {
                "time": float(sec),
                "dt": 1.0,
                "distance": sec * (3.1 if early else 3.3),
                "speed": 3.1 if early else 3.3,
                "alt": 40.0,
                "hr": 170.0 + (sec % 7) if early else 150.0 + (sec % 3),
                "spm": 173.0,
                "lat": 40.0,
                "lon": 116.4 + sec * 0.00001,
                "gct_ms": 250.0,
                "vertical_mm": 88.0,
                "vertical_ratio": 7.6,
                "stride_mm": 1150.0,
                "power": 380.0 if early else 400.0,
            }
        )
    cleaned = clean_heart(points, 190)
    assert cleaned >= 200
    remaining_max = max(p["hr"] for p in points if p["hr"] is not None)
    assert remaining_max <= 155.0

    # Auto-1km laps with Garmin timestamp==start_time must NOT turn entire run into warmup
    parsed = {
        "start": 0.0,
        "subtype": "road_run",
        "raw_distance": 3840.0,
        "duration": 1200.0,
        "elapsed": 1200.0,
        "samples": [
            {**pt, "hr": 152.0} for pt in points
        ],
        "laps": [(0.0, 320.0), (320.0, 640.0), (640.0, 960.0), (960.0, 1200.0)],
        "lap_details": [
            {"start": 0.0, "end": 320.0, "trigger": "distance", "intensity": "active"},
            {"start": 320.0, "end": 640.0, "trigger": "distance", "intensity": "active"},
            {"start": 640.0, "end": 960.0, "trigger": "distance", "intensity": "active"},
            {"start": 960.0, "end": 1200.0, "trigger": "session_end", "intensity": "active"},
        ],
    }
    res = calibrate(parsed, {}, Profile().model_dump())
    seg_types = {seg["type"] for seg in res["metrics"]["segments"]}
    assert "main" in seg_types


def test_trail_climb_to_descent_does_not_false_mask_hr():
    # Trail run starting with a 6-min +10% climb (slow ground speed 2.1 m/s, high HR 172),
    # then cresting into a -9% descent (faster ground speed 3.3 m/s, HR naturally drops to 148).
    # Must NOT be mistaken for optical HR drift (both with and without power sensor).
    for with_power in (False, True):
        samples = []
        dist = 0.0
        alt = 100.0
        for sec in range(1200):
            climbing = sec < 360
            spd = 2.1 if climbing else 3.3
            grade = 0.10 if climbing else -0.09
            dist += spd
            alt += spd * grade
            samples.append(
                {
                    "time": float(sec),
                    "dt": 1.0,
                    "distance": dist,
                    "speed": spd,
                    "alt": alt,
                    "hr": 172.0 + (sec % 3) if climbing else 148.0 + (sec % 3),
                    "spm": 162.0 if climbing else 176.0,
                    "lat": 40.0,
                    "lon": 116.1 + sec * 0.00001,
                    "gct_ms": 265.0,
                    "vertical_mm": 85.0,
                    "vertical_ratio": 7.8,
                    "stride_mm": 900.0,
                    "power": (420.0 if climbing else 290.0) if with_power else None,
                }
            )
        parsed = {
            "start": 0.0,
            "subtype": "trail_run",
            "raw_distance": dist,
            "duration": 1200.0,
            "elapsed": 1200.0,
            "samples": samples,
            "laps": [],
        }
        res = calibrate(parsed, {}, Profile().model_dump())
        assert res["logs"][1]["applied"] is False
        assert res["metrics"]["max_hr"] >= 172.0


def test_v2_dual_channel_hr_fusion_treadmill_decoupling_and_progressive_drift():
    # 1. External strap dry-electrode drift (182 bpm) repaired seamlessly via secondary wrist HR (136 bpm)
    samples = []
    for sec in range(2400):
        early = sec < 360
        spd = 3.0 + (0.35 * sec / 2400.0)  # Progressive speedup 3.0 -> 3.35 m/s
        pwr = 340.0 + (45.0 * sec / 2400.0)
        # True physiological HR rises with effort AND has genuine +8 bpm/h cardiac drift
        true_hr = 95.0 + 0.14 * pwr + 8.0 * (sec / 3600.0)
        samples.append(
            {
                "time": float(sec),
                "dt": 1.0,
                "distance": sec * 3.15,
                "speed": spd,
                "alt": None,  # Also tests treadmill / no-altitude GAP & decoupling fallback!
                "hr": 182.0 if early else round(true_hr, 1),
                "hr_wrist": round(true_hr, 1),
                "spm": 174.0,
                "lat": None,
                "lon": None,
                "gct_ms": 250.0,
                "vertical_mm": 86.0,
                "vertical_ratio": 7.5,
                "stride_mm": 1120.0,
                "power": pwr,
            }
        )
    parsed = {
        "start": 0.0,
        "subtype": "treadmill_run",
        "raw_distance": 7560.0,
        "duration": 2400.0,
        "elapsed": 2400.0,
        "samples": samples,
        "laps": [],
        "session_meta": {"hr_source": "external_strap"},
        "device_profile": {"max_hr": 188, "rest_hr": 52, "threshold_hr": 168},
    }
    res = calibrate(parsed, {"distance_m": 7560.0}, Profile().model_dump())
    m = res["metrics"]
    # Dual-channel fusion repaired opening without leaving holes or inflating max_hr to 182
    assert m["max_hr"] <= 165.0
    assert m["hr_cleaned_ratio"] >= 0.10
    assert m["banister_trimp"] is not None and m["banister_trimp"] > 45.0
    # Treadmill gets GAP, EF, steady-state VO2max, and positive effort-aligned drift (not None or negative!)
    assert m["avg_gap_s_per_km"] is not None
    assert m["efficiency_factor"] is not None
    assert m["steady_state_vo2max"] is not None
    assert m["cardiac_drift_bpm_per_h"] is not None and m["cardiac_drift_bpm_per_h"] > 3.0
    assert m["aerobic_decoupling_pct"] is not None and m["aerobic_decoupling_pct"] > 1.5


def test_v2_cooldown_walk_trail_isolation_structured_threshold_and_option_a_durability():
    prior = {
        "road_ability_score": 68.0,
        "road_delta": 0.0,
        "road_five_dimensions": {
            "endurance": 67.0,
            "speed": 65.0,
            "aerobic_efficiency": 67.0,
            "running_economy": 73.0,
            "consistency": 73.0,
        },
        "trail_ability_score": 62.0,
        "trail_delta": 0.0,
        "trail_confidence": "medium",
        "trail_breakdown": {
            "road_base": 68.0,
            "climbing": 60.0,
            "trail_gap_efficiency": 58.0,
            "mountain_endurance": 56.0,
        },
    }

    # 1. Short cooldown walk/jog with noisy pace_cv must NOT be misclassified as interval_run or drop road score
    cooldown_pkt = {
        "subtype": "road_run",
        "distance_m": 1490.0,
        "duration_s": 780.0,
        "metrics": {
            "avg_pace_s_per_km": 524.0,
            "avg_hr": 121.0,
            "hr_reserve_pct": 50.7,
            "pace_cv": 0.18,
            "effective_vdot": 18.6,
        },
        "prior": prior,
        "trail_count_90d": 3,
    }
    ev_cd = score_local(dump({"data": cooldown_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    chk_cd = guard(ev_cd, prior, 3)
    assert chk_cd["run_type_inferred"] == "recovery_run"
    assert chk_cd["overall_scores_update"]["road_delta"] == 0.0

    # 2. Technical steep mountain trail run must NOT crash road score, and must lift mountain_endurance
    trail_pkt = {
        "subtype": "trail_run",
        "distance_m": 23000.0,
        "duration_s": 18000.0,
        "metrics": {
            "avg_pace_s_per_km": 782.0,
            "avg_hr": 148.0,
            "hr_reserve_pct": 70.6,
            "elevation_gain_m": 1840.0,
            "climbing_vam_m_per_h": 580.0,
            "aerobic_decoupling_pct": 3.2,
            "effective_vdot": 17.5,
        },
        "prior": prior,
        "trail_count_90d": 4,
    }
    ev_tr = score_local(dump({"data": trail_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    chk_tr = guard(ev_tr, prior, 4)
    assert chk_tr["run_type_inferred"] == "long_trail"
    assert chk_tr["overall_scores_update"]["road_delta"] >= 0.0
    assert chk_tr["overall_scores_update"]["trail_breakdown"]["mountain_endurance"] > 62.0

    # 3. Structured threshold workout (warmup + 2x7min @ 95% LTHR + cooldown) -> tempo_run; aborted -> recovery_run
    tempo_pkt = {
        "subtype": "road_run",
        "distance_m": 8340.0,
        "duration_s": 2570.0,
        "metrics": {
            "avg_pace_s_per_km": 308.0,
            "avg_hr": 147.0,
            "hr_reserve_pct": 69.9,
            "effective_rest_hr": 52,
            "effective_max_hr": 188,
            "effective_lthr": 168,
            "pace_cv": 0.13,
            "effective_vdot": 48.0,
            "workout_blocks": [
                {"intensity": "warmup", "duration_s": 600.0, "distance_m": 1700.0, "avg_hr": 131.0, "avg_speed_m_s": 2.83},
                {"intensity": "interval", "duration_s": 420.0, "distance_m": 1570.0, "avg_hr": 156.0, "avg_speed_m_s": 3.74},
                {"intensity": "recovery", "duration_s": 120.0, "distance_m": 315.0, "avg_hr": 144.0, "avg_speed_m_s": 2.62},
                {"intensity": "interval", "duration_s": 420.0, "distance_m": 1590.0, "avg_hr": 160.0, "avg_speed_m_s": 3.79},
                {"intensity": "cooldown", "duration_s": 600.0, "distance_m": 1650.0, "avg_hr": 138.0, "avg_speed_m_s": 2.75},
            ],
        },
        "prior": prior,
        "trail_count_90d": 3,
    }
    ev_t = score_local(dump({"data": tempo_pkt}), {"model": "speed_focus"}, SingleEvaluationOutput)
    chk_t = guard(ev_t, prior, 3, road_weights=PRESETS["speed_focus"]["road_weights"])
    assert chk_t["run_type_inferred"] == "tempo_run"

    # Aborted threshold (low HR work block) falls back to recovery/easy
    aborted_pkt = {
        **tempo_pkt,
        "metrics": {
            **tempo_pkt["metrics"],
            "avg_hr": 130.0,
            "hr_reserve_pct": 57.4,
            "workout_blocks": [
                {"intensity": "warmup", "duration_s": 600.0, "distance_m": 1650.0, "avg_hr": 124.0, "avg_speed_m_s": 2.75},
                {"intensity": "interval", "duration_s": 430.0, "distance_m": 1280.0, "avg_hr": 131.0, "avg_speed_m_s": 2.97},
                {"intensity": "cooldown", "duration_s": 760.0, "distance_m": 2230.0, "avg_hr": 134.0, "avg_speed_m_s": 2.93},
            ],
        },
    }
    ev_ab = score_local(dump({"data": aborted_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    assert ev_ab.run_type_inferred in {"recovery_run", "easy_run"}

    # 4. Option A recreational durability: low mileage produces slower marathon prediction than high mileage at same VDOT
    low_vol = {
        **tempo_pkt,
        "prior": None,
        "recent_history_summary": {"runs_6w": 8, "prior_run_count": 8, "weekly_km_6w": 20.0, "longest_run_km_6w": 10.0, "active_weeks_ratio_6w": 0.83},
    }
    high_vol = {
        **tempo_pkt,
        "prior": None,
        "recent_history_summary": {"runs_6w": 24, "prior_run_count": 24, "weekly_km_6w": 75.0, "longest_run_km_6w": 32.0, "active_weeks_ratio_6w": 1.0},
    }
    fm_low = score_local(dump({"data": low_vol}), {"model": "balanced_v1"}, SingleEvaluationOutput).overall_scores_update.estimated_race_times.marathon
    fm_high = score_local(dump({"data": high_vol}), {"model": "balanced_v1"}, SingleEvaluationOutput).overall_scores_update.estimated_race_times.marathon
    assert fm_low > fm_high


def test_pure_trail_cold_start_progression_and_downhill_control():
    import pytest

    # 1. Pure-trail athlete cold start (0 road runs): strong climbing VAM + good downhill control
    # Must NOT collapse from hiking raw effective_vdot=18; must produce 5D trail_breakdown & ITRA 20K-100K estimates
    pure_trail_pkt = {
        "subtype": "trail_run",
        "distance_m": 22000.0,
        "duration_s": 12600.0,
        "metrics": {
            "avg_pace_s_per_km": 572.0,
            "avg_gap_s_per_km": 355.0,
            "avg_hr": 152.0,
            "max_hr": 176.0,
            "hr_reserve_pct": 74.0,
            "elevation_gain_m": 1320.0,
            "elevation_loss_m": 1300.0,
            "climbing_vam_m_per_h": 690.0,
            "descending_vam_m_per_h": 1320.0,
            "climb_density_m_km": 60.0,
            "descent_density_m_km": 59.1,
            "itra_eq_km": 35.2,
            "aerobic_decoupling_pct": 2.6,
            "late_fade_pct": 2.0,
            "effective_vdot": 19.2,
            "terrain_pace_s_km": {"uphill": 740.0, "flat": 350.0, "downhill": 325.0},
        },
        "prior": None,
        "trail_count_90d": 1,
        "road_count_90d": 0,
        "recent_history_summary": {
            "runs_6w": 1,
            "prior_run_count": 0,
            "road_runs_prior": 0,
            "trail_runs_prior": 0,
            "weekly_km_6w": 22.0,
            "weekly_climb_m_6w": 1320.0,
            "longest_itra_eq_km_6w": 35.2,
            "active_weeks_ratio_6w": 0.5,
        },
    }
    ev1 = score_local(dump({"data": pure_trail_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    chk1 = guard(
        ev1,
        None,
        1,
        road_count=0,
        road_weights=PRESETS["balanced_v1"]["road_weights"],
        trail_weights=PRESETS["balanced_v1"]["trail_weights"],
    )
    ov1 = chk1["overall_scores_update"]
    tb1 = ov1["trail_breakdown"]
    assert set(tb1.keys()) == {
        "aerobic_base",
        "climbing",
        "trail_gap_efficiency",
        "mountain_endurance",
        "downhill_control",
    }
    assert tb1["aerobic_base"] >= 58.0
    assert tb1["downhill_control"] >= 60.0
    assert ov1["trail_ability_score"] >= 58.0
    assert ov1["road_confidence"] == "low"
    assert ov1["trail_confidence"] == "low"
    assert set(ov1["estimated_trail_times"].keys()) == {"20k", "30k", "50k", "100k"}
    assert all("-" in v for v in ov1["estimated_trail_times"].values())

    # 2. Pure-trail VK (uphill only, <80m descent): downhill_control must NOT be penalized for missing descent
    vk_pkt = {
        "subtype": "trail_run",
        "distance_m": 6000.0,
        "duration_s": 3300.0,
        "metrics": {
            "avg_pace_s_per_km": 550.0,
            "avg_gap_s_per_km": 320.0,
            "avg_hr": 162.0,
            "hr_reserve_pct": 80.0,
            "elevation_gain_m": 920.0,
            "elevation_loss_m": 15.0,
            "climbing_vam_m_per_h": 880.0,
            "descending_vam_m_per_h": None,
            "climb_density_m_km": 153.0,
            "itra_eq_km": 15.2,
            "aerobic_decoupling_pct": 1.8,
        },
        "prior": ov1,
        "trail_count_90d": 2,
        "road_count_90d": 0,
        "recent_history_summary": {
            "runs_6w": 2,
            "prior_run_count": 1,
            "road_runs_prior": 0,
            "trail_runs_prior": 1,
            "weekly_km_6w": 28.0,
            "weekly_climb_m_6w": 2240.0,
            "longest_itra_eq_km_6w": 35.2,
            "active_weeks_ratio_6w": 0.67,
        },
    }
    ev2 = score_local(dump({"data": vk_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    chk2 = guard(
        ev2,
        ov1,
        2,
        road_count=0,
        road_weights=PRESETS["balanced_v1"]["road_weights"],
        trail_weights=PRESETS["balanced_v1"]["trail_weights"],
    )
    ov2 = chk2["overall_scores_update"]
    assert ov2["trail_confidence"] == "medium"
    assert abs(ov2["trail_breakdown"]["downhill_control"] - tb1["downhill_control"]) <= 2.0

    # 3. Legacy 4-dim road_base input transparently normalizes into 5D trail_breakdown
    legacy_raw = ev1.model_dump(by_alias=True)
    legacy_raw["overall_scores_update"]["trail_breakdown"] = {
        "road_base": 65.0,
        "climbing": 61.0,
        "trail_gap_efficiency": 62.0,
        "mountain_endurance": 59.0,
    }
    legacy_raw["overall_scores_update"].pop("estimated_trail_times", None)
    legacy_raw["overall_scores_update"].pop("road_confidence", None)
    parsed_legacy = SingleEvaluationOutput.model_validate(legacy_raw)
    assert parsed_legacy.overall_scores_update.trail_breakdown.aerobic_base == 65.0
    assert parsed_legacy.overall_scores_update.trail_breakdown.downhill_control > 0
    assert parsed_legacy.overall_scores_update.estimated_trail_times.trail_50k

    # 4. Symmetric guardrails reject trail 5D weighted mismatch and recovery drop on trail
    bad_trail = ev2.model_copy(deep=True)
    bad_trail.overall_scores_update.trail_ability_score = min(
        100.0, ov2["trail_ability_score"] + 0.0
    )
    bad_trail.overall_scores_update.trail_breakdown.aerobic_base = 20.0
    bad_trail.overall_scores_update.trail_breakdown.climbing = 20.0
    with pytest.raises(ValueError, match="越野五维加权"):
        guard(
            bad_trail,
            ov1,
            2,
            road_count=0,
            trail_weights=PRESETS["balanced_v1"]["trail_weights"],
        )

    bad_rec = ev2.model_copy(deep=True)
    bad_rec.run_type_inferred = "recovery_run"
    bad_rec.single_scores.quality_score = 86.0
    bad_rec.overall_scores_update.trail_delta = -0.8
    bad_rec.overall_scores_update.trail_ability_score = round(ov1["trail_ability_score"] - 0.8, 1)
    for k in ("aerobic_base", "climbing", "trail_gap_efficiency", "mountain_endurance", "downhill_control"):
        setattr(bad_rec.overall_scores_update.trail_breakdown, k, bad_rec.overall_scores_update.trail_ability_score)
    with pytest.raises(ValueError, match="优质恢复跑不得因慢配速降低长期能力总分"):
        guard(bad_rec, ov1, 2, road_count=0)



