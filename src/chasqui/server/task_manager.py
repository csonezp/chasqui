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

from chasqui.config import PublicError, dump, now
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
        self.stopping, self.wake = threading.Event(), threading.Event()
        self.thread = None
        self.report_thread = None

    def start(self):
        with self.store.write() as conn:
            for row in conn.execute("SELECT task_id FROM background_tasks WHERE status='running'").fetchall():
                self.transition(conn, row[0], "interrupted", "服务上次中断，可从断点恢复")
        self.thread = threading.Thread(target=self.worker, daemon=True, name="chasqui-worker")
        self.thread.start()
        self.report_thread = threading.Thread(target=self.report_worker, daemon=True, name="chasqui-reports")
        self.report_thread.start()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread:
            self.thread.join()
        if self.report_thread:
            self.report_thread.join()

    def submit(self, kind, params=None, task_id=None):
        identity = task_id or uuid4().hex
        with self.store.write() as conn:
            result = self.insert(conn, kind, params or {}, identity)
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
            else:
                raise PublicError("当前任务状态不接受此操作", 409)
        if action == "cancel" and task["task_type"] == "zip":
            (self.store.files.root / "uploads_tmp" / f"{identity}.zip").unlink(missing_ok=True)
        self.wake.set()
        return {"task_id": identity}

    def worker(self):
        while not self.stopping.is_set():
            with self.store.write() as conn:
                row = conn.execute("""SELECT * FROM background_tasks
                    WHERE task_type NOT IN ('weekly_report','monthly_report','retry_report')
                      AND status IN ('queued','paused','interrupted')
                    ORDER BY rowid LIMIT 1""").fetchone()
                if row and row["status"] == "queued":
                    self.transition(conn, row["task_id"], "running", "开始执行")
                    conn.execute(
                        "UPDATE background_tasks SET started_at=coalesce(started_at,?) WHERE task_id=?",
                        (now(), row["task_id"]),
                    )
                else:
                    row = None
            if not row:
                self.wake.wait(1)
                self.wake.clear()
                continue
            self._run_row(dict(row))

    def report_worker(self):
        """Dedicated report lane so periodic report generation/failures never block Garmin sync."""
        while not self.stopping.is_set():
            with self.store.write() as conn:
                row = conn.execute("""SELECT * FROM background_tasks
                    WHERE task_type IN ('weekly_report','monthly_report','retry_report')
                      AND status='queued'
                    ORDER BY rowid LIMIT 1""").fetchone()
                if row:
                    self.transition(conn, row["task_id"], "running", "开始生成周期报告")
                    conn.execute(
                        "UPDATE background_tasks SET started_at=coalesce(started_at,?) WHERE task_id=?",
                        (now(), row["task_id"]),
                    )
            if not row:
                self.wake.wait(1)
                continue
            self._run_row(dict(row))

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
        if state == "completed" and row["task_type"] == "zip":
            (self.store.files.root / "uploads_tmp" / f"{ctx.task_id}.zip").unlink(missing_ok=True)

    def execute(self, ctx, task):
        kind = task["task_type"]
        params = json.loads(task["params_json"])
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
            ids = [
                item["activity_id"]
                for item in self.store.rows("SELECT activity_id FROM activities WHERE status='pending_ai'")
            ]
        self.engine.score(ctx, kind, ids, params)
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
