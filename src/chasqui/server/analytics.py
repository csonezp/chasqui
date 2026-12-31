"""Read-only analytics aggregation, dual-precision FIT series, track extraction, and full-DB activity search."""

import gzip
import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from chasqui.ai.local_algo import estimate_goal_prediction, estimate_trail_times
from chasqui.ai.physiology import DEFAULT_ITRA_SCORE_MODEL, fit_critical_speed
from chasqui.ai.schemas import normalize_trail_breakdown
from chasqui.config import PublicError, atomic_write, dump
from chasqui.fit.calibration import CALIBRATION_VERSION, calibrate, reconcile_treadmill_stream
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.fit.treadmill import detect_treadmill_plateaus
from chasqui.garmin.dedup import digest
from chasqui.scoring.engine import load_history

RANGE_DAYS = {"3m": 90, "6m": 180, "1y": 365, "all": None}

SORT_COLUMNS = {
    "date": "a.start_time_local",
    "distance": "a.calibrated_distance_m",
    "elevation": "coalesce(a.elevation_gain_m, 0)",
    "ability": "coalesce(e.single_ability_score, -1)",
    "quality": "coalesce(e.single_quality_score, -1)",
}


def _load_status(tsb, acwr):
    if acwr is not None and acwr > 1.5:
        return "overreaching", "过载预警"
    if tsb is None:
        return "neutral", "数据积累中"
    if tsb >= 8:
        return "fresh", "巅峰 / 赛前状态"
    if tsb >= -10:
        return "optimal", "良性训练适应"
    if tsb >= -20:
        return "fatigued", "疲劳累积 · 注意恢复"
    return "overreaching", "深度疲劳 · 建议减量"


def resolve_discipline_profile(road_count: int, trail_count: int) -> str:
    if road_count > 0 and trail_count > 0:
        return "dual"
    if trail_count > 0 and road_count == 0:
        return "trail_only"
    return "road_only"


def _confidence_from_90d(count: int) -> str:
    return "high" if count >= 6 else "medium" if count >= 2 else "low"


def enrich_snapshot(
    snap: dict | None,
    *,
    road_90d_runs: int | None = None,
    trail_90d_runs: int | None = None,
    weekly_climb: float | None = None,
    longest_itra_eq_km: float | None = None,
) -> dict | None:
    """Normalize legacy 4-dim snapshots to symmetric 5D + trail estimates without mutating DB."""
    if not isinstance(snap, dict):
        return snap
    out = dict(snap)
    tb = normalize_trail_breakdown(out.get("trail_breakdown"))
    if tb is not None:
        out["trail_breakdown"] = tb
    if not out.get("road_confidence") and road_90d_runs is not None:
        out["road_confidence"] = _confidence_from_90d(road_90d_runs)
    if not out.get("trail_confidence") and trail_90d_runs is not None:
        out["trail_confidence"] = _confidence_from_90d(trail_90d_runs)
    tt = out.get("estimated_trail_times")
    if not isinstance(tt, dict) or not tt.get("20k") or tt.get("20k") == "—":
        trail_sc = float(out.get("trail_ability_score") or 50.0)
        out["estimated_trail_times"] = estimate_trail_times(
            trail_sc,
            tb,
            weekly_climb=weekly_climb,
            longest_itra_eq_km=longest_itra_eq_km,
        )
    return out


def _iso_week_start(day):
    return day - timedelta(days=day.weekday())


def dashboard_overview(store, range_key="6m", compare_run_id=None):
    days_span = RANGE_DAYS.get(range_key, 180)
    sync_cfg = store.settings("sync")
    profile = store.settings("profile")
    today = datetime.now(ZoneInfo(sync_cfg["timezone"])).date()
    cutoff = (today - timedelta(days=days_span)).isoformat() if days_span else None

    # Unified口径: exclude ignored_short/conflict/error; include pending_ai in volume/climb
    rows = store.rows(
        """SELECT a.activity_id, a.title, a.run_subtype, a.start_time_local,
                  a.calibrated_distance_m, a.moving_duration_s, a.elevation_gain_m,
                  a.data_quality_grade, a.status, a.conflict_flag,
                  e.single_ability_score, e.single_quality_score, e.output_json,
                  s.road_ability_score, s.trail_ability_score, s.snapshot_json,
                  m.metrics_json
           FROM activities a
           JOIN activity_metrics m ON m.activity_id = a.activity_id AND m.is_current = 1
           LEFT JOIN activity_evaluations e ON e.activity_id = a.activity_id AND e.is_current = 1
           LEFT JOIN ability_snapshots s ON s.activity_id = a.activity_id AND s.is_current = 1
           WHERE a.status NOT IN ('ignored_short', 'conflict', 'error')
           ORDER BY a.start_time_local ASC, a.start_time_utc ASC, a.activity_id ASC"""
    )

    snaps = [row for row in rows if row["snapshot_json"]]
    latest_row = snaps[-1] if snaps else None
    latest = json.loads(latest_row["snapshot_json"]) if latest_row else None

    road_activity_count = sum(r["run_subtype"] != "trail_run" for r in rows)
    trail_activity_count = sum(r["run_subtype"] == "trail_run" for r in rows)
    discipline_profile = resolve_discipline_profile(road_activity_count, trail_activity_count)

    # 30-day delta & 30-days-ago dual radar comparison (only when >= 30d history)
    road_30d_delta = None
    trail_30d_delta = None
    radar_30d_ago = None
    trail_radar_30d_ago = None
    radar_30d_date = None
    if latest and latest_row:
        ref_day = date.fromisoformat(latest_row["start_time_local"][:10])
        target_30d = (ref_day - timedelta(days=30)).isoformat()
        prior_candidates = [r for r in snaps if r["start_time_local"][:10] <= target_30d]
        if prior_candidates:
            anchor_row = prior_candidates[-1]
            anchor_snap = json.loads(anchor_row["snapshot_json"])
            road_30d_delta = round(latest["road_ability_score"] - anchor_snap["road_ability_score"], 1)
            trail_30d_delta = round(latest["trail_ability_score"] - anchor_snap["trail_ability_score"], 1)
            radar_30d_ago = anchor_snap.get("road_five_dimensions")
            trail_radar_30d_ago = normalize_trail_breakdown(anchor_snap.get("trail_breakdown"))
            radar_30d_date = anchor_row["start_time_local"][:10]

    # Symmetric 90-day Road & Trail summary + 6-week trail readiness for legacy snapshot fallback
    cutoff_90d = (today - timedelta(days=89)).isoformat()
    road_90d = [r for r in rows if r["run_subtype"] != "trail_run" and r["start_time_local"][:10] >= cutoff_90d]
    trail_90d = [r for r in rows if r["run_subtype"] == "trail_run" and r["start_time_local"][:10] >= cutoff_90d]
    road_90d_runs = len(road_90d)
    road_90d_km = round(sum((r["calibrated_distance_m"] or 0.0) for r in road_90d) / 1000.0, 1)
    trail_90d_runs = len(trail_90d)
    trail_90d_km = round(sum((r["calibrated_distance_m"] or 0.0) for r in trail_90d) / 1000.0, 1)
    trail_90d_climb_m = round(sum((r["elevation_gain_m"] or 0.0) for r in trail_90d), 1)

    cutoff_6w = (today - timedelta(days=41)).isoformat()
    rows_6w = [r for r in rows if r["start_time_local"][:10] >= cutoff_6w]
    weekly_km_6w = round(sum((r["calibrated_distance_m"] or 0.0) for r in rows_6w) / 6000.0, 1) if rows_6w else None
    longest_run_km_6w = (
        round(max((r["calibrated_distance_m"] or 0.0) for r in rows_6w) / 1000.0, 1) if rows_6w else None
    )
    weekly_climb_6w = round(sum((r["elevation_gain_m"] or 0.0) for r in rows_6w) / 6.0, 1) if rows_6w else None
    longest_itra_6w = (
        round(
            max(
                (r["calibrated_distance_m"] or 0.0) / 1000.0 + (r["elevation_gain_m"] or 0.0) / 100.0
                for r in rows_6w
            ),
            1,
        )
        if rows_6w
        else None
    )
    if latest:
        latest = enrich_snapshot(
            latest,
            road_90d_runs=road_90d_runs,
            trail_90d_runs=trail_90d_runs,
            weekly_climb=weekly_climb_6w,
            longest_itra_eq_km=longest_itra_6w,
        )

    # Evolution series (published current snapshots only — never half-finished replay curves)
    evolution = []
    for r in snaps:
        if cutoff and r["start_time_local"][:10] < cutoff:
            continue
        evolution.append(
            {
                "activity_id": r["activity_id"],
                "date": r["start_time_local"][:16],
                "title": r["title"],
                "run_subtype": r["run_subtype"],
                "road_ability_score": r["road_ability_score"],
                "trail_ability_score": r["trail_ability_score"],
                "single_ability_score": r["single_ability_score"],
                "single_quality_score": r["single_quality_score"],
            }
        )

    # Optional historical published scoring_run overlay for version curve comparison
    compare_evolution = []
    if compare_run_id:
        comp_rows = store.rows(
            """SELECT a.activity_id, a.start_time_local, s.road_ability_score, s.trail_ability_score
               FROM ability_snapshots s
               JOIN activities a USING(activity_id)
               JOIN scoring_runs r USING(scoring_run_id)
               WHERE s.scoring_run_id=? AND r.status='published'
               ORDER BY a.start_time_local ASC, a.start_time_utc ASC, a.activity_id ASC""",
            (compare_run_id,),
        )
        for cr in comp_rows:
            if cutoff and cr["start_time_local"][:10] < cutoff:
                continue
            compare_evolution.append(
                {
                    "activity_id": cr["activity_id"],
                    "date": cr["start_time_local"][:16],
                    "road_ability_score": cr["road_ability_score"],
                    "trail_ability_score": cr["trail_ability_score"],
                }
            )

    published_runs = []
    for run in store.rows(
        """SELECT r.scoring_run_id, r.run_mode, r.published_at, r.frozen_config_json,
                  (SELECT count(*) FROM ability_snapshots s WHERE s.scoring_run_id=r.scoring_run_id) AS item_count
           FROM scoring_runs r
           WHERE r.status='published'
           ORDER BY r.rowid DESC LIMIT 12"""
    ):
        cfg = json.loads(run["frozen_config_json"])
        published_runs.append(
            {
                "scoring_run_id": run["scoring_run_id"],
                "run_mode": run["run_mode"],
                "published_at": run["published_at"],
                "ai_provider": cfg.get("provider", ""),
                "ai_model": (cfg.get("provider_config") or {}).get("model", ""),
                "item_count": run["item_count"],
            }
        )

    # Weekly (16 weeks) & Monthly (12 months) volume + climb aggregation (with road/trail breakdown)
    def _empty_bucket():
        return {
            "distance_km": 0.0,
            "road_distance_km": 0.0,
            "trail_distance_km": 0.0,
            "elevation_gain_m": 0.0,
            "run_count": 0,
            "road_run_count": 0,
            "trail_run_count": 0,
            "duration_h": 0.0,
        }

    week_buckets = defaultdict(_empty_bucket)
    month_buckets = defaultdict(_empty_bucket)
    for r in rows:
        d = date.fromisoformat(r["start_time_local"][:10])
        ws = _iso_week_start(d).isoformat()
        mk = d.strftime("%Y-%m")
        km = (r["calibrated_distance_m"] or 0.0) / 1000.0
        elev = r["elevation_gain_m"] or 0.0
        hrs = (r["moving_duration_s"] or 0.0) / 3600.0
        is_trail = r["run_subtype"] == "trail_run"
        for bucket in (week_buckets[ws], month_buckets[mk]):
            bucket["distance_km"] += km
            if is_trail:
                bucket["trail_distance_km"] += km
                bucket["trail_run_count"] += 1
            else:
                bucket["road_distance_km"] += km
                bucket["road_run_count"] += 1
            bucket["elevation_gain_m"] += elev
            bucket["run_count"] += 1
            bucket["duration_h"] += hrs

    anchor_day = date.fromisoformat(rows[-1]["start_time_local"][:10]) if rows else today
    cur_week = _iso_week_start(max(today, anchor_day))
    weekly_volume = []
    for w_off in range(15, -1, -1):
        ws = cur_week - timedelta(days=7 * w_off)
        key = ws.isoformat()
        b = week_buckets.get(key)
        weekly_volume.append(
            {
                "start": key,
                "label": ws.strftime("%m/%d"),
                "distance_km": round(b["distance_km"], 1) if b else 0.0,
                "road_distance_km": round(b["road_distance_km"], 1) if b else 0.0,
                "trail_distance_km": round(b["trail_distance_km"], 1) if b else 0.0,
                "elevation_gain_m": round(b["elevation_gain_m"], 0) if b else 0.0,
                "run_count": b["run_count"] if b else 0,
                "road_run_count": b["road_run_count"] if b else 0,
                "trail_run_count": b["trail_run_count"] if b else 0,
                "duration_h": round(b["duration_h"], 1) if b else 0.0,
            }
        )

    end_ref = max(today, anchor_day)
    monthly_volume = []
    y, m = end_ref.year, end_ref.month
    months_seq = []
    for _ in range(12):
        months_seq.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    for mk in reversed(months_seq):
        b = month_buckets.get(mk)
        monthly_volume.append(
            {
                "label": mk,
                "distance_km": round(b["distance_km"], 1) if b else 0.0,
                "road_distance_km": round(b["road_distance_km"], 1) if b else 0.0,
                "trail_distance_km": round(b["trail_distance_km"], 1) if b else 0.0,
                "elevation_gain_m": round(b["elevation_gain_m"], 0) if b else 0.0,
                "run_count": b["run_count"] if b else 0,
                "road_run_count": b["road_run_count"] if b else 0,
                "trail_run_count": b["trail_run_count"] if b else 0,
                "duration_h": round(b["duration_h"], 1) if b else 0.0,
            }
        )

    # ATL / CTL / TSB load curve (live load_history fallback ensures curve is always populated)
    load_inputs = []
    parsed_metrics_by_id = {}
    for r in rows:
        metrics = json.loads(r["metrics_json"])
        parsed_metrics_by_id[r["activity_id"]] = metrics
        load_inputs.append(
            {
                "activity_id": r["activity_id"],
                "start_time_local": r["start_time_local"],
                "training_load": metrics.get("training_load"),
            }
        )
    computed_loads = load_history(load_inputs)

    load_curve = []
    latest_load = None
    for r in rows:
        metrics = parsed_metrics_by_id[r["activity_id"]]
        snap_load = computed_loads.get(r["activity_id"], {})
        atl = metrics.get("atl_snapshot") if metrics.get("atl_snapshot") is not None else snap_load.get("atl_snapshot")
        ctl = metrics.get("ctl_snapshot") if metrics.get("ctl_snapshot") is not None else snap_load.get("ctl_snapshot")
        tsb = metrics.get("tsb_snapshot") if metrics.get("tsb_snapshot") is not None else snap_load.get("tsb_snapshot")
        if atl is None or ctl is None or tsb is None:
            continue
        entry = {
            "activity_id": r["activity_id"],
            "date": r["start_time_local"][:10],
            "title": r["title"],
            "atl": round(atl, 1),
            "ctl": round(ctl, 1),
            "tsb": round(tsb, 1),
            "training_load": round(metrics.get("training_load") or 0.0, 1),
        }
        latest_load = entry
        if cutoff and entry["date"] < cutoff:
            continue
        load_curve.append(entry)

    current_load = None
    if latest_load:
        acwr = round(latest_load["atl"] / latest_load["ctl"], 2) if latest_load["ctl"] >= 5 else None
        st, st_zh = _load_status(latest_load["tsb"], acwr)
        current_load = {**latest_load, "acwr": acwr, "status": st, "status_label_zh": st_zh}

    # Rolling 90-day Critical Speed VDOT for live road goal predictions (matches engine.py)
    rolling_90d_mmp: dict[str, float] = {}
    for r in road_90d:
        raw_mmp = (parsed_metrics_by_id.get(r["activity_id"]) or {}).get("mmp_gap_speed_m_s")
        if isinstance(raw_mmp, dict):
            for dur_k, spd_v in raw_mmp.items():
                if spd_v is None:
                    continue
                fval = float(spd_v)
                if dur_k not in rolling_90d_mmp or fval > rolling_90d_mmp[dur_k]:
                    rolling_90d_mmp[dur_k] = fval
    cs_fit_90d = fit_critical_speed(rolling_90d_mmp) if rolling_90d_mmp else None
    cs_vdot_90d = cs_fit_90d["cs_vdot"] if cs_fit_90d else None
    itra_score_model = (store.settings("ai") or {}).get("itra_score_model") or DEFAULT_ITRA_SCORE_MODEL

    # Upcoming race goals countdown + live pure-local finish-time predictions
    goals = []
    for g in profile.get("goals", []):
        try:
            g_date = date.fromisoformat(g["date"])
            days_left = (g_date - today).days
        except (KeyError, ValueError, TypeError):
            days_left = None
        pred = estimate_goal_prediction(
            g,
            latest,
            weekly_km=weekly_km_6w,
            longest_km=longest_run_km_6w,
            weekly_climb=weekly_climb_6w,
            longest_itra_eq_km=longest_itra_6w,
            cs_vdot=cs_vdot_90d,
            itra_score_model=itra_score_model,
        )
        goals.append({**g, "days_to_race": days_left, "prediction": pred})
    goals.sort(
        key=lambda item: (
            2 if item["days_to_race"] is None else (0 if item["days_to_race"] >= 0 else 1),
            item["days_to_race"]
            if (item["days_to_race"] is not None and item["days_to_race"] >= 0)
            else (-(item["days_to_race"] or 0)),
        )
    )

    recent_rows = store.rows(
        """SELECT a.activity_id, a.title, a.run_subtype, a.start_time_local,
                  a.calibrated_distance_m, a.moving_duration_s, a.elevation_gain_m,
                  a.data_quality_grade, a.conflict_flag, a.status,
                  e.single_ability_score, e.single_quality_score, e.output_json
           FROM activities a
           LEFT JOIN activity_evaluations e ON e.activity_id = a.activity_id AND e.is_current = 1
           WHERE a.status != 'ignored_short'
           ORDER BY a.start_time_local DESC, a.start_time_utc DESC, a.activity_id DESC
           LIMIT 8"""
    )
    recent_activities = []
    for r in recent_rows:
        out_raw = r.pop("output_json")
        headline, run_type_label_zh = "", ""
        if out_raw:
            parsed_out = json.loads(out_raw)
            headline = (parsed_out.get("ai_review") or {}).get("headline", "")
            run_type_label_zh = parsed_out.get("run_type_label_zh", "")
        recent_activities.append({**r, "headline": headline, "run_type_label_zh": run_type_label_zh})

    return {
        "range": range_key,
        "discipline_profile": discipline_profile,
        "activity_count": len(rows),
        "road_activity_count": road_activity_count,
        "trail_activity_count": trail_activity_count,
        "latest_subtype": latest_row["run_subtype"] if latest_row else None,
        "latest": latest,
        "road_30d_delta": road_30d_delta,
        "trail_30d_delta": trail_30d_delta,
        "radar_30d_ago": radar_30d_ago,
        "trail_radar_30d_ago": trail_radar_30d_ago,
        "radar_30d_date": radar_30d_date,
        "road_90d_runs": road_90d_runs,
        "road_90d_km": road_90d_km,
        "trail_90d_runs": trail_90d_runs,
        "trail_90d_km": trail_90d_km,
        "trail_90d_climb_m": trail_90d_climb_m,
        "evolution": evolution,
        "compare_evolution": compare_evolution,
        "published_runs": published_runs,
        "weekly_volume": weekly_volume,
        "monthly_volume": monthly_volume,
        "load_curve": load_curve,
        "current_load": current_load,
        "goals": goals,
        "recent_activities": recent_activities,
    }


def predict_race_goals(store, goals: list[dict] | None = None) -> dict:
    """Compute real-time pure-local finish-time predictions for arbitrary race goals."""
    sync_cfg = store.settings("sync")
    today = datetime.now(ZoneInfo(sync_cfg["timezone"])).date()
    latest_row = store.one(
        """SELECT s.snapshot_json
           FROM ability_snapshots s
           JOIN activities a USING(activity_id)
           WHERE s.is_current = 1 AND a.status NOT IN ('ignored_short', 'conflict', 'error')
           ORDER BY a.start_time_local DESC, a.start_time_utc DESC, a.activity_id DESC
           LIMIT 1"""
    )
    latest = json.loads(latest_row["snapshot_json"]) if latest_row else None
    goals_input = goals if goals is not None else (store.settings("profile").get("goals") or [])
    if not latest:
        return {"has_ability": False, "predictions": [None for _ in goals_input]}

    cutoff_90d = (today - timedelta(days=89)).isoformat()
    cutoff_6w = (today - timedelta(days=41)).isoformat()
    rows_90d = store.rows(
        """SELECT a.run_subtype, a.start_time_local, a.calibrated_distance_m,
                  a.elevation_gain_m, m.metrics_json
           FROM activities a
           JOIN activity_metrics m ON m.activity_id = a.activity_id AND m.is_current = 1
           WHERE a.status NOT IN ('ignored_short', 'conflict', 'error')
             AND substr(a.start_time_local, 1, 10) >= ?""",
        (cutoff_90d,),
    )
    road_90d = [r for r in rows_90d if r["run_subtype"] != "trail_run"]
    trail_90d = [r for r in rows_90d if r["run_subtype"] == "trail_run"]
    rows_6w = [r for r in rows_90d if r["start_time_local"][:10] >= cutoff_6w]

    weekly_km_6w = round(sum((r["calibrated_distance_m"] or 0.0) for r in rows_6w) / 6000.0, 1) if rows_6w else None
    longest_run_km_6w = (
        round(max((r["calibrated_distance_m"] or 0.0) for r in rows_6w) / 1000.0, 1) if rows_6w else None
    )
    weekly_climb_6w = round(sum((r["elevation_gain_m"] or 0.0) for r in rows_6w) / 6.0, 1) if rows_6w else None
    longest_itra_6w = (
        round(
            max(
                (r["calibrated_distance_m"] or 0.0) / 1000.0 + (r["elevation_gain_m"] or 0.0) / 100.0
                for r in rows_6w
            ),
            1,
        )
        if rows_6w
        else None
    )
    latest = enrich_snapshot(
        latest,
        road_90d_runs=len(road_90d),
        trail_90d_runs=len(trail_90d),
        weekly_climb=weekly_climb_6w,
        longest_itra_eq_km=longest_itra_6w,
    )

    rolling_90d_mmp: dict[str, float] = {}
    for r in road_90d:
        try:
            raw_mmp = json.loads(r["metrics_json"]).get("mmp_gap_speed_m_s")
        except (TypeError, ValueError):
            raw_mmp = None
        if isinstance(raw_mmp, dict):
            for dur_k, spd_v in raw_mmp.items():
                if spd_v is None:
                    continue
                fval = float(spd_v)
                if dur_k not in rolling_90d_mmp or fval > rolling_90d_mmp[dur_k]:
                    rolling_90d_mmp[dur_k] = fval
    cs_fit_90d = fit_critical_speed(rolling_90d_mmp) if rolling_90d_mmp else None
    cs_vdot_90d = cs_fit_90d["cs_vdot"] if cs_fit_90d else None
    itra_score_model = (store.settings("ai") or {}).get("itra_score_model") or DEFAULT_ITRA_SCORE_MODEL

    return {
        "has_ability": True,
        "predictions": [
            estimate_goal_prediction(
                g,
                latest,
                weekly_km=weekly_km_6w,
                longest_km=longest_run_km_6w,
                weekly_climb=weekly_climb_6w,
                longest_itra_eq_km=longest_itra_6w,
                cs_vdot=cs_vdot_90d,
                itra_score_model=itra_score_model,
            )
            for g in goals_input
        ],
    }


def _safe_pace(speed):
    if speed is None or speed <= 0.8:
        return None
    pace = 1000.0 / speed
    return round(pace, 1) if 120.0 <= pace <= 1200.0 else None


def _try_rebuild_full_series(store, row):
    """On-demand rebuild of true 1Hz series from read-only FIT for legacy Phase 1 activities.

    Only marks `raw_1s` when the current profile/rules match the activity's original calibration_version;
    never triggers AI or alters historical scores.
    """
    raw_fit = store.files.root / row["raw_fit_path"]
    if not raw_fit.is_file():
        return None, row["series_precision"] or "downsampled_legacy"
    profile = store.settings("profile")
    rules = store.settings("sync")
    summary = json.loads(row["summary_json"])
    expected_ver = (
        CALIBRATION_VERSION
        + ":"
        + digest([row["raw_fit_sha256"], summary, profile, rules["min_duration_s"], rules["min_distance_m"]])[:20]
    )
    if row["calibration_version"] != expected_ver:
        return None, "downsampled_legacy"
    try:
        parsed = read_fit(raw_fit)
        rebuilt = calibrate(parsed, summary, profile)
    except (PublicError, ValueError, OSError, KeyError):
        return None, "downsampled_legacy"
    full_points = rebuilt["full_series"]
    rev = row["calibration_version"].split(":")[-1]
    rel_path = f"parsed_series/{row['activity_id']}-{rev}.full.json.gz"
    atomic_write(store.files.root / rel_path, gzip.compress(dump(full_points).encode(), compresslevel=5))
    with store.write() as conn:
        conn.execute(
            "UPDATE activities SET full_series_path=?, series_precision='raw_1s' WHERE activity_id=?",
            (rel_path, row["activity_id"]),
        )
    return full_points, "raw_1s"


def _load_points(store, row, want_full=False):
    precision = row.get("series_precision") or "downsampled_legacy"
    if want_full:
        full_rel = row.get("full_series_path")
        if full_rel and (store.files.root / full_rel).is_file():
            return json.loads(gzip.decompress((store.files.root / full_rel).read_bytes())), "raw_1s"
        rebuilt, new_precision = _try_rebuild_full_series(store, row)
        if rebuilt is not None:
            return rebuilt, new_precision
        precision = new_precision

    overview_file = store.files.root / row["parsed_series_path"]
    if not overview_file.is_file():
        raise PublicError("时序缓存不存在，请尝试重新校准该活动", 404)
    return json.loads(overview_file.read_bytes()), precision


def _pack_columns(points, t0):
    cols = {
        k: []
        for k in ("t", "dist_m", "pace_s_km", "gap_s_km", "hr", "hr_masked", "spm", "alt", "grade", "power", "phase")
    }
    prev_time = None
    for pt in points:
        stamp = pt["time"]
        # Preserve timer pauses / sensor dropouts as explicit null gap markers (no interpolation!)
        if prev_time is not None and stamp - prev_time > 15:
            gap_t = round(((prev_time + stamp) * 0.5) - t0, 1)
            cols["t"].append(gap_t)
            for key in ("dist_m", "pace_s_km", "gap_s_km", "hr", "spm", "alt", "grade", "power"):
                cols[key].append(None)
            cols["hr_masked"].append(0)
            cols["phase"].append("pause")
        prev_time = stamp

        cols["t"].append(round(stamp - t0, 1))
        cols["dist_m"].append(round(pt["distance"], 1) if pt.get("distance") is not None else None)
        cols["pace_s_km"].append(_safe_pace(pt.get("speed")))
        cols["gap_s_km"].append(_safe_pace(pt.get("gap")))
        cols["hr"].append(round(pt["hr"], 1) if pt.get("hr") is not None else None)
        cols["hr_masked"].append(1 if pt.get("hr_masked") else 0)
        cols["spm"].append(round(pt["spm"], 1) if pt.get("spm") is not None else None)
        cols["alt"].append(round(pt["alt"], 1) if pt.get("alt") is not None else None)
        cols["grade"].append(round(pt["grade"] * 100.0, 1) if pt.get("grade") is not None else None)
        cols["power"].append(round(pt["power"], 1) if pt.get("power") is not None else None)
        cols["phase"].append(pt.get("phase") or "main")
    return cols


def activity_series(store, activity_id, mode="overview", start_s=None, end_s=None):
    row = store.one(
        """SELECT activity_id, run_subtype, raw_fit_path, raw_fit_sha256, calibration_version,
                  calibrated_distance_m, moving_duration_s,
                  parsed_series_path, full_series_path, series_precision, summary_json
           FROM activities WHERE activity_id=?""",
        (activity_id,),
    )
    if not row:
        raise PublicError("活动不存在", 404)

    want_full = mode == "range" and start_s is not None and end_s is not None
    points, precision = _load_points(store, row, want_full=want_full)
    if points and row["run_subtype"] == "treadmill_run" and (row["calibrated_distance_m"] or 0) > 0:
        points = [dict(pt) for pt in points]
        reconcile_treadmill_stream(
            points,
            row["calibrated_distance_m"],
            duration_s=row["moving_duration_s"],
        )
    profile = store.settings("profile")
    rest, maximum = profile["rest_hr"], profile["max_hr"]
    bounds = profile["zones"] or [round(rest + (maximum - rest) * ratio) for ratio in (0.60, 0.70, 0.80, 0.90)]

    if not points:
        return {
            "activity_id": activity_id,
            "run_subtype": row["run_subtype"],
            "mode": mode,
            "precision": precision,
            "point_count": 0,
            "total_duration_s": 0.0,
            "hr_zone_bounds": bounds,
            **_pack_columns([], 0.0),
        }

    t0 = points[0]["time"]
    total_duration_s = round(points[-1]["time"] - t0, 1)
    selected = points
    if want_full:
        lo, hi = min(start_s, end_s), max(start_s, end_s)
        selected = [pt for pt in points if lo <= (pt["time"] - t0) <= hi]
        if len(selected) > 4000:
            step = math.ceil(len(selected) / 4000)
            selected = selected[::step]
            precision = "downsampled_window"

    cols = _pack_columns(selected, t0)
    return {
        "activity_id": activity_id,
        "run_subtype": row["run_subtype"],
        "mode": mode,
        "precision": precision,
        "point_count": len(cols["t"]),
        "total_duration_s": total_duration_s,
        "hr_zone_bounds": bounds,
        **cols,
    }


def activity_track(store, activity_id):
    row = store.one(
        """SELECT activity_id, run_subtype, raw_fit_path, raw_fit_sha256, calibration_version,
                  parsed_series_path, full_series_path, series_precision, summary_json
           FROM activities WHERE activity_id=?""",
        (activity_id,),
    )
    if not row:
        raise PublicError("活动不存在", 404)
    if row["run_subtype"] == "treadmill_run":
        return {"activity_id": activity_id, "has_gps": False, "track": [], "km_markers": []}

    points, _ = _load_points(store, row, want_full=False)
    if not points:
        return {"activity_id": activity_id, "has_gps": False, "track": [], "km_markers": []}

    t0 = points[0]["time"]
    raw_gps = []
    km_markers = []
    next_km = 1000.0
    for pt in points:
        if pt.get("lat") is None or pt.get("lon") is None:
            continue
        rel_t = round(pt["time"] - t0, 1)
        dist = round(pt["distance"], 1) if pt.get("distance") is not None else None
        lat, lon = round(pt["lat"], 6), round(pt["lon"], 6)
        pace = _safe_pace(pt.get("speed"))
        hr = round(pt["hr"], 1) if pt.get("hr") is not None else None
        power = round(pt["power"], 1) if pt.get("power") is not None else None
        alt = round(pt["alt"], 1) if pt.get("alt") is not None else None
        raw_gps.append({"t": rel_t, "dist": dist, "lat": lat, "lon": lon, "pace": pace, "hr": hr, "power": power, "alt": alt})
        if dist is not None and dist >= next_km:
            km_markers.append({"km": round(next_km / 1000.0), "lat": lat, "lon": lon, "pace": pace, "t": rel_t})
            next_km += 1000.0

    if len(raw_gps) < 5:
        return {"activity_id": activity_id, "has_gps": False, "track": [], "km_markers": []}

    step = max(1, math.ceil(len(raw_gps) / 1200))
    sampled = raw_gps[::step]
    if sampled[-1] is not raw_gps[-1]:
        sampled.append(raw_gps[-1])
    return {"activity_id": activity_id, "has_gps": True, "track": sampled, "km_markers": km_markers}


def query_activities(
    store,
    subtype="",
    status="",
    grade="",
    q="",
    date_from="",
    date_to="",
    min_ability=None,
    max_ability=None,
    min_quality=None,
    max_quality=None,
    sort_by="date",
    sort_dir="desc",
    offset=0,
    limit=50,
):
    clauses = ["1=1"]
    params = []
    if subtype:
        clauses.append("a.run_subtype=?")
        params.append(subtype)
    if status:
        clauses.append("a.status=?")
        params.append(status)
    if grade:
        clauses.append("a.data_quality_grade=?")
        params.append(grade)
    if date_from:
        clauses.append("substr(a.start_time_local,1,10)>=?")
        params.append(date_from)
    if date_to:
        clauses.append("substr(a.start_time_local,1,10)<=?")
        params.append(date_to)
    if min_ability is not None:
        clauses.append("e.single_ability_score>=?")
        params.append(min_ability)
    if max_ability is not None:
        clauses.append("e.single_ability_score<=?")
        params.append(max_ability)
    if min_quality is not None:
        clauses.append("e.single_quality_score>=?")
        params.append(min_quality)
    if max_quality is not None:
        clauses.append("e.single_quality_score<=?")
        params.append(max_quality)
    if q.strip():
        like = f"%{q.strip()}%"
        clauses.append(
            "(a.title LIKE ? OR coalesce(json_extract(e.output_json,'$.ai_review.headline'),'') LIKE ? "
            "OR coalesce(json_extract(e.output_json,'$.ai_review.summary'),'') LIKE ?)"
        )
        params.extend([like, like, like])

    where_sql = " AND ".join(clauses)
    col = SORT_COLUMNS.get(sort_by, "a.start_time_local")
    direction = "ASC" if sort_dir == "asc" else "DESC"
    order_sql = f"{col} {direction}, a.start_time_local DESC, a.activity_id DESC"

    total = store.one(
        f"""SELECT count(*) AS n FROM activities a
            LEFT JOIN activity_evaluations e ON e.activity_id=a.activity_id AND e.is_current=1
            WHERE {where_sql}""",
        tuple(params),
    )["n"]

    rows = store.rows(
        f"""SELECT a.activity_id, a.title, a.run_subtype, a.start_time_local,
                   a.calibrated_distance_m, a.moving_duration_s, a.elevation_gain_m,
                   a.data_quality_grade, a.conflict_flag, a.status,
                   e.single_ability_score, e.single_quality_score,
                   json_extract(e.output_json,'$.single_scores.itra_score.realized_score') AS itra_realized_score,
                   json_extract(e.output_json,'$.ai_review.headline') AS headline,
                   json_extract(e.output_json,'$.run_type_label_zh') AS run_type_label_zh
            FROM activities a
            LEFT JOIN activity_evaluations e ON e.activity_id=a.activity_id AND e.is_current=1
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?""",
        (*params, limit, offset),
    )
    return rows, total


def cascade_preview(store, activity_id):
    row = store.one(
        "SELECT activity_id, start_time_local, start_time_utc, status FROM activities WHERE activity_id=?",
        (activity_id,),
    )
    if not row:
        raise PublicError("活动不存在", 404)
    affected = store.rows(
        """SELECT activity_id, start_time_local FROM activities
           WHERE status NOT IN ('ignored_short', 'conflict', 'error')
             AND (start_time_local, start_time_utc, activity_id) >= (?, ?, ?)
           ORDER BY start_time_local ASC, start_time_utc ASC, activity_id ASC""",
        (row["start_time_local"], row["start_time_utc"], row["activity_id"]),
    )
    return {
        "activity_id": activity_id,
        "affected_count": len(affected),
        "from_date": affected[0]["start_time_local"][:10] if affected else None,
        "to_date": affected[-1]["start_time_local"][:10] if affected else None,
    }


def resolve_conflict(store, manager, activity_id, action):
    row = store.one("SELECT activity_id, status FROM activities WHERE activity_id=?", (activity_id,))
    if not row:
        raise PublicError("活动不存在", 404)
    if row["status"] != "conflict":
        raise PublicError("该活动并非冲突状态", 409)
    if action == "ignore":
        with store.write() as conn:
            conn.execute(
                "UPDATE activities SET conflict_flag=0, status='ignored_short' WHERE activity_id=?",
                (activity_id,),
            )
        return {"activity_id": activity_id, "status": "ignored_short"}
    with store.write() as conn:
        conn.execute(
            "UPDATE activities SET conflict_flag=0, status='pending_ai' WHERE activity_id=?",
            (activity_id,),
        )
    task = manager.submit("single", {"activity_id": activity_id})
    return {"activity_id": activity_id, "status": "pending_ai", **task}


def sync_profile_reference(store):
    """Extract physiological HR/LTHR/FTP reference from the most recent FIT device_profile."""
    rows = store.rows(
        """SELECT a.start_time_local, m.metrics_json
           FROM activities a
           JOIN activity_metrics m ON m.activity_id=a.activity_id AND m.is_current=1
           ORDER BY a.start_time_local DESC LIMIT 20"""
    )
    for row in rows:
        metrics = json.loads(row["metrics_json"])
        dp = metrics.get("device_profile")
        if dp and any(dp.get(k) for k in ("max_hr", "rest_hr", "threshold_hr")):
            return {
                "source": "fit_device_profile",
                "from_date": row["start_time_local"][:10],
                "max_hr": dp.get("max_hr"),
                "rest_hr": dp.get("rest_hr"),
                "threshold_hr": dp.get("threshold_hr"),
                "zones": dp.get("hr_zone_bounds") or [],
                "ftp_w": dp.get("ftp_w"),
            }
    raise PublicError("本地归档的 FIT 记录中暂未检测到手表生理阈值信息（请先导入近期佳明跑步记录）", 404)


def treadmill_calibration_info(store, activity_id):
    """Return auto-detected treadmill speed plateaus, auto-warp preview, and saved manual config."""
    row = store.one(
        """SELECT a.activity_id, a.run_subtype, a.raw_fit_path, a.raw_distance_m,
                  a.calibrated_distance_m, a.moving_duration_s, a.summary_json, m.metrics_json
           FROM activities a
           JOIN activity_metrics m ON m.activity_id=a.activity_id AND m.is_current=1
           WHERE a.activity_id=?""",
        (activity_id,),
    )
    if not row:
        raise PublicError("活动不存在", 404)
    if row["run_subtype"] != "treadmill_run":
        raise PublicError("仅支持跑步机记录使用分段时速校准", 409)

    summary = json.loads(row["summary_json"])
    metrics = json.loads(row["metrics_json"])
    saved_cfg = summary.get("treadmill_calibration")
    if not isinstance(saved_cfg, dict):
        saved_cfg = {"mode": "auto"}
    original_distance = float(summary.get("original_distance_m") or row["calibrated_distance_m"] or 0.0)
    raw_stream_m = None
    detected_plateaus = []
    auto_meta = None

    fit_file = store.files.root / row["raw_fit_path"]
    if fit_file.is_file():
        try:
            parsed = read_fit(fit_file)
            samples = parsed["samples"]
            valid_d = [float(pt["distance"]) for pt in samples if pt.get("distance") is not None]
            raw_stream_m = round(max(valid_d), 1) if valid_d else round(float(parsed["raw_distance"] or 0.0), 1)
            plateaus = detect_treadmill_plateaus(samples)
            auto_summary = {
                **summary,
                "distance_m": original_distance or row["calibrated_distance_m"],
                "subtype": "treadmill_run",
                "treadmill_calibration": {"mode": "auto"},
            }
            auto_cal = calibrate(parsed, auto_summary, store.settings("profile"))
            auto_pts = auto_cal["full_series"]
            auto_meta = auto_cal["metrics"].get("treadmill_calibration")
            for pl in plateaus:
                a, b = pl["idx_start"], pl["idx_end"]
                pad_l = min(15, max(0, (b - a) // 4))
                pad_r = min(10, max(0, (b - a) // 4))
                seg_pts = auto_pts[a + pad_l : max(a + pad_l + 1, b - pad_r)]
                spds = [float(pt["speed"]) for pt in seg_pts if pt.get("speed") and float(pt["speed"]) >= 1.0]
                if not spds:
                    spds = [float(pt["speed"]) for pt in auto_pts[a:b] if pt.get("speed") and float(pt["speed"]) > 0]
                auto_spd_ms = sorted(spds)[len(spds) // 2] if spds else pl["watch_speed_ms"]
                d0 = float(auto_pts[a]["distance"]) if a < len(auto_pts) and auto_pts[a].get("distance") is not None else 0.0
                d1 = float(auto_pts[b - 1]["distance"]) if b - 1 < len(auto_pts) and auto_pts[b - 1].get("distance") is not None else d0
                detected_plateaus.append(
                    {
                        "index": pl["index"],
                        "start_s": pl["start_s"],
                        "end_s": pl["end_s"],
                        "duration_s": pl["duration_s"],
                        "watch_speed_kmh": pl["watch_speed_kmh"],
                        "auto_speed_kmh": round(auto_spd_ms * 3.6, 2),
                        "estimated_distance_m": round(max(0.0, d1 - d0), 1),
                        "avg_hr": pl["avg_hr"],
                    }
                )
        except (NotRunning, PublicError, OSError, ValueError):
            pass

    return {
        "activity_id": activity_id,
        "run_subtype": row["run_subtype"],
        "calibrated_distance_m": row["calibrated_distance_m"],
        "original_distance_m": original_distance,
        "raw_stream_distance_m": raw_stream_m,
        "moving_duration_s": row["moving_duration_s"],
        "mode": saved_cfg.get("mode", "auto"),
        "saved_config": saved_cfg,
        "active_calibration": metrics.get("treadmill_calibration"),
        "auto_preview": auto_meta,
        "detected_plateaus": detected_plateaus,
    }
