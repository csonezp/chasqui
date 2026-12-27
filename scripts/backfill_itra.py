"""Backfill ITRA fields on current published trail evaluations. Dry run unless --apply."""

import argparse
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from chasqui.ai.local_algo import score_local
from chasqui.ai.physiology import DEFAULT_ITRA_SCORE_MODEL
from chasqui.config import Files, dump
from chasqui.db.repositories import Store
from chasqui.scoring.engine import Engine
from chasqui.server.task_manager import Context, TaskManager

TARGETS = """
    SELECT a.activity_id, a.start_time_local, a.raw_fit_path, e.scoring_run_id, e.output_json,
           s.snapshot_json, r.status AS run_status, r.frozen_config_json
    FROM activities a
    LEFT JOIN activity_evaluations e ON e.activity_id=a.activity_id AND e.is_current=1
    LEFT JOIN ability_snapshots s ON s.activity_id=a.activity_id AND s.scoring_run_id=e.scoring_run_id
                                AND s.is_current=1
    LEFT JOIN scoring_runs r ON r.scoring_run_id=e.scoring_run_id
    WHERE a.run_subtype='trail_run' AND a.status NOT IN ('ignored_short','conflict','error')
    ORDER BY a.start_time_local, a.start_time_utc, a.activity_id
"""


class LocalScorer:
    @staticmethod
    def call(name, config, prompt, schema, *, context=None):
        if name != "local_algo":
            raise RuntimeError("Backfill requires the deterministic local algorithm")
        return score_local(prompt, config, schema)


def compute(snapshot, data_dir, row, score_model=DEFAULT_ITRA_SCORE_MODEL):
    """Use the normal single-activity scoring path with the original athlete profile and preset."""
    original = json.loads(row["frozen_config_json"])
    with tempfile.TemporaryDirectory(prefix="chasqui-itra-") as tmp:
        files = Files(tmp)
        with closing(sqlite3.connect(files.root / "run_analyzer.db")) as scratch:
            snapshot.backup(scratch)
        store = Store(files)
        # Older metric revisions may consult the target FIT for missing workout steps.
        raw = Path(row["raw_fit_path"])
        if raw.is_absolute() or ".." in raw.parts or raw.parts[:1] != ("raw_fit",):
            raise ValueError("Unexpected raw FIT path")
        if (data_dir / raw).is_file():
            (files.root / raw).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(data_dir / raw, files.root / raw)
        preset = original.get("local_algo_model") or "balanced_v1"
        store.put(
            "ai",
            {
                "active": "local_algo",
                "itra_score_model": score_model,
                "providers": {"local_algo": {"model": preset}},
            },
        )
        store.put("profile", original["profile"])
        store.put("feishu", {"mode": "off"})
        engine = Engine(store, LocalScorer())
        manager = TaskManager(store, None, None, engine)
        aid = row["activity_id"]
        task_id = manager.submit("single", {"activity_id": aid})["task_id"]
        engine.score(Context(manager, task_id), "single", [aid], {})
        result = store.one(
            """SELECT e.output_json FROM background_tasks t JOIN activity_evaluations e USING(scoring_run_id)
               WHERE t.task_id=? AND e.activity_id=? AND e.is_current=1""", (task_id, aid),
        )
        output = json.loads(result["output_json"])
        return output["single_scores"]["itra_score"], output["overall_scores_update"]["itra_index"]


def apply_field(obj, key, value, *, replace=False):
    if obj.get(key) is not None and obj[key] != value:
        if not replace:
            raise ValueError(f"Existing {key} differs from the computed value (pass --replace to upgrade)")
        obj[key] = value
        return True
    if value is not None and obj.get(key) is None:
        obj[key] = value
        return True
    return False


def apply_change(conn, change):
    table, column, aid, run, old, new = change
    updated = conn.execute(
        f"UPDATE {table} SET {column}=? WHERE activity_id=? AND scoring_run_id=? AND is_current=1 AND {column}=?",
        (new, aid, run, old),
    )
    if updated.rowcount != 1:
        raise RuntimeError(f"Current {table} row changed for {aid}")


def plan(snapshot, data_dir, expect, *, score_model=DEFAULT_ITRA_SCORE_MODEL, replace=False):
    snapshot.row_factory = sqlite3.Row
    rows = snapshot.execute(TARGETS).fetchall()
    if expect is not None and len(rows) != expect:
        raise ValueError(f"Expected {expect} trail activities, found {len(rows)}")
    changes = []
    for row in rows:
        aid, run = row["activity_id"], row["scoring_run_id"]
        if row["run_status"] != "published" or not row["snapshot_json"]:
            raise ValueError(f"No matching published evaluation and snapshot for {aid}")
        single, overall = compute(snapshot, data_dir, row, score_model=score_model)
        evaluation, ability = json.loads(row["output_json"]), json.loads(row["snapshot_json"])
        added_single = apply_field(evaluation["single_scores"], "itra_score", single, replace=replace)
        added_index = apply_field(evaluation["overall_scores_update"], "itra_index", overall, replace=replace)
        added_snapshot = apply_field(ability, "itra_index", overall, replace=replace)
        for changed, table, col, obj in (
            (added_single or added_index, "activity_evaluations", "output_json", evaluation),
            (added_snapshot, "ability_snapshots", "snapshot_json", ability),
        ):
            if changed:
                change = (table, col, aid, run, row[col], dump(obj))
                apply_change(snapshot, change)
                changes.append(change)
        # The next calculation sees only these additions, never a replacement for a published ability curve.
        snapshot.commit()
        print(dump({"start": row["start_time_local"], "activity_id": aid, "single": single, "overall": overall}))
    return changes


def backup_database(path):
    folder = path.parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    fd, name = tempfile.mkstemp(prefix=f"before-itra-{stamp}-", suffix=".sqlite3", dir=folder)
    os.close(fd)
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader,
        closing(sqlite3.connect(name)) as backup,
    ):
        reader.backup(backup)
        if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite backup failed its integrity check")
    return name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(os.getenv("CHASQUI_DATA", "data")))
    parser.add_argument("--expect-count", type=int)
    parser.add_argument(
        "--model",
        choices=("wr_v2", "course_refit_v1", "legacy"),
        default=DEFAULT_ITRA_SCORE_MODEL,
        help="ITRA scoring model to compute (default: wr_v2).",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace existing ITRA fields when upgrading from an older model (still dry-run unless --apply).",
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    data_dir = args.data_dir.resolve()
    path = data_dir / "run_analyzer.db"
    mode = "rw" if args.apply else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=10)) as live:
        version = live.execute("PRAGMA data_version").fetchone()[0]
        with closing(sqlite3.connect(":memory:")) as snapshot:
            live.backup(snapshot)
            changes = plan(snapshot, data_dir, args.expect_count, score_model=args.model, replace=args.replace)
        if not args.apply or not changes:
            print(f"Rows needing updates: {len(changes)}")
            return
        live.execute("PRAGMA foreign_keys=ON")
        with live:
            live.execute("BEGIN IMMEDIATE")
            if live.execute("PRAGMA data_version").fetchone()[0] != version:
                raise RuntimeError("Database changed during calculation; rerun to use the new snapshot")
            print("Backup:", backup_database(path))
            for change in changes:
                apply_change(live, change)
            if live.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("SQLite foreign key check failed")
        print(f"Updated {len(changes)} rows")


if __name__ == "__main__":
    main()
