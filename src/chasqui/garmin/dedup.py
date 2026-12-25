import gzip
import hashlib
import json
import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from chasqui.config import atomic_write, dump, now
from chasqui.fit.calibration import CALIBRATION_VERSION, calibrate
from chasqui.fit.parser import read_fit
from chasqui.garmin.zip_importer import garmin_activity_id, normalize


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def archive_file(source, target):
    if target.exists():
        return
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as spool:
        path = Path(spool.name)
        try:
            with source.open("rb") as original:
                shutil.copyfileobj(original, spool, 1024 * 1024)
            spool.flush()
            os.fsync(spool.fileno())
            path.chmod(0o400)
            path.replace(target)
        finally:
            path.unlink(missing_ok=True)


def ingest(
    store, path, raw_summary, source, parsed=None, summary_override=None, force=False, *,
    new_only=False, on_new_pending=None,
):
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    by_hash = store.one("SELECT * FROM activities WHERE raw_fit_sha256=?", (checksum,))
    if new_only and by_hash:
        # A ZIP without a Garmin summary can only be recognised once its original FIT is available.
        upstream = garmin_activity_id(raw_summary)
        if upstream and not by_hash["garmin_activity_id"]:
            with store.write() as conn:
                conn.execute(
                    """UPDATE OR IGNORE activities SET garmin_activity_id=?
                    WHERE activity_id=? AND garmin_activity_id IS NULL""", (upstream, by_hash["activity_id"]),
                )
        return by_hash["activity_id"], "existing"
    parsed = parsed or read_fit(path)
    summary = summary_override or normalize(raw_summary, source == "garmin_zip", parsed)
    upstream = summary.get("id")
    by_id = store.one("SELECT * FROM activities WHERE garmin_activity_id=?", (upstream,)) if upstream else None
    if new_only and by_id:
        return by_id["activity_id"], "existing"
    if by_hash and (
        (upstream and by_hash["garmin_activity_id"] not in (None, upstream))
        or (by_id and by_id["activity_id"] != by_hash["activity_id"])
    ):
        with store.write() as conn:
            conn.execute(
                "UPDATE activities SET conflict_flag=1,status='conflict' WHERE activity_id=?",
                (by_hash["activity_id"],),
            )
            for table in ("activity_evaluations", "ability_snapshots"):
                conn.execute(f"UPDATE {table} SET is_current=0 WHERE activity_id=?", (by_hash["activity_id"],))
        return by_hash["activity_id"], "conflict"
    old = by_id or by_hash
    if old:
        prev = json.loads(old["summary_json"])
        summary = {
            key: (summary.get(key) if summary.get(key) not in (None, "") else prev.get(key))
            for key in set(prev) | set(summary)
        }
        if source == "garmin_zip" and old["source_type"] != "garmin_zip" and not summary_override:
            summary = {**summary, **{key: val for key, val in prev.items() if val is not None}}
    profile = store.settings("profile")
    rules = store.settings("sync")
    version = (
        CALIBRATION_VERSION
        + ":"
        + digest([checksum, summary, profile, rules["min_duration_s"], rules["min_distance_m"]])[:20]
    )
    if old and old["calibration_version"] == version and not force:
        return old["activity_id"], "unchanged"
    stamp = datetime.fromtimestamp(parsed["start"], UTC)
    local = stamp.astimezone(ZoneInfo(rules["timezone"])).replace(tzinfo=None).isoformat()
    raw_dist, duration = parsed["raw_distance"], parsed["duration"]
    collisions = (
        []
        if old
        else store.rows(
            """SELECT activity_id FROM activities
        WHERE abs(unixepoch(start_time_utc)-?)<=10 AND abs(moving_duration_s-?)<=5
        AND abs(raw_distance_m-?) <= max(1,?*0.02)""",
            (stamp.timestamp(), duration, raw_dist, raw_dist),
        )
    )
    result = calibrate(parsed, summary, profile)
    identity = old["activity_id"] if old else uuid4().hex
    root = store.files.root
    raw_path = root / "raw_fit" / stamp.strftime("%Y/%m") / f"{checksum}.fit"
    archive_file(path, raw_path)
    if raw_summary:
        raw_json = root / "raw_json" / stamp.strftime("%Y/%m") / f"{identity}-{digest(raw_summary)[:16]}.json"
        if not raw_json.exists():
            atomic_write(raw_json, dump(raw_summary).encode(), 0o400)
    series_rev = version.split(":")[-1]
    series_path = root / "parsed_series" / f"{identity}-{series_rev}.json"
    atomic_write(series_path, dump(result["series"]).encode())
    full_series_path = root / "parsed_series" / f"{identity}-{series_rev}.full.json.gz"
    atomic_write(full_series_path, gzip.compress(dump(result["full_series"]).encode(), compresslevel=5))
    conflict = bool(collisions or (old and old["conflict_flag"]))
    status = (
        "conflict"
        if conflict
        else "ignored_short"
        if (result["distance"] < rules["min_distance_m"] or result["duration"] < rules["min_duration_s"])
        else "pending_ai"
    )
    values = {
        "activity_id": identity,
        "garmin_activity_id": summary.get("id"),
        "raw_fit_sha256": checksum,
        "fingerprint": f"{round(stamp.timestamp() / 10)}|{round(duration / 5)}|{round(raw_dist / 10)}",
        "conflict_flag": int(conflict),
        "source_type": old["source_type"] if old and source == "garmin_zip" else source,
        "run_subtype": result["subtype"],
        "title": summary.get("title") or "跑步",
        "start_time_utc": stamp.isoformat(),
        "start_time_local": local,
        "raw_distance_m": raw_dist,
        "calibrated_distance_m": result["distance"],
        "moving_duration_s": result["duration"],
        "elapsed_duration_s": parsed["elapsed"],
        "elevation_gain_m": result["metrics"]["elevation_gain_m"],
        "elevation_loss_m": result["metrics"]["elevation_loss_m"],
        "data_quality_grade": result["grade"],
        "calibration_version": version,
        "calibration_log_json": dump(result["logs"]),
        "raw_fit_path": str(raw_path.relative_to(root)),
        "parsed_series_path": str(series_path.relative_to(root)),
        "full_series_path": str(full_series_path.relative_to(root)),
        "series_precision": "raw_1s",
        "summary_hash": digest(summary),
        "summary_json": dump(summary),
        "status": status,
        "updated_at": now(),
    }
    with store.write() as conn:
        if old:
            conn.execute(
                "UPDATE activities SET "
                + ",".join(f"{key}=:{key}" for key in values)
                + " WHERE activity_id=:activity_id",
                values,
            )
        else:
            values["created_at"] = now()
            conn.execute(
                f"INSERT INTO activities({','.join(values)}) VALUES({','.join(':' + key for key in values)})",
                values,
            )
        conn.execute("UPDATE activity_metrics SET is_current=0 WHERE activity_id=?", (identity,))
        if status in {"conflict", "ignored_short"}:
            for table in ("activity_evaluations", "ability_snapshots"):
                conn.execute(f"UPDATE {table} SET is_current=0 WHERE activity_id=?", (identity,))
        conn.execute(
            "INSERT OR REPLACE INTO activity_metrics VALUES(?,?,?,1)",
            (identity, version, dump(result["metrics"])),
        )
        if on_new_pending and not old and status == "pending_ai":
            on_new_pending(conn, identity)
    return identity, status
