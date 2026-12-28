"""Deterministic weekly/monthly training period aggregator.

Strictly enforces consistent reporting semantics:
- Excludes ignored_short, conflict, and error activities; includes pending_ai in volume/climb.
- HR zone intensity distribution uses valid HR duration as denominator and exposes hr_coverage_ratio
  (activities without HR are NEVER counted as low-intensity).
"""

import calendar
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from chasqui.ai.local_algo import estimate_goal_prediction
from chasqui.ai.physiology import DEFAULT_ITRA_SCORE_MODEL


def resolve_period(report_type: str, tz_name: str, target_date: date | None = None, previous_complete: bool = False):
    today = datetime.now(ZoneInfo(tz_name)).date()
    ref = target_date or today
    if report_type == "weekly":
        if previous_complete and target_date is None:
            ref = today - timedelta(days=7)
        start = ref - timedelta(days=ref.weekday())
        end = start + timedelta(days=6)
        iso_year, iso_week, _ = start.isocalendar()
        period_key = f"{iso_year}-W{iso_week:02d}"
    else:
        if previous_complete and target_date is None:
            first_this = today.replace(day=1)
            ref = first_this - timedelta(days=1)
        start = ref.replace(day=1)
        last_day = calendar.monthrange(ref.year, ref.month)[1]
        end = ref.replace(day=last_day)
        period_key = f"{ref.year:04d}-{ref.month:02d}"

    is_partial = today < end
    return {
        "report_type": report_type,
        "period_key": period_key,
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "is_partial": is_partial,
        "as_of": min(today, end).isoformat(),
    }


def _previous_period_bounds(report_type: str, start_iso: str):
    start = date.fromisoformat(start_iso)
    if report_type == "weekly":
        prev_start = start - timedelta(days=7)
        prev_end = start - timedelta(days=1)
    else:
        prev_end = start - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
    return prev_start.isoformat(), prev_end.isoformat()


def aggregate_period(store, period: dict) -> dict:
    start_iso = period["period_start"]
    end_iso = period["period_end"]
    profile = store.settings("profile")

    rows = store.rows(
        """SELECT a.activity_id, a.title, a.run_subtype, a.start_time_local,
                  a.calibrated_distance_m, a.moving_duration_s, a.elevation_gain_m,
                  a.status, m.metrics_json,
                  e.single_ability_score, e.single_quality_score, e.output_json,
                  s.snapshot_json
           FROM activities a
           JOIN activity_metrics m ON m.activity_id=a.activity_id AND m.is_current=1
           LEFT JOIN activity_evaluations e ON e.activity_id=a.activity_id AND e.is_current=1
           LEFT JOIN ability_snapshots s ON s.activity_id=a.activity_id AND s.is_current=1
           WHERE a.status NOT IN ('ignored_short', 'conflict', 'error')
             AND substr(a.start_time_local, 1, 10) >= ?
             AND substr(a.start_time_local, 1, 10) <= ?
           ORDER BY a.start_time_local ASC, a.start_time_utc ASC, a.activity_id ASC""",
        (start_iso, end_iso),
    )

    prev_start, prev_end = _previous_period_bounds(period["report_type"], start_iso)
    prev_dist_row = store.one(
        """SELECT coalesce(sum(calibrated_distance_m), 0) AS m
           FROM activities
           WHERE status NOT IN ('ignored_short', 'conflict', 'error')
             AND substr(start_time_local, 1, 10) >= ?
             AND substr(start_time_local, 1, 10) <= ?""",
        (prev_start, prev_end),
    )
    prev_km = round((prev_dist_row["m"] or 0.0) / 1000.0, 1)

    total_m = 0.0
    total_dur = 0.0
    total_elev = 0.0
    scored_count = 0
    subtype_map = defaultdict(lambda: {"count": 0, "distance_km": 0.0, "elevation_gain_m": 0.0, "duration_s": 0.0})
    zone_totals = [0.0] * 5
    valid_hr_s = 0.0
    ef_vals = []
    dec_vals = []
    load_end = None
    key_runs = []

    for r in rows:
        km = (r["calibrated_distance_m"] or 0.0) / 1000.0
        dur = r["moving_duration_s"] or 0.0
        elev = r["elevation_gain_m"] or 0.0
        total_m += r["calibrated_distance_m"] or 0.0
        total_dur += dur
        total_elev += elev
        sb = subtype_map[r["run_subtype"]]
        sb["count"] += 1
        sb["distance_km"] = round(sb["distance_km"] + km, 1)
        sb["elevation_gain_m"] = round(sb["elevation_gain_m"] + elev, 0)
        sb["duration_s"] = round(sb["duration_s"] + dur, 1)

        metrics = json.loads(r["metrics_json"])
        zones = metrics.get("hr_zones_s")
        if isinstance(zones, list) and len(zones) == 5 and sum(zones) > 0:
            for idx, val in enumerate(zones):
                zone_totals[idx] += float(val)
            valid_hr_s += sum(float(v) for v in zones)
        if metrics.get("efficiency_factor") is not None:
            ef_vals.append(float(metrics["efficiency_factor"]))
        if metrics.get("aerobic_decoupling_pct") is not None:
            dec_vals.append(float(metrics["aerobic_decoupling_pct"]))
        if metrics.get("atl_snapshot") is not None and metrics.get("ctl_snapshot") is not None:
            atl, ctl, tsb = metrics["atl_snapshot"], metrics["ctl_snapshot"], metrics["tsb_snapshot"]
            load_end = {
                "atl": round(atl, 1),
                "ctl": round(ctl, 1),
                "tsb": round(tsb, 1),
                "acwr": round(atl / ctl, 2) if ctl >= 5 else None,
            }

        if r["single_ability_score"] is not None:
            scored_count += 1
        headline = ""
        if r["output_json"]:
            headline = (json.loads(r["output_json"]).get("ai_review") or {}).get("headline", "")
        key_runs.append(
            {
                "activity_id": r["activity_id"],
                "date": r["start_time_local"][:10],
                "title": r["title"],
                "run_subtype": r["run_subtype"],
                "distance_km": round(km, 2),
                "elevation_gain_m": round(elev, 0),
                "ability_score": r["single_ability_score"],
                "quality_score": r["single_quality_score"],
                "headline": headline,
            }
        )

    total_km = round(total_m / 1000.0, 1)
    volume_change_pct = round(((total_km - prev_km) / prev_km) * 100.0, 1) if prev_km > 0 else None
    hr_coverage_ratio = round(min(1.0, valid_hr_s / total_dur), 3) if total_dur > 0 else 0.0

    seiler_80_20 = None
    hr_zones_pct = None
    if valid_hr_s > 0:
        hr_zones_pct = [round((z / valid_hr_s) * 100.0, 1) for z in zone_totals]
        seiler_80_20 = {
            "low_pct": round(((zone_totals[0] + zone_totals[1]) / valid_hr_s) * 100.0, 1),
            "mid_pct": round((zone_totals[2] / valid_hr_s) * 100.0, 1),
            "high_pct": round(((zone_totals[3] + zone_totals[4]) / valid_hr_s) * 100.0, 1),
        }

    # Ability change across period (compare last snapshot before period start vs last snapshot in period)
    before_snap_row = store.one(
        """SELECT s.snapshot_json FROM ability_snapshots s
           JOIN activities a USING(activity_id)
           WHERE s.is_current=1 AND a.status NOT IN ('ignored_short', 'conflict', 'error')
             AND substr(a.start_time_local, 1, 10) < ?
           ORDER BY a.start_time_local DESC, a.start_time_utc DESC, a.activity_id DESC LIMIT 1""",
        (start_iso,),
    )
    in_snaps = [json.loads(r["snapshot_json"]) for r in rows if r["snapshot_json"]]
    ability_start = json.loads(before_snap_row["snapshot_json"]) if before_snap_row else (in_snaps[0] if in_snaps else None)
    ability_end = in_snaps[-1] if in_snaps else ability_start
    road_delta = (
        round(ability_end["road_ability_score"] - ability_start["road_ability_score"], 1)
        if ability_start and ability_end
        else None
    )
    trail_delta = (
        round(ability_end["trail_ability_score"] - ability_start["trail_ability_score"], 1)
        if ability_start and ability_end
        else None
    )

    ref_end = date.fromisoformat(period["as_of"])
    upcoming_goals = []
    for g in profile.get("goals", []):
        try:
            days_left = (date.fromisoformat(g["date"]) - ref_end).days
            if days_left >= 0:
                upcoming_goals.append({**g, "days_to_race": days_left})
        except (KeyError, ValueError, TypeError):
            continue
    upcoming_goals.sort(key=lambda item: item["days_to_race"])
    if upcoming_goals and ability_end:
        since_6w = (ref_end - timedelta(days=41)).isoformat()
        rows_6w = store.rows(
            """SELECT calibrated_distance_m, elevation_gain_m FROM activities
               WHERE status NOT IN ('ignored_short', 'conflict', 'error')
                 AND substr(start_time_local, 1, 10) >= ?
                 AND substr(start_time_local, 1, 10) <= ?""",
            (since_6w, period["as_of"]),
        )
        weekly_km_6w = (
            round(sum((r["calibrated_distance_m"] or 0.0) for r in rows_6w) / 6000.0, 1) if rows_6w else None
        )
        longest_km_6w = (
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
        itra_score_model = (store.settings("ai") or {}).get("itra_score_model") or DEFAULT_ITRA_SCORE_MODEL
        for goal_item in upcoming_goals[:3]:
            goal_item["prediction"] = estimate_goal_prediction(
                goal_item,
                ability_end,
                weekly_km=weekly_km_6w,
                longest_km=longest_km_6w,
                weekly_climb=weekly_climb_6w,
                longest_itra_eq_km=longest_itra_6w,
                itra_score_model=itra_score_model,
            )

    # Determine overall athlete discipline profile for period report specialization
    counts_row = store.one(
        """SELECT sum(run_subtype != 'trail_run') AS road_n, sum(run_subtype = 'trail_run') AS trail_n
           FROM activities WHERE status NOT IN ('ignored_short', 'conflict', 'error')"""
    )
    all_road_n = int((counts_row["road_n"] if counts_row else 0) or 0)
    all_trail_n = int((counts_row["trail_n"] if counts_row else 0) or 0)
    discipline_profile = (
        "dual" if (all_road_n > 0 and all_trail_n > 0) else ("trail_only" if all_trail_n > 0 else "road_only")
    )

    # Pick up to 4 most representative workouts using ITRA equivalent distance (fair to mountain trails!)
    top_runs = sorted(
        key_runs,
        key=lambda item: (
            (item["quality_score"] or 0) * 0.4
            + (item["distance_km"] + (item["elevation_gain_m"] or 0) / 100.0) * 2.2
        ),
        reverse=True,
    )[:4]

    return {
        **period,
        "discipline_profile": discipline_profile,
        "activity_ids": [row["activity_id"] for row in rows],
        "run_count": len(rows),
        "scored_count": scored_count,
        "total_distance_km": total_km,
        "prev_period_distance_km": prev_km,
        "volume_change_pct": volume_change_pct,
        "total_duration_s": round(total_dur, 1),
        "total_elevation_gain_m": round(total_elev, 1),
        "subtype_breakdown": dict(subtype_map),
        "hr_zones_s": [round(z, 1) for z in zone_totals] if valid_hr_s > 0 else None,
        "hr_zones_pct": hr_zones_pct,
        "hr_coverage_ratio": hr_coverage_ratio,
        "seiler_80_20": seiler_80_20,
        "avg_ef": round(sum(ef_vals) / len(ef_vals), 2) if ef_vals else None,
        "avg_decoupling_pct": round(sum(dec_vals) / len(dec_vals), 1) if dec_vals else None,
        "ability_start": ability_start,
        "ability_end": ability_end,
        "road_delta": road_delta,
        "trail_delta": trail_delta,
        "load_end": load_end,
        "key_runs": top_runs,
        "upcoming_goals": upcoming_goals[:3],
    }
