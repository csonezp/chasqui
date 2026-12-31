from conftest import seed
from fastapi.testclient import TestClient

from chasqui.ai.local_algo import PRESETS, score_local
from chasqui.ai.providers import Executor
from chasqui.ai.schemas import BaselineReportOutput, SingleEvaluationOutput, WindowBatchEvaluationOutput
from chasqui.config import Profile, dump
from chasqui.fit.calibration import calibrate, clean_heart
from chasqui.fit.features import estimate_vdot, vdot_to_ability_score
from chasqui.scoring.engine import Engine, guard
from chasqui.server.app import create_app
from chasqui.server.task_manager import Context, TaskManager


def test_road_summary_speed_uses_timed_performance_with_weak_confidence():
    def speed(metrics, elapsed=None):
        packet = {
            "subtype": "road_run",
            "distance_m": 5000,
            "duration_s": 1500,
            "elapsed_duration_s": elapsed,
            "metrics": metrics,
        }
        result = guard(score_local(dump({"data": packet}), {}, SingleEvaluationOutput), None, 0, road_count=1)
        return result["overall_scores_update"]["road_five_dimensions"]["speed"]

    vdot = estimate_vdot(5000, 1500)
    timed = vdot_to_ability_score(vdot)
    weak_estimate = round(timed * 0.96, 1)
    assert speed({}) == timed
    assert speed({}, elapsed=2500) == weak_estimate
    assert speed({"avg_gap_s_per_km": 350}) == weak_estimate
    assert speed({"avg_gap_s_per_km": 280}) == vdot_to_ability_score(estimate_vdot(1500 * 1000 / 280, 1500))
    assert speed({"best_mmp_vdot": 45.0}) == vdot_to_ability_score(45.0)
    assert speed({"avg_hr": 145, "hr_reserve_pct": 60, "effective_vdot": vdot}) == weak_estimate


def test_road_forecast_volume_distinguishes_a_new_log_from_inactivity(store, tmp_path):
    _, second_id = seed(store, tmp_path, 2)
    with store.write() as conn:
        conn.execute("UPDATE activities SET start_time_local='2025-08-01T09:00:00' WHERE activity_id=?", (second_id,))
    first, second = store.rows(
        "SELECT start_time_local, calibrated_distance_m FROM activities ORDER BY start_time_local"
    )
    assert store.weekly_km_for_road_forecast([first], "2025-05-01") is None
    assert store.weekly_km_for_road_forecast([second], "2025-06-21") == round(second["calibrated_distance_m"] / 6000, 1)

    def marathon(weekly_km, prior_runs):
        packet = {
            "subtype": "road_run",
            "distance_m": 21097.5,
            "duration_s": 6600,
            "recent_history_summary": {
                "weekly_km_6w": weekly_km,
                "longest_run_km_6w": 21.1,
                "runs_6w": 1,
                "prior_run_count": prior_runs,
            },
        }
        result = score_local(dump({"data": packet}), {}, SingleEvaluationOutput)
        return result.overall_scores_update.estimated_race_times.marathon

    assert marathon(3.5, 0) == marathon(None, 0)
    assert marathon(3.5, 4) != marathon(None, 4)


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


def test_decoupled_physiology_variants_and_critical_speed():
    from chasqui.ai.local_algo import DEFAULT_PHYSIOLOGY_VARIANT, PHYSIOLOGY_VARIANTS
    from chasqui.ai.physiology import fit_critical_speed

    assert DEFAULT_PHYSIOLOGY_VARIANT == "v2.4+"
    assert DEFAULT_PHYSIOLOGY_VARIANT in PHYSIOLOGY_VARIANTS

    # 1. Valid 2-parameter Critical Speed fit on synthetic hyperbolic MMP curve (CS=4.10 m/s, D'=210 m)
    mmp = {str(t): round(4.10 + 210.0 / t, 4) for t in (180, 300, 600, 1200, 1800, 2700)}
    cs_res = fit_critical_speed(mmp)
    assert cs_res is not None
    assert abs(cs_res["cs_m_s"] - 4.10) < 0.02
    assert abs(cs_res["d_prime_m"] - 210.0) < 5.0
    assert cs_res["r2"] >= 0.999 and cs_res["cs_vdot"] is not None

    # Insufficient windows (<3) returns None cleanly
    assert fit_critical_speed({"300": 4.5, "600": 4.2}) is None

    # 2. All decoupled Layer-1 variants (v2.0..v2.4) execute cleanly through score_local + guard
    #    and produce strictly monotonic race & trail finish intervals
    pkt = {
        "subtype": "road_run",
        "distance_m": 12000.0,
        "duration_s": 3420.0,
        "metrics": {
            "avg_pace_s_per_km": 285.0,
            "avg_gap_s_per_km": 285.0,
            "avg_hr": 158.0,
            "max_hr": 170.0,
            "hr_reserve_pct": 75.5,
            "aerobic_decoupling_pct": 1.8,
            "pace_cv": 0.032,
            "effective_vdot": 49.5,
        },
        "prior": None,
        "trail_count_90d": 2,
        "road_count_90d": 8,
        "recent_history_summary": {
            "runs_6w": 18,
            "prior_run_count": 17,
            "weekly_km_6w": 55.0,
            "longest_run_km_6w": 24.0,
            "weekly_climb_6w": 900.0,
            "longest_itra_eq_km_6w": 36.0,
            "active_weeks_ratio_6w": 1.0,
            "rolling_90d_mmp_gap_speed_m_s": mmp,
        },
    }

    def _mid_sec(iv_str: str) -> float:
        lo_s, hi_s = iv_str.split(" - ")

        def _parse(tok: str) -> float:
            if "h" in tok:
                h, m = tok.split("h")
                return int(h) * 3600 + int(m.rstrip("m")) * 60
            parts = [int(x) for x in tok.split(":")]
            return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]

        return 0.5 * (_parse(lo_s) + _parse(hi_s))

    for ver in PHYSIOLOGY_VARIANTS:
        ev = score_local(
            dump({"data": pkt}),
            {"model": "balanced_v1", "physiology_variant": ver},
            SingleEvaluationOutput,
        )
        chk = guard(
            ev,
            None,
            2,
            road_count=8,
            road_weights=PRESETS["balanced_v1"]["road_weights"],
            trail_weights=PRESETS["balanced_v1"]["trail_weights"],
        )
        rt = chk["overall_scores_update"]["estimated_race_times"]
        tt = chk["overall_scores_update"]["estimated_trail_times"]
        assert _mid_sec(rt["5k"]) < _mid_sec(rt["10k"]) < _mid_sec(rt["half_marathon"]) < _mid_sec(rt["marathon"])
        assert _mid_sec(tt["20k"]) < _mid_sec(tt["30k"]) < _mid_sec(tt["50k"]) < _mid_sec(tt["100k"])


def test_engine_injects_90d_rolling_mmp_and_critical_speed(store, tmp_path):
    import json

    store.update("ai", {"active": "local_algo"})
    seed(store, tmp_path, 3)

    # Inject valid hyperbolic MMP curves into seeded activities' metrics_json
    mmp_a = {"180": 4.95, "300": 4.65, "600": 4.35, "1200": 4.18}
    mmp_b = {"300": 4.70, "600": 4.40, "1200": 4.22, "1800": 4.15, "2700": 4.10}
    rows = store.rows("SELECT activity_id, calibration_version, metrics_json FROM activity_metrics WHERE is_current=1")
    with store.write() as conn:
        for idx, row in enumerate(rows):
            m = json.loads(row["metrics_json"])
            m["mmp_gap_speed_m_s"] = mmp_a if idx == 0 else mmp_b
            conn.execute(
                "UPDATE activity_metrics SET metrics_json=? WHERE activity_id=? AND calibration_version=?",
                (dump(m), row["activity_id"], row["calibration_version"]),
            )

    captured_summaries = []
    real_executor = Executor(store)
    orig_call = real_executor.call

    def spy_call(provider, cfg, prompt, schema, context=None):
        data = json.loads(prompt).get("data", {})
        if "recent_history_summary" in data:
            captured_summaries.append(data["recent_history_summary"])
        return orig_call(provider, cfg, prompt, schema, context=context)

    real_executor.call = spy_call
    manager = TaskManager(store, None, None, Engine(store, real_executor))
    task_id = manager.submit("full_replay", {"granularity": "per_item"})["task_id"]
    manager.engine.score(Context(manager, task_id), "full_replay", None, {"granularity": "per_item"})

    assert len(captured_summaries) == 3
    last_summary = captured_summaries[-1]
    assert last_summary["rolling_90d_mmp_gap_speed_m_s"]["180"] == 4.95
    assert last_summary["rolling_90d_mmp_gap_speed_m_s"]["2700"] == 4.10
    assert last_summary["cs_vdot_90d"] is not None and last_summary["cs_vdot_90d"] > 45.0
    assert last_summary["cs_m_s_90d"] is not None and 3.8 <= last_summary["cs_m_s_90d"] <= 4.3
    assert last_summary["d_prime_m_90d"] is not None and 50.0 <= last_summary["d_prime_m_90d"] <= 350.0


def test_itra_performance_index_single_overall_guardrails_and_card():
    import json

    import pytest

    from chasqui.ai.physiology import (
        itra_category_and_points,
        itra_km_effort,
        predict_overall_itra_index,
        predict_single_itra_score,
    )
    from chasqui.feishu.cards import make_card

    # 1. Official ITRA km-effort & category points
    assert itra_km_effort(20.0, 1000.0) == 30.0
    assert itra_category_and_points(24.9) == ("XXS", 0)
    assert itra_category_and_points(30.0) == ("XS", 1)
    assert itra_category_and_points(52.0) == ("S", 2)
    assert itra_category_and_points(75.0) == ("M", 3)
    assert itra_category_and_points(150.0) == ("L", 4)
    assert itra_category_and_points(180.0) == ("XL", 5)
    assert itra_category_and_points(270.0) == ("XXL", 6)

    # 2. Single-run duration basis (<=15% pause -> elapsed; >15% non-race -> moving; race -> elapsed)
    assert predict_single_itra_score(4000, 400, 1800) is None  # < 5 km excluded
    assert predict_single_itra_score(6000, 100, 2000) is None  # < 8 km-eq excluded

    s_cont = predict_single_itra_score(20000, 1000, 9000, elapsed_duration_s=9900, is_race=False, hrr_pct=65.0)
    assert s_cont is not None
    assert s_cont["duration_basis"] == "elapsed"  # 9% pause <= 15%
    assert s_cont["category"] == "XS" and s_cont["itra_points"] == 1
    assert s_cont["potential_score"] is not None and s_cont["potential_score"] > s_cont["realized_score"] + 20

    s_paused = predict_single_itra_score(20000, 1000, 9000, elapsed_duration_s=13000, is_race=False, hrr_pct=65.0)
    assert s_paused is not None and s_paused["duration_basis"] == "moving"  # 30.8% pause > 15%
    assert s_paused["realized_score"] > s_cont["realized_score"]

    s_race = predict_single_itra_score(50000, 2500, 21000, elapsed_duration_s=26000, is_race=True, hrr_pct=84.0)
    assert s_race is not None and s_race["duration_basis"] == "elapsed"
    assert s_race["potential_score"] is None
    assert s_race["category"] == "M" and s_race["itra_points"] == 3

    # 3. Overall ITRA PI fusion: model_only -> hybrid -> race_anchored + 36m cutoff
    mids = {"20k": 8200.0, "30k": 13000.0, "50k": 23500.0, "100k": 55000.0}
    m_only = predict_overall_itra_index(mids, trail_history_36m=[], as_of_date="2026-12-01")
    assert m_only["source"] == "model_only" and m_only["history_best5_score"] is None
    assert m_only["range_high"] - m_only["range_low"] == 90

    hist_6 = [
        {"date": "2022-01-01", "distance_m": 50000, "elevation_gain_m": 2500, "moving_duration_s": 17000, "is_race": True},  # >36m ignored!
        {"date": "2026-10-01", "distance_m": 50000, "elevation_gain_m": 2500, "moving_duration_s": 21500, "is_race": True},
        {"date": "2026-08-01", "distance_m": 30000, "elevation_gain_m": 1500, "moving_duration_s": 11800, "is_race": True},
        {"date": "2026-05-01", "distance_m": 20000, "elevation_gain_m": 1000, "moving_duration_s": 7600, "is_race": True},
        {"date": "2026-02-01", "distance_m": 50000, "elevation_gain_m": 2500, "moving_duration_s": 21800, "is_race": True},
        {"date": "2025-11-01", "distance_m": 30000, "elevation_gain_m": 1500, "moving_duration_s": 12000, "is_race": True},
    ]
    hyb = predict_overall_itra_index(mids, trail_history_36m=hist_6[:3], as_of_date="2026-12-01")
    assert hyb["source"] == "hybrid" and hyb["sample_count_36m"] == 2
    anchored = predict_overall_itra_index(mids, trail_history_36m=hist_6, as_of_date="2026-12-01")
    assert anchored["source"] == "race_anchored" and anchored["sample_count_36m"] == 5
    assert anchored["history_best5_score"] is not None and anchored["score"] >= anchored["model_score"]

    # 4. Guardrail anchoring in algo_anchored mode + Feishu card rendering + legacy compat
    trail_pkt = {
        "subtype": "trail_run",
        "start_time_local": "2026-12-01T08:00:00",
        "distance_m": 20000.0,
        "duration_s": 10800.0,
        "elapsed_duration_s": 11200.0,
        "metrics": {
            "avg_pace_s_per_km": 540.0,
            "avg_gap_s_per_km": 350.0,
            "avg_hr": 144.0,
            "hr_reserve_pct": 66.0,
            "elevation_gain_m": 1000.0,
            "elevation_loss_m": 1000.0,
            "climbing_vam_m_per_h": 620.0,
            "aerobic_decoupling_pct": 2.5,
        },
        "prior": None,
        "trail_count_90d": 1,
        "road_count_90d": 0,
    }
    base_ev = score_local(dump({"data": trail_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    base_dict = base_ev.model_dump(by_alias=True)
    assert base_dict["single_scores"]["itra_score"] is not None
    assert base_dict["overall_scores_update"]["itra_index"] is not None

    # Tampered LLM ITRA score must be overridden back to deterministic baseline in algo_anchored mode
    tampered = json.loads(dump(base_dict))
    tampered["single_scores"]["itra_score"]["realized_score"] = 999
    tampered["overall_scores_update"]["itra_index"]["score"] = 999
    tampered["overall_scores_update"]["itra_index"]["range_high"] = 1000
    checked = guard(
        SingleEvaluationOutput.model_validate(tampered),
        None,
        1,
        algo_baseline=base_dict,
        collaboration_mode="algo_anchored",
        road_count=0,
    )
    assert checked["single_scores"]["itra_score"]["realized_score"] == base_dict["single_scores"]["itra_score"]["realized_score"]
    assert checked["overall_scores_update"]["itra_index"]["score"] == base_dict["overall_scores_update"]["itra_index"]["score"]

    # Invalid range bounds must raise ValueError when not anchored to a baseline
    bad_range = json.loads(dump(base_dict))
    bad_range["overall_scores_update"]["itra_index"]["range_low"] = 900
    bad_range["overall_scores_update"]["itra_index"]["score"] = 500
    with pytest.raises(ValueError, match="ITRA"):
        guard(SingleEvaluationOutput.model_validate(bad_range), None, 1, road_count=0)

    # Legacy JSON without ITRA fields validates cleanly
    legacy = json.loads(dump(base_dict))
    legacy["single_scores"].pop("itra_score", None)
    legacy["overall_scores_update"].pop("itra_index", None)
    parsed_legacy = SingleEvaluationOutput.model_validate(legacy)
    assert parsed_legacy.single_scores.itra_score is None
    assert parsed_legacy.overall_scores_update.itra_index is None

    # Feishu card includes single & overall ITRA scores for trail runs
    card = make_card(
        "single_run",
        {
            "activity_id": "t1",
            "title": "香山越野拉练",
            "run_subtype": "trail_run",
            "discipline_profile": "trail_only",
            "result": checked,
            "distance_m": 20000.0,
            "duration_s": 10800.0,
            "metrics": {"elevation_gain_m": 1000.0, "avg_pace_s_per_km": 540.0},
        },
    )
    card_txt = json.dumps(card, ensure_ascii=False)
    assert "本场 ITRA" in card_txt and "综合 ITRA 预估" in card_txt

    # Road activity must NOT emit single-run itra_score
    road_pkt = {**trail_pkt, "subtype": "road_run", "metrics": {"avg_pace_s_per_km": 300.0, "elevation_gain_m": 20.0}}
    road_ev = score_local(dump({"data": road_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    assert road_ev.single_scores.itra_score is None
    assert road_ev.overall_scores_update.itra_index is not None








def test_itra_refit_respects_frozen_model_in_local_and_anchored_replays(store, tmp_path):
    import json

    from chasqui.ai.physiology import (
        itra_score_from_time,
        predict_overall_itra_index,
        predict_single_itra_score,
    )

    class LocalOrStubExecutor:
        def call(self, name, config, prompt, schema, *, context=None):
            # The remote answer deliberately uses legacy ITRA. Its anchored result must use the frozen model.
            return score_local(prompt, config if name == "local_algo" else {"itra_score_model": "legacy"}, schema)

    seed(store, tmp_path, 2)
    with store.write() as conn:
        conn.execute("UPDATE activities SET run_subtype='trail_run'")
    manager = TaskManager(store, None, None, Engine(store, LocalOrStubExecutor()))
    for model_name in ("wr_v2", "course_refit_v1"):
        for provider, granularity in (("local_algo", "per_item"), ("llm_api", "window_batch")):
            store.update(
                "ai",
                {"active": provider, "collaboration_mode": "algo_anchored", "itra_score_model": model_name},
            )
            params = {"granularity": granularity, "window_size": 2}
            ctx = Context(manager, manager.submit("full_replay", params)["task_id"])
            manager.engine.freeze(ctx, "full_replay", None, params)
            store.update("ai", {"itra_score_model": "legacy"})
            manager.engine.score(ctx, "full_replay", None, params)
            rows = store.rows("SELECT output_json FROM activity_evaluations WHERE is_current=1")
            assert len(rows) == 2
            for row in rows:
                out = json.loads(row["output_json"])
                score = out["single_scores"]["itra_score"]
                ov = out["overall_scores_update"]["itra_index"]
                assert score["estimate_method"] == model_name
                assert score["range_low"] <= score["realized_score"] <= score["range_high"]
                assert ov["estimate_method"] == model_name

    # Out-of-domain inputs for course_refit_v1 explicitly fall back to legacy; wr_v2 stays valid across all distances.
    out_of_domain = predict_single_itra_score(200_000, 4000, 110_000, score_model="course_refit_v1")
    legacy = predict_single_itra_score(200_000, 4000, 110_000, score_model="legacy")
    wr = predict_single_itra_score(200_000, 4000, 110_000)
    assert out_of_domain == legacy
    assert out_of_domain["estimate_method"] == "legacy"
    assert wr["estimate_method"] == "wr_v2"
    assert wr["realized_score"] < legacy["realized_score"]

    # Verified reference spot-checks on official single-race scores
    assert (
        predict_single_itra_score(22000, 670, 11399, is_race=True, score_model="course_refit_v1")["realized_score"]
        == 363
    )
    assert predict_single_itra_score(49440, 2521, 15945, is_race=True)["realized_score"] == 890  # Tsaigu 50 (actual 891)
    assert predict_single_itra_score(160500, 1720, 48703, is_race=True)["realized_score"] == 828  # Javelina 100mi (actual 836)

    # Asymmetric descent: loop (D- == D+) matches omitted D-; pure uphill VK (D- == 0) reduces reference time properly.
    loop_no_loss = itra_score_from_time(20.0, 1000.0, 10000.0)
    loop_with_loss = itra_score_from_time(20.0, 1000.0, 10000.0, elev_loss_m=1000.0)
    vk_uphill_only = itra_score_from_time(10.6, 1290.0, 3332.0, elev_loss_m=0.0)
    assert loop_no_loss == loop_with_loss
    assert 960 <= vk_uphill_only <= 990  # Neirivue Moleson 2026 actual 987

    # Overall ITRA index respects score_model across both model brackets and 36m history
    mids = {"20k": 9600.0, "30k": 15300.0, "50k": 27300.0, "100k": 67500.0}
    ov_wr = predict_overall_itra_index(mids, score_model="wr_v2")
    ov_leg = predict_overall_itra_index(mids, score_model="legacy")
    assert ov_wr["estimate_method"] == "wr_v2" and ov_leg["estimate_method"] == "legacy"
    assert ov_wr["model_score"] < ov_leg["model_score"] - 35


def test_custom_goal_predictor_anchors_monotonicity_and_target_parser():
    from chasqui.ai.local_algo import (
        _estimate_race_times,
        estimate_goal_prediction,
        estimate_trail_times,
        parse_target_duration_seconds,
    )

    snapshot = {
        "road_ability_score": 68.5,
        "road_confidence": "high",
        "road_five_dimensions": {
            "endurance": 66.0,
            "speed": 70.0,
            "aerobic_efficiency": 69.0,
            "running_economy": 67.0,
            "consistency": 74.0,
        },
        "trail_ability_score": 64.0,
        "trail_confidence": "medium",
        "trail_breakdown": {
            "aerobic_base": 68.0,
            "climbing": 63.0,
            "trail_gap_efficiency": 64.0,
            "mountain_endurance": 61.0,
            "downhill_control": 62.0,
        },
    }

    # 1. Exact anchor alignment with standard 4-bracket Dashboard road & trail predictions
    std_road = _estimate_race_times(
        68.5,
        69.0,
        66.0,
        70.0,
        74.0,
        weekly_km=52.0,
        longest_km=24.0,
        cs_vdot=49.5,
    )
    for key, dist_km in (("5k", 5.0), ("10k", 10.0), ("half_marathon", 21.0975), ("marathon", 42.195)):
        pred = estimate_goal_prediction(
            {"type": "road", "distance_km": dist_km, "elevation_m": 0, "target": ""},
            snapshot,
            weekly_km=52.0,
            longest_km=24.0,
            cs_vdot=49.5,
        )
        assert pred is not None
        assert pred["estimated_range"] == std_road[key]
        assert pred["itra_category"] is None and pred["expected_itra_score"] is None

    std_trail = estimate_trail_times(
        64.0,
        snapshot["trail_breakdown"],
        weekly_climb=1200.0,
        longest_itra_eq_km=36.0,
    )
    for key, dist_km, elev_m, cat, pts in (
        ("20k", 20.0, 1000.0, "XS", 1),
        ("30k", 30.0, 1500.0, "S", 2),
        ("50k", 50.0, 2500.0, "M", 3),
        ("100k", 100.0, 5000.0, "L", 4),
    ):
        pred = estimate_goal_prediction(
            {"type": "trail", "distance_km": dist_km, "elevation_m": elev_m, "target": ""},
            snapshot,
            weekly_climb=1200.0,
            longest_itra_eq_km=36.0,
        )
        assert pred is not None
        assert pred["estimated_range"] == std_trail[key]
        assert pred["itra_category"] == cat and pred["itra_points"] == pts
        assert pred["expected_itra_score"] is not None and 100 <= pred["expected_itra_score"] <= 1000

    # 2. Strict monotonicity across custom distances & climb sensitivity
    road_mids = [
        estimate_goal_prediction({"type": "road", "distance_km": d, "elevation_m": 0}, snapshot)["mid_seconds"]
        for d in (5.0, 15.0, 21.0975, 30.0, 42.195, 60.0)
    ]
    assert road_mids == sorted(road_mids) and len(set(road_mids)) == len(road_mids)
    flat_hm = estimate_goal_prediction({"type": "road", "distance_km": 21.1, "elevation_m": 0}, snapshot)["mid_seconds"]
    hilly_hm = estimate_goal_prediction({"type": "road", "distance_km": 21.1, "elevation_m": 320}, snapshot)["mid_seconds"]
    assert hilly_hm > flat_hm

    trail_mids = [
        estimate_goal_prediction({"type": "trail", "distance_km": d, "elevation_m": e}, snapshot)["mid_seconds"]
        for d, e in ((15.0, 600.0), (35.0, 1800.0), (68.0, 3800.0), (168.0, 9500.0))
    ]
    assert trail_mids == sorted(trail_mids) and len(set(trail_mids)) == len(trail_mids)
    gentle_30 = estimate_goal_prediction({"type": "trail", "distance_km": 30.0, "elevation_m": 500.0}, snapshot)["mid_seconds"]
    steep_30 = estimate_goal_prediction({"type": "trail", "distance_km": 30.0, "elevation_m": 2500.0}, snapshot)["mid_seconds"]
    assert steep_30 > gentle_30

    # 3. Target duration parser formats
    assert parse_target_duration_seconds("1:35:00", 5700) == 5700.0
    assert parse_target_duration_seconds("42:30", 2600) == 2550.0  # MM:SS for 10K
    assert parse_target_duration_seconds("6:30", 25000) == 23400.0  # H:MM for 50K trail
    assert parse_target_duration_seconds("6h30m", 25000) == 23400.0
    assert parse_target_duration_seconds("6小时30分", 25000) == 23400.0
    assert parse_target_duration_seconds("3小时半", 12500) == 12600.0
    assert parse_target_duration_seconds("破4", 13800) == 14400.0
    assert parse_target_duration_seconds("破330", 12800) == 12600.0
    assert parse_target_duration_seconds("sub 40", 2500) == 2400.0
    assert parse_target_duration_seconds("安全完赛", 14000) is None

    # 4. Target status classification & cold-start / invalid-distance guards
    easy_goal = estimate_goal_prediction({"type": "road", "distance_km": 10.0, "target": "1:05:00"}, snapshot)
    assert easy_goal["target_status"] == "achievable"
    hard_goal = estimate_goal_prediction({"type": "road", "distance_km": 42.195, "target": "2:30:00"}, snapshot)
    assert hard_goal["target_status"] == "ambitious"
    assert estimate_goal_prediction({"type": "road", "distance_km": 21.1}, None) is None
    assert estimate_goal_prediction({"type": "road", "distance_km": 0}, snapshot) is None
