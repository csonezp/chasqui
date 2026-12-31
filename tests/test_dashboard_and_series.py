import json
import sqlite3
import struct
import time
from datetime import UTC, datetime

from conftest import FIT_EPOCH, START, FakeExecutor, make_fit
from fastapi.testclient import TestClient
from fitdecode.utils import compute_crc

from chasqui.config import Files, dump
from chasqui.db.repositories import Store
from chasqui.fit.parser import read_fit
from chasqui.fit.splits import kilometer_splits
from chasqui.garmin.dedup import ingest
from chasqui.server.app import create_app


def make_gps_pause_fit(start=START, duration=2400, step=1, distance=8500, pause_at=600, pause_len=40, timer_events=False):
    """Build a GPS activity with a recording gap and optional FIT timer events."""
    raw = bytearray()

    def definition(local, message, fields):
        raw.extend(struct.pack("<BBBHB", 0x40 + local, 0, 0, message, len(fields)))
        for field in fields:
            raw.extend(bytes(field))

    def record(local, fmt, *values):
        raw.extend(bytes([local]) + struct.pack("<" + fmt, *values))

    stamp = start - FIT_EPOCH
    definition(0, 0, [(0, 1, 0), (4, 4, 0x86)])
    record(0, "BI", 4, stamp)
    # timestamp(253), lat(0), lon(1), distance(5), speed(6), hr(3), cadence(4), altitude(2)
    definition(
        1,
        20,
        [
            (253, 4, 0x86),
            (0, 4, 0x85),
            (1, 4, 0x85),
            (5, 4, 0x86),
            (6, 2, 0x84),
            (3, 1, 2),
            (4, 1, 2),
            (2, 2, 0x84),
        ],
    )
    semi_per_deg = (1 << 31) / 180.0
    base_lat = 40.015
    base_lon = 116.392
    moving_s = duration - pause_len
    for sec in range(0, duration + 1, step):
        if pause_at < sec < pause_at + pause_len:
            continue
        eff_sec = sec if sec <= pause_at else sec - pause_len
        frac = eff_sec / max(1, moving_s)
        lat_semi = int((base_lat + frac * 0.018) * semi_per_deg)
        lon_semi = int((base_lon + frac * 0.012) * semi_per_deg)
        dist_cm = round(distance * 100 * frac)
        speed_mm = round((distance / moving_s) * 1000)
        alt_raw = round((50 + frac * 35 + 500) * 5)
        record(1, "IiiIHBBH", stamp + sec, lat_semi, lon_semi, dist_cm, speed_mm, 146, 86, alt_raw)

    if timer_events:
        definition(3, 21, [(253, 4, 0x86), (0, 1, 0), (1, 1, 0)])
        for sec, event_type in [(0, 0), (pause_at, 4), (pause_at + pause_len, 0), (duration, 4)]:
            record(3, "IBB", stamp + sec, 0, event_type)  # timer start / stop_all

    definition(2, 18, [(2, 4, 0x86), (5, 1, 0), (6, 1, 0), (7, 4, 0x86), (8, 4, 0x86), (9, 4, 0x86)])
    record(2, "IBBIII", stamp, 1, 0, duration * 1000, moving_s * 1000, distance * 100)
    header = struct.pack("<BBHI4s", 12, 0x10, 2100, len(raw), b".FIT")
    return bytes(header + raw + struct.pack("<H", compute_crc(header + raw)))


def test_sparse_fit_keeps_active_timer_between_stop_and_restart(tmp_path):
    fit = tmp_path / "sparse.fit"
    fit.write_bytes(make_gps_pause_fit(duration=360, step=90, distance=1200, pause_at=105, pause_len=120, timer_events=True))
    parsed = read_fit(fit)
    points = parsed["samples"]
    assert [p.get("timer_dt", p["dt"]) for p in points] == [0, 90, 60, 90]
    assert all(p["dt"] == 0 for p in points)
    first, tail = kilometer_splits(points, parsed["raw_distance"], parsed["subtype"])
    assert (first["time_s"], tail["time_s"]) == (200, 40)
    assert first["time_s"] + tail["time_s"] == parsed["duration"]


def test_schema_v2_to_v3_migration_preserves_scores(tmp_path):
    data_dir = tmp_path / "legacy_data"
    files = Files(data_dir)
    # Build a simulated Phase 1 v2 database (no full_series_path, series_precision, or periodic_reports)
    db_path = files.root / "run_analyzer.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE activities(
            activity_id TEXT PRIMARY KEY, garmin_activity_id TEXT UNIQUE, raw_fit_sha256 TEXT UNIQUE NOT NULL,
            fingerprint TEXT NOT NULL, conflict_flag INTEGER NOT NULL DEFAULT 0, source_type TEXT NOT NULL,
            sport_category TEXT NOT NULL DEFAULT 'running', run_subtype TEXT NOT NULL, title TEXT NOT NULL,
            start_time_utc TEXT NOT NULL, start_time_local TEXT NOT NULL, raw_distance_m REAL NOT NULL,
            calibrated_distance_m REAL NOT NULL, moving_duration_s REAL NOT NULL, elapsed_duration_s REAL,
            elevation_gain_m REAL, elevation_loss_m REAL, data_quality_grade TEXT NOT NULL,
            calibration_version TEXT NOT NULL, calibration_log_json TEXT NOT NULL, raw_fit_path TEXT NOT NULL,
            parsed_series_path TEXT NOT NULL, summary_hash TEXT NOT NULL, summary_json TEXT NOT NULL,
            api_list_hash TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE scoring_runs(
            scoring_run_id TEXT PRIMARY KEY, run_mode TEXT NOT NULL, granularity TEXT NOT NULL,
            frozen_activity_ids_json TEXT NOT NULL, frozen_config_json TEXT NOT NULL, frozen_inputs_json TEXT NOT NULL,
            status TEXT NOT NULL, started_at TEXT NOT NULL, published_at TEXT, baseline_json TEXT
        );
        CREATE TABLE activity_evaluations(
            scoring_run_id TEXT NOT NULL REFERENCES scoring_runs, activity_id TEXT NOT NULL REFERENCES activities,
            ai_provider TEXT NOT NULL, ai_model TEXT NOT NULL, scoring_version TEXT NOT NULL, prompt_hash TEXT NOT NULL,
            single_ability_score REAL NOT NULL, single_quality_score REAL NOT NULL, output_json TEXT NOT NULL,
            is_current INTEGER DEFAULT 0, created_at TEXT NOT NULL, PRIMARY KEY(scoring_run_id,activity_id)
        );
        INSERT INTO activities VALUES(
            'act-old', '999', 'sha-old', 'fp-old', 0, 'zip', 'running', 'road_run', '旧版路跑',
            '2025-05-01T01:00:00Z', '2025-05-01T09:00:00', 10000, 10000, 3600, 3600, 30, 30, 'A',
            'cal:old', '[]', 'raw_fit/old.fit', 'parsed_series/old.json', 'shash', '{}', NULL, 'ready',
            '2025-05-01T09:00:00Z', '2025-05-01T09:00:00Z'
        );
        INSERT INTO scoring_runs VALUES(
            'run-old', 'zip', 'per_item', '["act-old"]', '{}', '{}', 'published',
            '2025-05-01T09:00:00Z', '2025-05-01T09:05:00Z', NULL
        );
        INSERT INTO activity_evaluations VALUES(
            'run-old', 'act-old', 'local_algo', 'balanced_v1', '1.0', 'phash', 64.5, 88.0, '{}', 1, '2025-05-01T09:05:00Z'
        );
        PRAGMA user_version=2;
        """
    )
    conn.commit()
    conn.close()

    # Opening Store must automatically migrate v2 -> v3 without losing data
    store = Store(files)
    ver = store.one("PRAGMA user_version")["user_version"]
    assert ver == 3
    cols = {r["name"] for r in store.rows("PRAGMA table_info(activities)")}
    assert {"full_series_path", "series_precision"} <= cols
    assert store.one("SELECT count(*) AS n FROM periodic_reports")["n"] == 0
    preserved = store.one("SELECT single_ability_score, single_quality_score FROM activity_evaluations WHERE activity_id='act-old'")
    assert preserved == {"single_ability_score": 64.5, "single_quality_score": 88.0}


def test_dashboard_30d_delta_and_version_overlay(tmp_path):
    app = create_app(tmp_path / "data")
    app.state.manager.engine.executor = FakeExecutor()
    store = app.state.store
    store.update("ai", {"active": "llm_api", "providers": {"llm_api": {"model": "test", "cooldown_s": 0}}})
    # Two runs 35 days apart so 30d delta & radar_30d_ago are populated
    timestamps = [START - 35 * 86400, START]
    for idx, ts in enumerate(timestamps):
        fit = tmp_path / f"r-{idx}.fit"
        fit.write_bytes(make_fit(start=ts, distance=10000 + idx * 1000, duration=3600))
        ingest(
            store,
            fit,
            {
                "activityId": 5000 + idx,
                "activityName": f"测试跑-{idx}",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": datetime.fromtimestamp(ts, UTC).isoformat(),
                "distance": 10000 + idx * 1000,
                "duration": 3600,
            },
            "garmin_personal_api",
        )

    def wait_task(client, task_id):
        for _ in range(120):
            st = client.get(f"/api/v1/tasks/{task_id}").json()
            if st["status"] not in ("queued", "running"):
                return st
            time.sleep(0.05)
        raise AssertionError("task timed out")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        t1 = client.post("/api/v1/replays/full", json={}).json()["task_id"]
        r1 = wait_task(client, t1)
        assert r1["status"] == "completed"
        run1 = r1["scoring_run_id"]

        t2 = client.post("/api/v1/replays/full", json={}).json()["task_id"]
        r2 = wait_task(client, t2)
        assert r2["status"] == "completed"

        dash = client.get(f"/api/v1/dashboard?range=all&compare_run_id={run1}").json()
        assert dash["activity_count"] == 2
        assert dash["road_30d_delta"] == 0.5
        assert dash["radar_30d_ago"] is not None
        assert len(dash["evolution"]) == 2
        assert len(dash["compare_evolution"]) == 2
        assert len(dash["published_runs"]) == 2


def test_dual_precision_series_pause_gap_track_and_splits(tmp_path):
    app = create_app(tmp_path / "data")
    store = app.state.store
    fit_path = tmp_path / "gps_pause.fit"
    fit_path.write_bytes(make_gps_pause_fit(distance=8500, duration=2400, pause_at=600, pause_len=40))
    act_id, _ = ingest(
        store,
        fit_path,
        {
            "activityId": 778899,
            "activityName": "奥森8.5K暂停测试",
            "activityType": {"typeKey": "running"},
            "startTimeGMT": datetime.fromtimestamp(START, UTC).isoformat(),
            "distance": 8500,
            "duration": 2400,
        },
        "garmin_personal_api",
    )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        detail = client.get(f"/api/v1/activities/{act_id}").json()
        assert detail["series_precision"] == "raw_1s"
        splits = detail["metrics"]["splits"]
        assert len(splits) == 9
        # Complete km splits have enriched GAP/cadence/elevation & is_partial == False
        assert splits[0]["is_partial"] is False
        assert splits[0]["avg_gap_s_km"] is not None
        assert splits[0]["avg_cadence"] is not None
        assert splits[0]["elevation_gain_m"] is not None
        # Final 0.5km split (< 980m) must be isolated as is_partial == True
        assert splits[-1]["is_partial"] is True

        assert abs(sum(s["time_s"] for s in splits) - (2400 - 40)) < 1e-6
        # Repair only the old split cache on first detail read, including the timer pause.
        with store.write() as conn:
            conn.execute(
                """UPDATE activity_metrics SET metrics_json=json_remove(
                    json_set(metrics_json, '$.splits[0].pace_s_km', 100), '$.splits_version')
                    WHERE activity_id=? AND is_current=1""", (act_id,),
            )
        repaired = client.get(f"/api/v1/activities/{act_id}").json()["metrics"]
        assert repaired == detail["metrics"]
        saved = store.one("SELECT metrics_json FROM activity_metrics WHERE activity_id=? AND is_current=1", (act_id,))
        assert json.loads(saved["metrics_json"]) == repaired

        # Overview mode is compact (<= 1505 pts)
        ov = client.get(f"/api/v1/activities/{act_id}/series?mode=overview").json()
        assert ov["mode"] == "overview"
        assert ov["point_count"] <= 1510

        # Range zoom loads true 1Hz points AND preserves the 40s pause as explicit null gap!
        rng = client.get(f"/api/v1/activities/{act_id}/series?mode=range&start_s=500&end_s=750").json()
        assert rng["mode"] == "range"
        assert rng["precision"] == "raw_1s"
        assert rng["point_count"] >= 200
        assert "pause" in rng["phase"]
        pause_idx = rng["phase"].index("pause")
        assert rng["hr"][pause_idx] is None
        assert rng["pace_s_km"][pause_idx] is None

        # Track extraction returns GPS points + complete km markers
        track = client.get(f"/api/v1/activities/{act_id}/track").json()
        assert track["has_gps"] is True
        assert len(track["track"]) > 50
        assert len(track["km_markers"]) == 8

        # Legacy rebuild check: wipe full_series_path and request range -> rebuilds from read-only raw_fit
        with store.write() as conn:
            conn.execute(
                "UPDATE activities SET full_series_path=NULL, series_precision='downsampled_legacy' WHERE activity_id=?",
                (act_id,),
            )
        rebuilt = client.get(f"/api/v1/activities/{act_id}/series?mode=range&start_s=100&end_s=200").json()
        assert rebuilt["precision"] == "raw_1s"
        assert rebuilt["point_count"] >= 95


def test_full_db_search_cascade_preview_conflict_and_profile_sync(tmp_path):
    app = create_app(tmp_path / "data")
    store = app.state.store
    ids = []
    for idx, (title, dist, sub) in enumerate(
        [
            ("朝阳公园轻松跑", 8000, "running"),
            ("香山越野拉练", 15000, "trail_running"),
            ("奥森节奏跑", 12000, "running"),
        ]
    ):
        ts = START + idx * 86400
        fit = tmp_path / f"a-{idx}.fit"
        fit.write_bytes(make_fit(start=ts, distance=dist, duration=3600, variant=idx))
        aid, _ = ingest(
            store,
            fit,
            {
                "activityId": 91000 + idx,
                "activityName": title,
                "activityType": {"typeKey": sub},
                "startTimeGMT": datetime.fromtimestamp(ts, UTC).isoformat(),
                "distance": dist,
                "duration": 3600,
            },
            "garmin_personal_api",
        )
        ids.append(aid)

    # Mark one activity with embedded device_profile to test profile sync
    row = store.one("SELECT metrics_json FROM activity_metrics WHERE activity_id=? AND is_current=1", (ids[-1],))
    m = json.loads(row["metrics_json"])
    m["device_profile"] = {"max_hr": 191, "rest_hr": 48, "threshold_hr": 173, "ftp_w": 320, "hr_zone_bounds": [128, 145, 161, 176]}
    with store.write() as conn:
        conn.execute(
            "UPDATE activity_metrics SET metrics_json=? WHERE activity_id=? AND is_current=1",
            (dump(m), ids[-1]),
        )
        # Create a conflict activity for resolution test
        conn.execute(
            "UPDATE activities SET status='conflict', conflict_flag=1 WHERE activity_id=?",
            (ids[0],),
        )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Full-DB search + X-Total-Count
        res = client.get("/api/v1/activities?q=香山&limit=1")
        assert res.status_code == 200
        assert res.headers["X-Total-Count"] == "1"
        assert res.json()[0]["title"] == "香山越野拉练"

        # Sort by distance desc across full DB with pagination
        res_all = client.get("/api/v1/activities?sort_by=distance&sort_dir=desc&limit=2&offset=0")
        assert res_all.headers["X-Total-Count"] == "3"
        assert res_all.json()[0]["title"] == "香山越野拉练"

        # Cascade preview counts only valid activities >= target
        prev = client.get(f"/api/v1/activities/{ids[1]}/cascade-preview").json()
        assert prev["affected_count"] == 2

        # Resolve conflict -> ignore
        resolved = client.post(f"/api/v1/activities/{ids[0]}/resolve-conflict", json={"action": "ignore"})
        assert resolved.status_code == 200
        assert resolved.json()["status"] == "ignored_short"

        # Profile reference sync from FIT device_profile
        prof = client.post("/api/v1/garmin/profile/sync")
        assert prof.status_code == 200
        assert prof.json()["max_hr"] == 191
        assert prof.json()["threshold_hr"] == 173
        assert prof.json()["zones"] == [128, 145, 161, 176]


def test_discipline_profile_three_modes_offseason_and_legacy_enrichment(tmp_path):
    def wait_task(client, task_id):
        for _ in range(120):
            st = client.get(f"/api/v1/tasks/{task_id}").json()
            if st["status"] not in ("queued", "running"):
                return st
            time.sleep(0.05)
        raise AssertionError("task timed out")

    # 1. road_only -> off-season dual (trail > 90d ago) -> legacy 4-dim enrichment
    app = create_app(tmp_path / "data_dual")
    store = app.state.store
    store.update("ai", {"active": "local_algo"})
    now_ts = int(time.time()) - 3600
    road_ts = [now_ts - 40 * 86400, now_ts]
    road_ids = []
    for idx, ts in enumerate(road_ts):
        fit = tmp_path / f"road-{idx}.fit"
        fit.write_bytes(make_fit(start=ts, distance=10000, duration=3100, hr=150, variant=idx))
        aid, _ = ingest(
            store,
            fit,
            {
                "activityId": 81000 + idx,
                "activityName": f"路跑-{idx}",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": datetime.fromtimestamp(ts, UTC).isoformat(),
                "distance": 10000,
                "duration": 3100,
            },
            "garmin_personal_api",
        )
        road_ids.append(aid)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        t1 = client.post("/api/v1/replays/full", json={}).json()["task_id"]
        assert wait_task(client, t1)["status"] == "completed"

        boot = client.get("/api/v1/bootstrap").json()
        assert boot["discipline_profile"] == "road_only"
        assert boot["road_activity_count"] == 2
        assert boot["trail_activity_count"] == 0

        dash = client.get("/api/v1/dashboard?range=all").json()
        assert dash["discipline_profile"] == "road_only"
        assert dash["road_90d_runs"] == 2
        assert dash["trail_90d_runs"] == 0
        assert dash["latest"]["road_confidence"] in {"medium", "high"}
        assert set(dash["latest"]["estimated_trail_times"].keys()) == {"20k", "30k", "50k", "100k"}

        # Add an off-season trail run 130 days ago -> profile becomes `dual` even when 90d trail count is 0
        old_trail_ts = now_ts - 130 * 86400
        tfit = tmp_path / "old-trail.fit"
        tfit.write_bytes(make_fit(start=old_trail_ts, distance=18000, duration=7200, hr=152, variant=9))
        ingest(
            store,
            tfit,
            {
                "activityId": 81999,
                "activityName": "冬训越野",
                "activityType": {"typeKey": "trail_running"},
                "startTimeGMT": datetime.fromtimestamp(old_trail_ts, UTC).isoformat(),
                "distance": 18000,
                "duration": 7200,
            },
            "garmin_personal_api",
        )
        t2 = client.post("/api/v1/replays/full", json={}).json()["task_id"]
        assert wait_task(client, t2)["status"] == "completed"

        dash_dual = client.get("/api/v1/dashboard?range=all").json()
        assert dash_dual["discipline_profile"] == "dual"
        assert dash_dual["road_activity_count"] == 2
        assert dash_dual["trail_activity_count"] == 1
        assert dash_dual["trail_radar_30d_ago"] is not None
        assert "downhill_control" in dash_dual["trail_radar_30d_ago"]
        assert any(
            round((b["road_distance_km"] or 0) + (b["trail_distance_km"] or 0) - b["distance_km"], 1) == 0
            for b in dash_dual["monthly_volume"]
            if b["distance_km"] > 0
        )

        # Simulate legacy 4-dim snapshot JSON in DB -> read-time enrichment restores 5D & estimates cleanly
        legacy_snap = {
            "road_ability_score": 68.0,
            "road_delta": 0.2,
            "road_five_dimensions": {
                "endurance": 68.0,
                "speed": 68.0,
                "aerobic_efficiency": 68.0,
                "running_economy": 68.0,
                "consistency": 68.0,
            },
            "estimated_race_times": {"5k": "21:00 - 21:40", "10k": "44:00 - 45:30", "half_marathon": "1:38:00 - 1:42:00", "marathon": "3:30:00 - 3:40:00"},
            "trail_ability_score": 64.0,
            "trail_delta": 0.1,
            "trail_confidence": "medium",
            "trail_breakdown": {
                "road_base": 68.0,
                "climbing": 61.0,
                "trail_gap_efficiency": 62.0,
                "mountain_endurance": 60.0,
            },
            "update_reasoning": "legacy",
        }
        with store.write() as conn:
            conn.execute(
                "UPDATE ability_snapshots SET snapshot_json=? WHERE activity_id=? AND is_current=1",
                (dump(legacy_snap), road_ids[-1]),
            )
        dash_compat = client.get("/api/v1/dashboard?range=all").json()
        assert dash_compat["latest"]["trail_breakdown"]["aerobic_base"] == 68.0
        assert dash_compat["latest"]["trail_breakdown"]["downhill_control"] > 0
        assert "50k" in dash_compat["latest"]["estimated_trail_times"]
        assert dash_compat["latest"]["road_confidence"] in {"low", "medium", "high"}

    # 2. Pure trail_only athlete
    app_trail = create_app(tmp_path / "data_trail")
    store_t = app_trail.state.store
    store_t.update("ai", {"active": "local_algo"})
    for idx, ts in enumerate([now_ts - 35 * 86400, now_ts]):
        fit = tmp_path / f"trail-only-{idx}.fit"
        fit.write_bytes(make_fit(start=ts, distance=16000, duration=6800, hr=150, variant=idx + 3))
        ingest(
            store_t,
            fit,
            {
                "activityId": 82000 + idx,
                "activityName": f"香山越野-{idx}",
                "activityType": {"typeKey": "trail_running"},
                "startTimeGMT": datetime.fromtimestamp(ts, UTC).isoformat(),
                "distance": 16000,
                "duration": 6800,
            },
            "garmin_personal_api",
        )
    with TestClient(app_trail, base_url="http://127.0.0.1") as client_t:
        t3 = client_t.post("/api/v1/replays/full", json={}).json()["task_id"]
        assert wait_task(client_t, t3)["status"] == "completed"
        dash_t = client_t.get("/api/v1/dashboard?range=all").json()
        assert dash_t["discipline_profile"] == "trail_only"
        assert dash_t["road_activity_count"] == 0
        assert dash_t["trail_activity_count"] == 2
        assert dash_t["trail_90d_runs"] == 2
        assert dash_t["latest_subtype"] == "trail_run"
        assert dash_t["trail_radar_30d_ago"] is not None
        assert "aerobic_base" in dash_t["latest"]["trail_breakdown"]
        assert "downhill_control" in dash_t["latest"]["trail_breakdown"]
        assert "20k" in dash_t["latest"]["estimated_trail_times"]


def test_live_race_goal_predictions_dashboard_preview_and_realtime_update(tmp_path):
    from datetime import timedelta

    app = create_app(tmp_path / "data_goals")
    store = app.state.store
    store.update("ai", {"active": "local_algo"})

    today = datetime.now(UTC).date()
    goals_cfg = [
        {
            "name": "历史测试赛",
            "date": (today - timedelta(days=10)).isoformat(),
            "type": "road",
            "distance_km": 10.0,
            "elevation_m": 0,
            "target": "45:00",
        },
        {
            "name": "崇礼 50K",
            "date": (today + timedelta(days=45)).isoformat(),
            "type": "trail",
            "distance_km": 50.0,
            "elevation_m": 2500,
            "target": "7h30m",
        },
        {
            "name": "春季半马",
            "date": (today + timedelta(days=20)).isoformat(),
            "type": "road",
            "distance_km": 21.1,
            "elevation_m": 0,
            "target": "1:40:00",
        },
    ]
    store.update("profile", {"goals": goals_cfg})

    def wait_task(client, task_id):
        for _ in range(120):
            st = client.get(f"/api/v1/tasks/{task_id}").json()
            if st["status"] not in ("queued", "running"):
                return st
            time.sleep(0.05)
        raise AssertionError("task timed out")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 1. Cold start (no scored runs yet): graceful None predictions + upcoming-first sort order
        dash_cold = client.get("/api/v1/dashboard?range=6m").json()
        assert [g["name"] for g in dash_cold["goals"]] == ["春季半马", "崇礼 50K", "历史测试赛"]
        assert all(g["prediction"] is None for g in dash_cold["goals"])

        preview_cold = client.post(
            "/api/v1/goals/predict",
            json={"goals": [{"type": "road", "distance_km": 21.1, "elevation_m": 0, "target": "1:40:00"}]},
        ).json()
        assert preview_cold == {"has_ability": False, "predictions": [None]}

        # 2. Ingest & score a recent run with local_algo -> Dashboard immediately computes live predictions
        now_ts = int(time.time()) - 86400
        fit = tmp_path / "recent-run.fit"
        fit.write_bytes(make_fit(start=now_ts, distance=12000, duration=3600, hr=148))
        ingest(
            store,
            fit,
            {
                "activityId": 93001,
                "activityName": "有氧测试跑",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": datetime.fromtimestamp(now_ts, UTC).isoformat(),
                "distance": 12000,
                "duration": 3600,
            },
            "garmin_personal_api",
        )
        t1 = client.post("/api/v1/replays/full", json={}).json()["task_id"]
        assert wait_task(client, t1)["status"] == "completed"

        dash_live = client.get("/api/v1/dashboard?range=6m").json()
        by_name = {g["name"]: g for g in dash_live["goals"]}
        hm_pred = by_name["春季半马"]["prediction"]
        trail_pred = by_name["崇礼 50K"]["prediction"]
        assert hm_pred is not None
        assert hm_pred["estimated_range"] and hm_pred["avg_pace_fmt"] != "—"
        assert hm_pred["target_seconds"] == 6000
        assert "周跑量未知" in hm_pred["readiness_note"]
        assert hm_pred["target_status"] in {"achievable", "on_track", "stretch", "challenging", "ambitious"}
        assert 0 <= hm_pred["readiness_pct"] <= 100

        assert trail_pred is not None
        assert trail_pred["itra_category"] == "M" and trail_pred["itra_points"] == 3
        assert trail_pred["expected_itra_score"] is not None
        assert trail_pred["target_seconds"] == 27000

        # 3. Preview endpoint works for unsaved draft goals (empty name/date allowed)
        draft_resp = client.post(
            "/api/v1/goals/predict",
            json={
                "goals": [
                    {"name": "", "date": "", "type": "trail", "distance_km": 68.0, "elevation_m": 3800, "target": "12h"},
                    {"name": "", "date": "", "type": "road", "distance_km": 0, "elevation_m": 0, "target": ""},
                    goals_cfg[2],
                ]
            },
        )
        assert draft_resp.status_code == 200
        draft_data = draft_resp.json()
        assert draft_data["has_ability"] is True
        assert draft_data["predictions"][0]["km_effort"] == 106.0
        assert draft_data["predictions"][0]["itra_category"] == "M"
        assert draft_data["predictions"][1] is None
        assert draft_data["predictions"][2]["estimated_range"] == hm_pred["estimated_range"]
        assert draft_data["predictions"][2]["readiness_note"] == hm_pred["readiness_note"]

        # 4. Real-time reactivity: ability snapshot improves -> predictions immediately get faster without editing goals
        cur_row = store.one("SELECT activity_id, snapshot_json FROM ability_snapshots WHERE is_current=1")
        boosted = json.loads(cur_row["snapshot_json"])
        boosted["road_ability_score"] = min(92.0, boosted["road_ability_score"] + 12.0)
        for k in ("endurance", "speed", "aerobic_efficiency", "running_economy", "consistency"):
            boosted["road_five_dimensions"][k] = min(92.0, boosted["road_five_dimensions"][k] + 12.0)
        boosted["trail_ability_score"] = min(92.0, boosted["trail_ability_score"] + 12.0)
        for k in ("aerobic_base", "climbing", "trail_gap_efficiency", "mountain_endurance", "downhill_control"):
            boosted["trail_breakdown"][k] = min(92.0, boosted["trail_breakdown"][k] + 12.0)
        with store.write() as conn:
            conn.execute(
                "UPDATE ability_snapshots SET snapshot_json=? WHERE activity_id=? AND is_current=1",
                (dump(boosted), cur_row["activity_id"]),
            )
        dash_boosted = client.get("/api/v1/dashboard?range=6m").json()
        by_name_after = {g["name"]: g for g in dash_boosted["goals"]}
        assert by_name_after["春季半马"]["prediction"]["mid_seconds"] < hm_pred["mid_seconds"]
        assert by_name_after["崇礼 50K"]["prediction"]["mid_seconds"] < trail_pred["mid_seconds"]


def test_legacy_treadmill_activity_refreshes_calibrated_splits_and_series_on_read(tmp_path):
    import gzip

    app = create_app(tmp_path / "data_treadmill")
    store = app.state.store
    fit = tmp_path / "treadmill.fit"
    # Watch recorded 4200m over 1800s (uncalibrated 7:08/km), official calibrated total = 5000m (6:00/km)
    fit.write_bytes(make_fit(start=START, distance=4200, duration=1800, hr=150))
    aid, _ = ingest(
        store,
        fit,
        {
            "activityId": 94001,
            "activityName": "冬季跑步机 5K",
            "activityType": {"typeKey": "treadmill_running"},
            "startTimeGMT": datetime.fromtimestamp(START, UTC).isoformat(),
            "distance": 5000,
            "duration": 1800,
        },
        "garmin_personal_api",
    )

    # Simulate a legacy DB record whose full/overview series & splits_version=2 still held uncalibrated 4200m points + end jump
    row = store.one("SELECT parsed_series_path, full_series_path FROM activities WHERE activity_id=?", (aid,))
    legacy_pts = [
        {"time": START + s, "dt": 0 if s == 0 else 1, "distance": (4200.0 / 1800.0) * s, "speed": 4200.0 / 1800.0, "gap": 4200.0 / 1800.0, "hr": 150.0, "alt": None, "grade": 0.0}
        for s in range(1801)
    ]
    legacy_pts[-1]["distance"] = 5000.0  # Garmin end-stamp teleport jump!
    (store.files.root / row["parsed_series_path"]).write_bytes(dump(legacy_pts[::5]).encode())
    (store.files.root / row["full_series_path"]).write_bytes(gzip.compress(dump(legacy_pts).encode()))
    with store.write() as conn:
        conn.execute(
            "UPDATE activity_metrics SET metrics_json=json_set(metrics_json, '$.splits_version', 2, '$.splits[0].pace_s_km', 428.5, '$.avg_gap_s_per_km', 428.5) WHERE activity_id=? AND is_current=1",
            (aid,),
        )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 0. Startup lifespan automatically backfilled legacy treadmill splits, GAP, and 1Hz series
        from chasqui.fit.split_cache import backfill_legacy_treadmill_activities

        assert backfill_legacy_treadmill_activities(store) == 0  # idempotent after startup backfill

        # 1. Activity detail reflects upgraded splits_version -> 4 with calibrated 6:00/km splits & GAP
        det = client.get(f"/api/v1/activities/{aid}").json()
        assert det["metrics"]["splits_version"] == 4
        assert abs(det["metrics"]["avg_gap_s_per_km"] - 360.0) < 2.5
        splits = det["metrics"]["splits"]
        assert len(splits) == 5
        assert all(abs(sp["pace_s_km"] - 360.0) < 2.5 for sp in splits)

        # 2. Overview & range series endpoints immediately serve calibrated 6:00/km pace curve & 5000m distance axis
        ser = client.get(f"/api/v1/activities/{aid}/series?mode=overview").json()
        valid_paces = [p for p in ser["pace_s_km"] if p is not None]
        assert valid_paces and abs(sum(valid_paces) / len(valid_paces) - 360.0) < 3.0
        assert max(d for d in ser["dist_m"] if d is not None) == 5000.0


def _make_variable_treadmill_fit(start=START):
    import math
    import struct

    from fitdecode.utils import compute_crc

    fit_epoch = 631065600
    stamp = start - fit_epoch
    raw = bytearray()

    def definition(local, message, fields):
        raw.extend(struct.pack("<BBBHB", 0x40 + local, 0, 0, message, len(fields)))
        for field in fields:
            raw.extend(bytes(field))

    def record(local, fmt, *values):
        raw.extend(bytes([local]) + struct.pack("<" + fmt, *values))

    definition(0, 0, [(0, 1, 0), (4, 4, 0x86)])
    record(0, "BI", 4, stamp)
    # 1Hz records: timestamp, distance(cm), speed(mm/s), hr, cadence
    definition(1, 20, [(253, 4, 0x86), (5, 4, 0x86), (6, 2, 0x84), (3, 1, 2), (4, 1, 2)])
    cum = 0.0
    u = 2.5
    duration = 2155
    for sec in range(duration + 1):
        if sec <= 12:
            v_true = v_watch = 0.0
        elif sec <= 381:
            v_true = 9.9 / 3.6
            v_watch = v_true * 0.98
        elif sec <= 1281:
            v_true = 12.0 / 3.6
            v_watch = v_true * 0.97
        elif sec <= 1796:
            v_true = 14.0 / 3.6
            v_watch = v_true * 1.185
        else:
            v_true = 10.0 / 3.6
            v_watch = v_true * 1.04
        if sec > 0:
            cum += v_watch
            tau = 38.0 if v_true >= u else 60.0
            u += (1.0 - math.exp(-1.0 / tau)) * (v_true - u)
        hr = round(52.0 + 27.5 * u + 3.0 * (sec / 3600.0)) if sec >= 15 else 78
        cad = 91 if v_true < 3.6 else 96
        record(1, "IIHBB", stamp + sec, round(cum * 100), round(v_watch * 1000), hr, cad)
    # session: start_time, sport=1(running), sub_sport=1(treadmill), elapsed(ms), timer(ms), total_distance(cm)=7000m
    definition(2, 18, [(2, 4, 0x86), (5, 1, 0), (6, 1, 0), (7, 4, 0x86), (8, 4, 0x86), (9, 4, 0x86)])
    record(2, "IBBIII", stamp, 1, 1, duration * 1000, duration * 1000, 7000 * 100)
    header = struct.pack("<BBHI4s", 12, 0x10, 2100, len(raw), b".FIT")
    return bytes(header + raw + struct.pack("<H", compute_crc(header + raw)))


def test_treadmill_calibration_api_auto_manual_and_reset(tmp_path):
    app = create_app(tmp_path / "data_treadmill_api")
    store = app.state.store
    store.update("ai", {"collaboration_mode": "local_only"})
    store.update("profile", {"max_hr": 188, "rest_hr": 52})

    tread_fit = tmp_path / "tread_var.fit"
    tread_fit.write_bytes(_make_variable_treadmill_fit(START))
    aid, _ = ingest(
        store,
        tread_fit,
        {
            "activityId": 95001,
            "activityName": "跑步机变速 7K",
            "activityType": {"typeKey": "treadmill_running"},
            "startTimeGMT": datetime.fromtimestamp(START, UTC).isoformat(),
            "distance": 7000,
            "duration": 2155,
        },
        "garmin_personal_api",
    )

    road_fit = tmp_path / "road.fit"
    road_fit.write_bytes(make_fit(start=START + 86400, distance=5000, duration=1500, hr=150))
    road_id, _ = ingest(
        store,
        road_fit,
        {
            "activityId": 95002,
            "activityName": "路跑 5K",
            "activityType": {"typeKey": "running"},
            "startTimeGMT": datetime.fromtimestamp(START + 86400, UTC).isoformat(),
            "distance": 5000,
            "duration": 1500,
        },
        "garmin_personal_api",
    )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 1. Pure-auto physiological warp already applied on ingest
        det = client.get(f"/api/v1/activities/{aid}").json()
        assert det["treadmill_calibration"]["mode"] == "auto"
        assert det["treadmill_calibration"]["method"] == "auto_physio"
        assert 248.0 <= det["metrics"]["splits"][5]["pace_s_km"] <= 268.0

        # 2. Inspection endpoint returns detected plateaus + auto speeds
        info = client.get(f"/api/v1/activities/{aid}/treadmill-calibration").json()
        assert len(info["detected_plateaus"]) == 4
        assert info["detected_plateaus"][2]["watch_speed_kmh"] > 15.5
        assert 13.4 <= info["detected_plateaus"][2]["auto_speed_kmh"] <= 14.8

        # 3. Road run rejects treadmill calibration endpoint with 409
        assert client.get(f"/api/v1/activities/{road_id}/treadmill-calibration").status_code == 409
        assert (
            client.patch(
                f"/api/v1/activities/{road_id}/treadmill-calibration",
                json={"mode": "auto"},
            ).status_code
            == 409
        )

        # 4. Manual distance segments override -> exact splits (5:00 & 4:17)
        resp = client.patch(
            f"/api/v1/activities/{aid}/treadmill-calibration",
            json={
                "mode": "distance_segments",
                "segments": [
                    {"distance_m": 1000, "speed_kmh": 9.9},
                    {"distance_m": 3000, "speed_kmh": 12.0},
                    {"distance_m": 2000, "speed_kmh": 14.0},
                    {"distance_m": 1000, "speed_kmh": 10.0},
                ],
                "cascade": False,
            },
        )
        assert resp.status_code == 202
        task_id = resp.json()["task_id"]
        # Wait briefly for worker thread to complete the single task
        import time

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            t_row = store.one("SELECT status FROM background_tasks WHERE task_id=?", (task_id,))
            if t_row and t_row["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert store.one("SELECT status FROM background_tasks WHERE task_id=?", (task_id,))["status"] == "completed"

        det_manual = client.get(f"/api/v1/activities/{aid}").json()
        assert det_manual["treadmill_calibration"]["mode"] == "distance_segments"
        assert det_manual["treadmill_calibration"]["method"] == "distance_segments"
        assert abs(det_manual["metrics"]["splits"][1]["pace_s_km"] - 300.0) < 2.5
        assert abs(det_manual["metrics"]["splits"][5]["pace_s_km"] - 257.1) < 2.5

        # 5. Reset back to automatic physiological correction
        resp_auto = client.patch(
            f"/api/v1/activities/{aid}/treadmill-calibration",
            json={"mode": "auto", "cascade": False},
        )
        assert resp_auto.status_code == 202
        task_id2 = resp_auto.json()["task_id"]
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            t_row = store.one("SELECT status FROM background_tasks WHERE task_id=?", (task_id2,))
            if t_row and t_row["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert store.one("SELECT status FROM background_tasks WHERE task_id=?", (task_id2,))["status"] == "completed"

        det_auto = client.get(f"/api/v1/activities/{aid}").json()
        assert det_auto["treadmill_calibration"]["mode"] == "auto"
        assert det_auto["treadmill_calibration"]["method"] == "auto_physio"

