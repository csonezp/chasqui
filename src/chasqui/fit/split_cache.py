"""Upgrade cached per-kilometer splits and backfill legacy treadmill calibrations."""
import gzip
import json
from itertools import pairwise

from chasqui.config import PublicError, atomic_write, dump
from chasqui.fit.calibration import calibrate
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.fit.splits import SPLITS_VERSION, kilometer_splits

_TREADMILL_REFRESH_KEYS = (
    "splits",
    "splits_version",
    "treadmill_calibration",
    "avg_pace_s_per_km",
    "avg_gap_s_per_km",
    "terrain_pace_s_km",
    "avg_stride_length_m",
    "pace_cv",
    "late_fade_pct",
    "split_ratio",
    "efficiency_factor",
    "best_mmp_vdot",
    "mmp_gap_speed_m_s",
    "mmp_power_w",
    "avg_power_w",
    "normalized_power_w",
    "max_power_w",
    "intensity_factor",
    "variability_index",
    "power_ef",
    "power_w_per_kg",
    "running_ecor_j_kg_m",
    "rtss",
    "segments",
    "workout_blocks",
    "effective_vdot",
    "submax_vdot",
    "steady_state_vo2max",
    "steady_state_vdot",
    "steady_state_vdot_sd",
    "steady_state_windows",
    "steady_state_hrr_pct",
    "reference_anchor",
)


def _from_full_series(root, source):
    rel = source["full_series_path"]
    if not rel:
        return None
    try:
        with gzip.open(root / rel, "rt") as fh:
            points = json.load(fh)
        if not points:
            return None
        timer = sum(p.get("timer_dt", p["dt"]) for p in points)
        if abs(timer - source["moving_duration_s"]) > 1:
            return None
        if any(q["time"] - p["time"] > 60 and "timer_dt" not in q for p, q in pairwise(points)):
            return None
        return kilometer_splits(points, source["calibrated_distance_m"], source["run_subtype"])
    except (OSError, EOFError, ValueError, TypeError, KeyError):
        return None


def refresh_legacy_splits(store, identity, revision, metrics):
    """Return whether splits from this exact calibration are ready for display or scoring."""
    if (metrics.get("splits_version") or 0) >= SPLITS_VERSION:
        return True
    source = store.one(
        """SELECT raw_fit_path, parsed_series_path, full_series_path,
                  calibrated_distance_m, moving_duration_s, run_subtype, summary_json
           FROM activities WHERE activity_id=? AND calibration_version=?""",
        (identity, revision),
    )
    if not source:
        return False

    is_treadmill = source["run_subtype"] == "treadmill_run"
    splits = None if is_treadmill else _from_full_series(store.files.root, source)
    treadmill_cal = None
    if splits is None:
        try:
            parsed = read_fit(store.files.root / source["raw_fit_path"])
            summary = {
                **json.loads(source["summary_json"]),
                "distance_m": source["calibrated_distance_m"],
                "subtype": source["run_subtype"],
            }
            cal = calibrate(parsed, summary, store.settings("profile"))
            splits = cal["metrics"]["splits"]
            if is_treadmill:
                treadmill_cal = cal
        except (NotRunning, PublicError, OSError, ValueError):
            if is_treadmill:
                splits = _from_full_series(store.files.root, source)
            if splits is None:
                return False

    if treadmill_cal is not None:
        # Atomically refresh overview & full 1Hz series so charts match upgraded splits & GAP
        root = store.files.root
        if source.get("parsed_series_path"):
            atomic_write(root / source["parsed_series_path"], dump(treadmill_cal["series"]).encode())
        if source.get("full_series_path"):
            atomic_write(
                root / source["full_series_path"],
                gzip.compress(dump(treadmill_cal["full_series"]).encode(), compresslevel=5),
            )
        refreshed_fields = {
            key: treadmill_cal["metrics"][key]
            for key in _TREADMILL_REFRESH_KEYS
            if key in treadmill_cal["metrics"]
        }
        refreshed_fields["splits_version"] = SPLITS_VERSION
        with store.write() as conn:
            row = conn.execute(
                """SELECT metrics_json FROM activity_metrics
                   WHERE activity_id=? AND calibration_version=? AND is_current=1
                   AND coalesce(json_extract(metrics_json, '$.splits_version'), 0) < ?""",
                (identity, revision, SPLITS_VERSION),
            ).fetchone()
            if row:
                merged = {**json.loads(row["metrics_json"]), **refreshed_fields}
                conn.execute(
                    """UPDATE activity_metrics SET metrics_json=?
                       WHERE activity_id=? AND calibration_version=? AND is_current=1""",
                    (dump(merged), identity, revision),
                )
                conn.execute(
                    """UPDATE activities SET calibration_log_json=?
                       WHERE activity_id=? AND calibration_version=?""",
                    (dump(treadmill_cal["logs"]), identity, revision),
                )
        metrics.update(refreshed_fields)
        return True

    with store.write() as conn:
        conn.execute(
            """UPDATE activity_metrics SET metrics_json=json_set(metrics_json, '$.splits', json(?), '$.splits_version', ?)
               WHERE activity_id=? AND calibration_version=? AND is_current=1
               AND coalesce(json_extract(metrics_json, '$.splits_version'), 0) < ?""",
            (dump(splits), SPLITS_VERSION, identity, revision, SPLITS_VERSION),
        )
    metrics.update(splits=splits, splits_version=SPLITS_VERSION)
    return True


def backfill_legacy_treadmill_activities(store):
    """Idempotently upgrade all legacy treadmill records to current SPLITS_VERSION (GAP, splits & 1Hz series)."""
    rows = store.rows(
        """SELECT a.activity_id, m.calibration_version, m.metrics_json
           FROM activities a
           JOIN activity_metrics m ON m.activity_id=a.activity_id AND m.is_current=1
           WHERE a.run_subtype='treadmill_run'
             AND a.status NOT IN ('ignored_short', 'conflict', 'error')
             AND coalesce(json_extract(m.metrics_json, '$.splits_version'), 0) < ?""",
        (SPLITS_VERSION,),
    )
    upgraded = 0
    for row in rows:
        metrics = json.loads(row["metrics_json"])
        if refresh_legacy_splits(store, row["activity_id"], row["calibration_version"], metrics):
            upgraded += 1
    return upgraded
