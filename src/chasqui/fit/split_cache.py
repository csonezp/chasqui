"""Upgrade cached per-kilometer splits without altering the activity's other metrics."""
import gzip
import json
from itertools import pairwise

from chasqui.config import PublicError, dump
from chasqui.fit.calibration import calibrate
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.fit.splits import SPLITS_VERSION, kilometer_splits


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
        """SELECT raw_fit_path, full_series_path, calibrated_distance_m, moving_duration_s, run_subtype, summary_json
           FROM activities WHERE activity_id=? AND calibration_version=?""",
        (identity, revision),
    )
    if not source:
        return False

    splits = _from_full_series(store.files.root, source)
    if splits is None:
        try:
            parsed = read_fit(store.files.root / source["raw_fit_path"])
            summary = {
                **json.loads(source["summary_json"]),
                "distance_m": source["calibrated_distance_m"],
                "subtype": source["run_subtype"],
            }
            splits = calibrate(parsed, summary, store.settings("profile"))["metrics"]["splits"]
        except (NotRunning, PublicError, OSError, ValueError):
            return False
    with store.write() as conn:
        conn.execute(
            """UPDATE activity_metrics SET metrics_json=json_set(metrics_json, '$.splits', json(?), '$.splits_version', ?)
               WHERE activity_id=? AND calibration_version=? AND is_current=1
               AND coalesce(json_extract(metrics_json, '$.splits_version'), 0) < ?""",
            (dump(splits), SPLITS_VERSION, identity, revision, SPLITS_VERSION),
        )
    metrics.update(splits=splits, splits_version=SPLITS_VERSION)
    return True
