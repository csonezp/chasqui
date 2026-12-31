import fcntl
import json
import logging
import random
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from chasqui.config import PublicError, dump, effective_scoring_mode, now
from chasqui.db.repositories import enqueue_card
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.garmin.dedup import digest, ingest
from chasqui.garmin.personal_api import check_gate
from chasqui.garmin.zip_importer import (
    MAX_FIT,
    SummaryIndex,
    activity_start,
    entries,
    garmin_activity_id,
    normalize,
)
from chasqui.scoring.engine import NeedsAI, persist_loads

SYNC_TASKS = {"zip", "full_sync", "incremental"}
REPORT_TASKS = {"weekly_report", "monthly_report", "retry_report"}
TERMINAL = {"completed", "failed", "paused", "interrupted", "cancelled"}


def emit(conn, task_id, kind, payload):
    conn.execute(
        "INSERT INTO task_events(task_id,event_type,payload_json,created_at) VALUES(?,?,?,?)",
        (task_id, kind, dump(payload), now()),
    )


class Paused(Exception):
    pass


class Context:
    def __init__(self, manager, task_id):
        self.manager, self.store, self.task_id = manager, manager.store, task_id

    def check(self):
        if (
            self.manager.stopping.is_set()
            or self.store.one("SELECT pause_requested FROM background_tasks WHERE task_id=?", (self.task_id,))[
                "pause_requested"
            ]
        ):
            raise Paused()

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.manager.stopping.wait(min(left, 0.3))
            self.check()

    def event(self, stage, message, done=0, total=0):
        with self.store.write() as conn:
            conn.execute(
                """UPDATE background_tasks SET current_stage=?,current_message=?,processed_items=?,total_items=?
                WHERE task_id=?""",
                (stage, message, done, total, self.task_id),
            )
            emit(
                conn,
                self.task_id,
                "progress",
                {"stage": stage, "message": message, "processed": done, "total": total},
            )

    def cursor(self, state, identity=None):
        with self.store.write() as conn:
            conn.execute(
                """UPDATE background_tasks SET cursor_json=?,checkpoint_activity_id=coalesce(?,checkpoint_activity_id),
                skipped_items=?,failed_items=? WHERE task_id=?""",
                (dump(state), identity, state.get("skipped", 0), state.get("bad", 0), self.task_id),
            )


class TaskManager:
    def __init__(self, store, personal, password, engine, reports=None):
        self.store, self.personal, self.password, self.engine = store, personal, password, engine
        self.reports = reports
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.report_wake = threading.Event()
        self.thread = None
        self.report_thread = None

    def _wake_all(self):
        self.wake.set()
        self.report_wake.set()

    def _recover_reviews(self, conn):
        # Older releases could commit the base version and crash before enqueuing its follow-up.
        orphaned = conn.execute("""SELECT a.activity_id,a.status,e.scoring_run_id,r.run_mode,r.granularity,
                r.baseline_json,r.frozen_config_json,t.task_id,t.cursor_json,t.params_json
            FROM activities a JOIN activity_evaluations e ON a.activity_id=e.activity_id AND e.is_current=1
            JOIN scoring_runs r USING(scoring_run_id) LEFT JOIN background_tasks t USING(scoring_run_id)
            WHERE a.status IN ('ai_evaluating','ai_failed') AND NOT EXISTS (
                SELECT 1 FROM background_tasks owner,json_each(owner.params_json,'$.base_run_ids') b
                WHERE owner.task_type='ai_refine' AND owner.status IN ('queued','running','paused','interrupted')
                  AND b.key=a.activity_id AND b.value=e.scoring_run_id)
            ORDER BY a.start_time_local,a.start_time_utc,a.activity_id""").fetchall()
        groups = {}
        for row in orphaned:
            base = row["scoring_run_id"]
            cfg = json.loads(row["frozen_config_json"])
            target = cfg.get("async_ai_target")
            if not target or row["status"] == "ai_failed":
                conn.execute(
                    "UPDATE activities SET status='review_missing' WHERE activity_id=?", (row["activity_id"],)
                )
                continue
            params = groups.setdefault(
                base,
                {
                    **target,
                    "activity_ids": [],
                    "base_run_ids": {},
                    "parent_task_id": row["task_id"],
                    "source_mode": row["run_mode"],
                    "base_baseline_run_id": base if row["baseline_json"] else None,
                    "granularity": row["granularity"],
                    "window_size": cfg.get("window_size", 5),
                    "silent": json.loads(row["cursor_json"] or "{}").get("silent", []),
                },
            )
            params["activity_ids"].append(row["activity_id"])
            params["base_run_ids"][row["activity_id"]] = base
        for params in groups.values():
            self.insert(conn, "ai_refine", params, uuid4().hex)
        # These paused jobs exhausted the old provider retry loop; finalise them without
        # granting another automatic round. Explicit user pauses remain intact.
        legacy = conn.execute("""SELECT t.task_id,t.params_json,r.granularity,r.frozen_activity_ids_json
            FROM background_tasks t JOIN scoring_runs r USING(scoring_run_id)
            WHERE t.task_type='ai_refine' AND t.status='paused' AND t.current_message LIKE 'AI 评价未通过%'""").fetchall()
        for task in legacy:
            params = json.loads(task["params_json"])
            bases = params.get("base_run_ids", {})
            remaining = [
                aid
                for aid in json.loads(task["frozen_activity_ids_json"])
                if conn.execute(
                    "SELECT 1 FROM activity_evaluations WHERE activity_id=? AND scoring_run_id=? AND is_current=1",
                    (aid, bases.get(aid)),
                ).fetchone()
            ]
            size = params.get("window_size", 5) if task["granularity"] == "window_batch" else 1
            params["legacy_exhausted_ids"] = remaining[:size]
            conn.execute(
                "UPDATE background_tasks SET params_json=? WHERE task_id=?", (dump(params), task["task_id"])
            )
            self.transition(conn, task["task_id"], "queued", "恢复已耗尽重试的旧评分任务")

    def start(self):
        self.stopping.clear()
        with self.store.write() as conn:
            for row in conn.execute("SELECT task_id FROM background_tasks WHERE status='running'").fetchall():
                self.transition(conn, row[0], "interrupted", "服务上次中断，可从断点恢复")
            conn.execute("""UPDATE background_tasks SET status='queued',pause_requested=0
                            WHERE status='interrupted' AND (task_type='ai_refine' OR (
                                task_type NOT IN ('weekly_report','monthly_report','retry_report') AND scoring_run_id IN
                                (SELECT scoring_run_id FROM scoring_runs WHERE status='published')))""")
            self._recover_reviews(conn)
        self.thread = threading.Thread(target=self.worker, daemon=True, name="chasqui-worker")
        self.thread.start()
        self.report_thread = threading.Thread(target=self.report_worker, daemon=True, name="chasqui-reports")
        self.report_thread.start()

    def stop(self):
        self.stopping.set()
        self._wake_all()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=10)
        if self.report_thread and self.report_thread.is_alive():
            self.report_thread.join(timeout=10)

    def submit(self, kind, params=None, task_id=None):
        identity = task_id or uuid4().hex
        with self.store.write() as conn:
            result = self.insert(conn, kind, params or {}, identity)
        if kind in REPORT_TASKS:
            self.report_wake.set()
        else:
            self.wake.set()
        return result

    @staticmethod
    def insert(conn, kind, params, identity):
        if kind in {"incremental", "full_sync"}:
            active = conn.execute(
                """SELECT task_id FROM background_tasks WHERE task_type=?
                AND coalesce(json_extract(params_json, '$.new_only'), 0)=?
                AND status IN ('queued','running','paused','interrupted') ORDER BY rowid LIMIT 1""",
                (kind, bool(params.get("new_only"))),
            ).fetchone()
            if active:
                return {"task_id": active[0], "joined": True}
        conn.execute(
            """INSERT INTO background_tasks(task_id,task_type,status,current_stage,current_message,
            params_json,created_at) VALUES(?,?,'queued','queued','等待执行',?,?)""",
            (identity, kind, dump(params), now()),
        )
        emit(conn, identity, "stage", {"stage": "queued", "message": "等待执行"})
        return {"task_id": identity, "joined": False}

    @staticmethod
    def transition(conn, identity, state, message):
        finished = now() if state in {"completed", "cancelled", "failed"} else None
        conn.execute(
            """UPDATE background_tasks SET status=?,current_message=?,pause_requested=0,finished_at=?
            WHERE task_id=?""",
            (state, message, finished, identity),
        )
        emit(conn, identity, "done" if state in TERMINAL else "stage", {"status": state, "message": message})

    def control(self, identity, action):
        with self.store.write() as conn:
            task = conn.execute("SELECT * FROM background_tasks WHERE task_id=?", (identity,)).fetchone()
            if not task:
                raise PublicError("任务不存在", 404)
            state = task["status"]
            if action == "pause" and state == "running":
                conn.execute("UPDATE background_tasks SET pause_requested=1 WHERE task_id=?", (identity,))
            elif action == "pause" and state == "queued":
                self.transition(conn, identity, "paused", "用户暂停")
            elif action == "resume" and state in {"paused", "interrupted", "failed"}:
                self.transition(conn, identity, "queued", "已请求续跑")
            elif action == "cancel" and state in {"queued", "paused", "interrupted", "failed"}:
                self.transition(conn, identity, "cancelled", "已取消；原始数据与已发布评分不变")
                if task["scoring_run_id"]:
                    conn.execute(
                        "UPDATE scoring_runs SET status='cancelled' WHERE scoring_run_id=? AND status!='published'",
                        (task["scoring_run_id"],),
                    )
                if task["task_type"] == "ai_refine":
                    self._restore_ai_status(conn, json.loads(task["params_json"]), "review_missing")
            else:
                raise PublicError("当前任务状态不接受此操作", 409)
        if action == "cancel" and task["task_type"] == "zip":
            (self.store.files.root / "uploads_tmp" / f"{identity}.zip").unlink(missing_ok=True)
        self._wake_all()
        return {"task_id": identity}

    @staticmethod
    def _restore_ai_status(conn, params, status, *, excluding=""):
        if params.get("source_mode") == "manual_review":
            status = params.get("restore_status", status)
        for aid, base in (params.get("base_run_ids") or {}).items():
            conn.execute(
                """UPDATE activities SET status=? WHERE activity_id=? AND status='ai_evaluating'
                AND EXISTS (SELECT 1 FROM activity_evaluations WHERE activity_id=? AND scoring_run_id=? AND is_current=1)
                AND NOT EXISTS (SELECT 1 FROM background_tasks t, json_each(t.params_json,'$.base_run_ids') b
                    WHERE t.task_id!=? AND t.task_type='ai_refine' AND t.status IN ('queued','running','paused','interrupted')
                      AND b.key=? AND b.value=?)""",
                (status, aid, aid, base, excluding, aid, base),
            )

    def retry_review(self, identity):
        ai = self.store.settings("ai")
        if effective_scoring_mode(ai) == "local_only":
            raise PublicError("补评语需要先启用 AI 协同模式", 409)
        with self.store.write() as conn:
            row = conn.execute(
                """SELECT a.status,e.scoring_run_id,s.run_mode FROM activities a
                LEFT JOIN activity_evaluations e ON e.activity_id=a.activity_id AND e.is_current=1
                LEFT JOIN scoring_runs s USING(scoring_run_id) WHERE a.activity_id=?""",
                (identity,),
            ).fetchone()
            if not row or row["status"] in {"ignored_short", "conflict", "error"} or not row["scoring_run_id"]:
                raise PublicError("该活动没有可补评语的已发布评分", 409)
            base = row["scoring_run_id"]
            existing = conn.execute(
                """SELECT t.task_id FROM background_tasks t,json_each(t.params_json,'$.base_run_ids') b
                WHERE t.task_type='ai_refine' AND t.status IN ('queued','running')
                  AND b.key=? AND b.value=? LIMIT 1""",
                (identity, base),
            ).fetchone()
            if existing:
                return {"task_id": existing[0], "joined": True}
            parent = conn.execute(
                "SELECT cursor_json,params_json FROM background_tasks WHERE scoring_run_id=?", (base,)
            ).fetchone()
            previous = json.loads(parent["params_json"]) if parent else {}
            cursor = json.loads(parent["cursor_json"]) if parent else {}
            silent = cursor.get("silent", previous.get("silent", []))
            origin = previous.get("source_mode", row["run_mode"])
            notification_base = previous.get("notification_base") or previous.get("base_run_ids", {}).get(
                identity, base
            )
            params = {
                "activity_ids": [identity],
                "base_run_ids": {identity: base},
                "provider": ai["active"],
                "collaboration_mode": "algo_score_ai_review",
                "source_mode": "manual_review",
                "silent": silent,
                "notify_single": origin in {"incremental", "retry_pending"}
                or previous.get("notify_single", False),
                "notification_base": notification_base,
                "restore_status": "ready" if row["status"] == "ready" else "review_missing",
            }
            result = self.insert(conn, "ai_refine", params, uuid4().hex)
            conn.execute("UPDATE activities SET status='ai_evaluating' WHERE activity_id=?", (identity,))
        self.wake.set()
        return result

    def _claim_task(self, *, report=False, ai_only=False):
        # The updater takes the exclusive lock before its idle check and holds it through
        # restart. A worker either commits its running status first or leaves the job queued.
        with (self.store.files.root / ".deploy.lock").open("a") as gate:
            try:
                fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            with self.store.write() as conn:
                if report:
                    row = conn.execute("""SELECT * FROM background_tasks
                        WHERE task_type IN ('weekly_report','monthly_report','retry_report') AND status='queued'
                        ORDER BY rowid LIMIT 1""").fetchone()
                else:
                    # A refinement inherits its parent's place, ahead of later syncs and replays.
                    row = conn.execute("""SELECT t.* FROM background_tasks t
                        LEFT JOIN background_tasks parent ON parent.task_id=json_extract(t.params_json,'$.parent_task_id')
                        WHERE t.task_type NOT IN ('weekly_report','monthly_report','retry_report')
                          AND t.status IN ('queued','paused','interrupted') AND (?=0 OR t.task_type='ai_refine')
                        ORDER BY coalesce(parent.rowid,t.rowid),t.rowid LIMIT 1""", (ai_only,)).fetchone()
                if not row or row["status"] != "queued":
                    return None
                self.transition(conn, row["task_id"], "running", "开始生成周期报告" if report else "开始执行")
                conn.execute(
                    "UPDATE background_tasks SET started_at=coalesce(started_at,?) WHERE task_id=?",
                    (now(), row["task_id"]),
                )
                return dict(row)

    def worker(self):
        while not self.stopping.is_set():
            row = self._claim_task()
            if row:
                self._run_row(row)
            else:
                self.wake.wait(1)
                self.wake.clear()

    def drain_ai(self):
        """Run the AI follow-ups in fixture managers which have no worker thread."""
        ran = []
        while row := self._claim_task(ai_only=True):
            self._run_row(row)
            ran.append(row["task_id"])
        return ran

    def report_worker(self):
        """Dedicated report lane so periodic report generation/failures never block Garmin sync."""
        while not self.stopping.is_set():
            row = self._claim_task(report=True)
            if not row:
                self.report_wake.wait(1)
                self.report_wake.clear()
                continue
            self._run_row(row)

    def _run_row(self, row):
        ctx = Context(self, row["task_id"])
        try:
            message = self.execute(ctx, row)
            state = "completed"
        except Paused:
            state, message = (
                ("interrupted", "服务停止，可续跑") if self.stopping.is_set() else ("paused", "用户暂停")
            )
        except NeedsAI as exc:
            state, message = "paused", str(exc)
            with self.store.write() as conn:
                channel = self.store.settings("feishu")["mode"]
                enqueue_card(conn, "ai-alert:" + now()[:10], "ops_alert", channel, {"title": message})
        except PublicError as exc:
            state, message = "failed", str(exc)
        except Exception as exc:
            logging.getLogger(__name__).warning("task failed: %s", type(exc).__name__)
            state, message = "failed", "任务失败：" + type(exc).__name__ + "；可检查文件或配置后续跑"
        with self.store.write() as conn:
            self.transition(conn, ctx.task_id, state, message)
            conn.execute(
                """UPDATE scoring_runs SET status=? WHERE status NOT IN ('published','cancelled')
                AND scoring_run_id=(SELECT scoring_run_id FROM background_tasks WHERE task_id=?)""",
                (state, ctx.task_id),
            )
            if row["task_type"] == "ai_refine" and state == "failed":
                self._restore_ai_status(conn, json.loads(row["params_json"]), "review_missing")
        if state == "completed" and row["task_type"] == "zip":
            (self.store.files.root / "uploads_tmp" / f"{ctx.task_id}.zip").unlink(missing_ok=True)

    def execute(self, ctx, task):
        kind = task["task_type"]
        params = json.loads(task["params_json"])
        if kind == "ai_refine":
            result = self.engine.score(ctx, kind, params["activity_ids"], params)
            if result.get("missing_reviews"):
                return f"评分已定稿，{result['missing_reviews']} 条缺 AI 评语"
            return "评价结束，评分已定稿"
        if kind in REPORT_TASKS:
            if not self.reports:
                raise PublicError("周期报告服务未初始化", 500)
            if kind == "retry_report":
                res = self.reports.retry_interpretation(ctx, params["report_id"], notify=bool(params.get("notify")))
            else:
                rtype = "weekly" if kind == "weekly_report" else "monthly"
                res = self.reports.generate(
                    ctx,
                    rtype,
                    target_date=params.get("target_date"),
                    previous_complete=bool(params.get("previous_complete")),
                    notify=bool(params.get("notify", True)),
                    scheduled=bool(params.get("scheduled")),
                )
            if res.get("status") == "interpretation_failed":
                return "统计快照已保存；文字解读失败，可在周期复盘页单独重试"
            return "周期复盘报告已生成"
        state = {"ids": [], "silent": [], **json.loads(task["cursor_json"])}
        ids = None
        if kind in SYNC_TASKS:
            ranged_zip = kind == "zip" and bool(params.get("start_date") or params.get("end_date"))
            if not state.get("ingested") and not task["scoring_run_id"]:
                if kind == "zip":
                    self.import_zip(ctx, state, params)
                else:
                    self.sync_api(ctx, state, kind, params, task["created_at"])
                if state["ids"]:
                    persist_loads(self.store)
                state["ingested"] = True
                ctx.cursor(state)
            if not state["ids"] and not task["scoring_run_id"]:
                if params.get("reply_to"):
                    with self.store.write() as conn:
                        enqueue_card(
                            conn,
                            "empty:" + ctx.task_id,
                            "reply",
                            "app_bot",
                            {"message_id": params["reply_to"], "text": "已检查完毕，暂无新的跑步记录"},
                        )
                if state.get("bad"):
                    return "导入结束，有无法解析的文件，请查看失败计数"
                return "所选日期范围内没有需评分的新活动" if ranged_zip else "没有需评分的新活动"
            ids = state["ids"] if kind == "incremental" or ranged_zip else None
            params["silent"] = state["silent"]
        elif kind == "single" or (kind == "range_replay" and params.get("activity_id")):
            row = self.store.one("SELECT * FROM activities WHERE activity_id=?", (params["activity_id"],))
            if not row or row["status"] in {"ignored_short", "conflict", "error"}:
                raise PublicError("活动不存在或不能评分")
            if params.get("subtype_override") and not task["scoring_run_id"]:
                summary = json.loads(row["summary_json"])
                summary["subtype"] = params["subtype_override"]
                ingest(
                    self.store,
                    self.store.files.root / row["raw_fit_path"],
                    {},
                    row["source_type"],
                    summary_override=summary,
                )
            if params.get("treadmill_calibration_override") and not task["scoring_run_id"]:
                summary = json.loads(row["summary_json"])
                cal_cfg = params["treadmill_calibration_override"]
                summary["treadmill_calibration"] = cal_cfg
                if cal_cfg.get("mode") == "auto":
                    if summary.get("original_distance_m"):
                        summary["distance_m"] = summary["original_distance_m"]
                else:
                    if "original_distance_m" not in summary and summary.get("distance_m") is not None:
                        summary["original_distance_m"] = summary["distance_m"]
                    if cal_cfg.get("total_distance_m"):
                        summary["distance_m"] = float(cal_cfg["total_distance_m"])
                    elif cal_cfg.get("mode") == "distance_segments" and cal_cfg.get("segments"):
                        summary["distance_m"] = round(
                            sum(float(seg["distance_m"]) for seg in cal_cfg["segments"]), 1
                        )
                ingest(
                    self.store,
                    self.store.files.root / row["raw_fit_path"],
                    {},
                    row["source_type"],
                    summary_override=summary,
                    force=True,
                )
                persist_loads(self.store)
            ids = (
                [row["activity_id"]]
                if kind == "single"
                else [
                    item["activity_id"]
                    for item in self.store.rows(
                        "SELECT activity_id FROM activities WHERE (start_time_local,start_time_utc,activity_id)>=(?,?,?)",
                        (row["start_time_local"], row["start_time_utc"], row["activity_id"]),
                    )
                ]
            )
        elif kind == "range_replay":
            ids = [
                item["activity_id"]
                for item in self.store.rows(
                    "SELECT activity_id FROM activities WHERE start_time_local>=?", (params["start_date"],)
                )
            ]
        elif kind == "retry_pending":
            pending_ids = [
                item["activity_id"]
                for item in self.store.rows("SELECT activity_id FROM activities WHERE status='pending_ai'")
            ]
            if params.get("include_missing_reviews") and effective_scoring_mode(self.store.settings("ai")) != "local_only":
                missing = self.store.rows("""SELECT activity_id FROM activities WHERE status IN ('review_missing','ai_failed')
                    ORDER BY start_time_local,start_time_utc,activity_id""")
                for item in missing:
                    self.retry_review(item["activity_id"])
                if missing and not pending_ids:
                    return f"已排队补写 {len(missing)} 条活动的评语"
            if not pending_ids and not task["scoring_run_id"]:
                return "没有待评分活动"
            ids = pending_ids
        outcome = self.engine.score(ctx, kind, ids, params)
        if outcome and outcome.get("deferred_ai"):
            return "本地算法已完成初版评分，AI 异步评价已启动"
        return "处理完成；结果已发布"

    def collect(self, ctx, state, path, raw, source, parsed=None, summary=None, *, new_only=False):
        def checkpoint_insert(conn, identity):
            # Resuming this task must still score its own new FIT even if the process stopped
            # between its INSERT and the normal end-of-item cursor write.
            checkpoint = {**state, "ids": [*state["ids"], identity], "downloaded": True,
                          "page_index": state.get("page_index", 0) + 1}
            conn.execute("UPDATE background_tasks SET cursor_json=?,checkpoint_activity_id=? WHERE task_id=?",
                         (dump(checkpoint), identity, ctx.task_id))

        identity, status = ingest(self.store, path, raw, source, parsed, summary, new_only=new_only,
                                  on_new_pending=checkpoint_insert if new_only else None)
        if status == "existing":
            state["skipped"] = state.get("skipped", 0) + 1
            return None
        row = self.store.one("SELECT status FROM activities WHERE activity_id=?", (identity,))
        if status == "pending_ai" or (status == "unchanged" and row["status"] == "pending_ai"):
            if identity not in state["ids"]:
                state["ids"].append(identity)
        else:
            state["skipped"] = state.get("skipped", 0) + 1
        return identity

    def import_zip(self, ctx, state, params):
        scratch = self.store.files.root / "uploads_tmp"
        path = scratch / f"{ctx.task_id}.zip"
        start, end = params.get("start_date"), params.get("end_date")
        zone = ZoneInfo(params["timezone"]) if start or end else None
        message = "读取官方导出摘要"
        if zone:
            message += f"；导入范围：{start or '不限'} 至 {end or '不限'}（{zone.key}）"
        ctx.event("import", message)
        with SummaryIndex(path, scratch, ctx.check) as metadata:
            for index, (name, member) in enumerate(entries(path, scratch, "fit")):
                ctx.check()
                if index < state.get("zip_index", 0):
                    continue
                identity = None
                try:
                    parsed = read_fit(member)
                    day = datetime.fromtimestamp(parsed["start"], zone).date().isoformat() if zone else None
                    if (start and day < start) or (end and day > end):
                        state["skipped"] = state.get("skipped", 0) + 1
                    else:
                        raw = metadata.match(name, parsed)
                        identity = self.collect(ctx, state, member, raw, "garmin_zip", parsed)
                except NotRunning:
                    state["skipped"] = state.get("skipped", 0) + 1
                except PublicError:
                    state["bad"] = state.get("bad", 0) + 1
                state["zip_index"] = index + 1
                ctx.cursor(state, identity)
                ctx.event("import", f"已检查 {index + 1} 个 FIT", index + 1)

    def sync_api(self, ctx, state, kind, params, created_at):
        check_gate(self.store)
        keyed = bool(self.store.files.secret("garmin_key"))
        client = self.personal if keyed else self.password
        source = "garmin_personal_api" if keyed else "garmin_password_api"
        sync = self.store.settings("sync")
        new_only = kind == "incremental" and params.get("new_only", False)
        timezone = sync["timezone"]
        if new_only:
            timezone = state.setdefault("window_timezone", timezone)
        zone = ZoneInfo(timezone)
        page_dates = {}
        cutoff = params.get("start_date")
        if new_only:
            window_end = datetime.fromisoformat(created_at).timestamp()
            window_start = window_end - 24 * 3600
            # Garmin's list filters take calendar dates. Enforce the precise instants below.
            page_dates = {
                "start_date": datetime.fromtimestamp(window_start, zone).date().isoformat(),
                "end_date": datetime.fromtimestamp(window_end, zone).date().isoformat(),
            }
        elif kind == "incremental":
            cutoff = (datetime.now(zone).date() - timedelta(days=sync["lookback_days"] - 1)).isoformat()
        while True:
            ctx.check()
            offset = state.get("offset", 0)
            page = state.get("page_items")
            if page is None:
                page = client.page(offset, 50, **page_dates)
                if isinstance(page, list):
                    keep = {
                        "activityId",
                        "activityID",
                        "activityType",
                        "sportType",
                        "activityName",
                        "name",
                        "distance",
                        "duration",
                    }
                    state["page_items"] = [
                        {**{key: val for key, val in item.items() if key in keep}, "startTimeGMT": activity_start(item)}
                        for item in page
                    ]
                    ctx.cursor(state)
                    page = state["page_items"]
            if not isinstance(page, list):
                raise PublicError("活动列表格式不兼容")
            stop = False
            for index, raw in enumerate(page):
                ctx.check()
                if index < state.get("page_index", 0):
                    continue
                stamp = activity_start(raw)
                if cutoff and stamp and datetime.fromtimestamp(stamp, zone).date().isoformat() < cutoff:
                    stop = True
                    break
                if new_only and (stamp is None or not window_start <= stamp <= window_end):
                    state["skipped"] = state.get("skipped", 0) + 1
                    identity = None
                else:
                    identity = self.sync_activity(ctx, state, client, source, raw, sync, new_only=new_only)
                state["page_index"] = index + 1
                ctx.cursor(state, identity)
                ctx.event("sync", f"已检查 {offset + index + 1} 条记录", offset + index + 1)
            if new_only and len(page) == 50:
                # Lists are newest first. Do not page through history if the server returns older days.
                stop = all((stamp := activity_start(item)) is not None and stamp < window_start for item in page)
            if stop or len(page) < 50:
                state.pop("page_items", None)
                break
            state.update(offset=offset + len(page), page_index=0)
            state.pop("page_items", None)
            ctx.cursor(state)
        self.store.put("last_sync", now())

    def sync_activity(self, ctx, state, client, source, raw, sync, *, new_only):
        upstream = garmin_activity_id(raw)
        if not upstream:
            state["skipped"] = state.get("skipped", 0) + 1
            return None
        old = self.store.one(
            "SELECT activity_id,status,api_list_hash,raw_fit_path FROM activities WHERE garmin_activity_id=?",
            (upstream,),
        )
        if old and new_only:
            state["skipped"] = state.get("skipped", 0) + 1
            return None
        list_hash = digest(normalize(raw))
        if old and old["api_list_hash"] == list_hash:
            if old["status"] == "pending_ai" and old["activity_id"] not in state["ids"]:
                state["ids"].append(old["activity_id"])
            state["skipped"] = state.get("skipped", 0) + 1
            return None
        if old:
            raw = {**raw, **client.summary(upstream), "activityId": upstream}
            identity = self.collect(ctx, state, self.store.files.root / old["raw_fit_path"], raw, source)
            if not sync["notify_changed"] and identity not in state["silent"]:
                state["silent"].append(identity)
        else:
            if state.get("downloaded"):
                ctx.sleep(random.uniform(2, 4))
            raw = {**raw, **client.summary(upstream), "activityId": upstream}
            data = client.download(upstream)
            if len(data) > MAX_FIT:
                raise PublicError("下载文件超过限制")
            identity = None
            with tempfile.NamedTemporaryFile(dir=self.store.files.root / "uploads_tmp") as tmp:
                tmp.write(data)
                tmp.flush()
                path = Path(tmp.name)
                try:
                    if zipfile.is_zipfile(path):
                        for _, member in entries(path, path.parent, "fit"):
                            try:
                                identity = self.collect(ctx, state, member, raw, source, new_only=new_only)
                                break
                            except NotRunning:
                                continue
                    else:
                        identity = self.collect(ctx, state, path, raw, source, new_only=new_only)
                except NotRunning:
                    state["skipped"] = state.get("skipped", 0) + 1
            state["downloaded"] = True
        if identity:
            with self.store.write() as conn:
                conn.execute("UPDATE activities SET api_list_hash=? WHERE activity_id=?", (list_hash, identity))
        return identity
