import asyncio
import json
import re
import threading
import time
from uuid import uuid4

from chasqui.config import PublicError, dump, now
from chasqui.db.repositories import enqueue_card
from chasqui.garmin.personal_api import check_gate
from chasqui.server.analytics import resolve_discipline_profile


class Listener:
    def __init__(self, store, manager):
        self.store, self.manager = store, manager
        self.stop_event, self.changed = threading.Event(), threading.Event()
        self.loop = self.client = None
        self.state = "disabled"

    def receive(self, open_id, message_id, event_id, text):
        if self.stop_event.is_set():
            return
        config = self.store.settings("feishu")
        if (
            not message_id
            or not open_id
            or not config["ws_enabled"]
            or config["mode"] != "app_bot"
            or open_id not in config["allowlist"]
        ):
            return
        command = re.sub(r"@_user_\d+", "", text).strip().lower()
        if command not in {"同步", "sync", "拉取最新", "状态", "status", "周报", "weekly", "帮助", "help"}:
            return
        with self.store.write() as conn:
            if not conn.execute(
                "INSERT OR IGNORE INTO feishu_event_dedup VALUES(?,?,?)", (message_id, event_id, now())
            ).rowcount:
                return
            reply = "可用指令：同步 / sync / 拉取最新；状态 / status；周报 / weekly；帮助 / help。"
            if command in {"状态", "status"}:
                reply = self._format_status(conn)
            elif command in {"周报", "weekly"}:
                elapsed = time.time() - self.store.get("feishu_last_report", 0)
                if elapsed < config["cooldown_s"]:
                    reply = f"周报指令冷却中，请在 {int(config['cooldown_s'] - elapsed) + 1} 秒后再试。"
                else:
                    self.manager.insert(conn, "weekly_report", {"notify": True}, uuid4().hex)
                    conn.execute(
                        """INSERT OR REPLACE INTO app_settings(key,value_json,updated_at)
                         VALUES('feishu_last_report',?,?)""",
                        (dump(time.time()), now()),
                    )
                    reply = "收到，正在生成本周训练复盘，完成后将推送周报卡片…"
            elif command not in {"帮助", "help"}:
                active = conn.execute(
                    """SELECT 1 FROM background_tasks
                       WHERE task_type NOT IN ('weekly_report','monthly_report','retry_report','ai_refine')
                         AND status IN ('running','queued','paused','interrupted') LIMIT 1"""
                ).fetchone()
                elapsed = time.time() - self.store.get("feishu_last_sync", 0)
                try:
                    check_gate(self.store)
                    if not (
                        self.store.files.secret("garmin_key")
                        or (self.manager.password and self.manager.password.directory.is_dir())
                    ):
                        reply = "请先在网页同步中心完成佳明授权。"
                    elif active:
                        reply = "同步或重评任务正在进行中，请稍候。"
                    elif elapsed < config["cooldown_s"]:
                        reply = f"请在 {int(config['cooldown_s'] - elapsed) + 1} 秒后再试。"
                    else:
                        self.manager.insert(conn, "incremental", {"reply_to": message_id, "new_only": True}, uuid4().hex)
                        conn.execute(
                            """INSERT OR REPLACE INTO app_settings(key,value_json,updated_at)
                             VALUES('feishu_last_sync',?,?)""",
                            (dump(time.time()), now()),
                        )
                        reply = "收到，正在检查佳明最新跑步记录…"
                except PublicError as exc:
                    reply = str(exc)
            enqueue_card(
                conn, "reply:" + message_id, "reply", "app_bot", {"message_id": message_id, "text": reply}
            )
        self.manager._wake_all()

    def _format_status(self, conn) -> str:
        snap = conn.execute(
            """SELECT s.snapshot_json FROM ability_snapshots s
               JOIN activities a USING(activity_id)
               WHERE s.is_current=1 AND a.status NOT IN ('ignored_short','conflict','error')
               ORDER BY a.start_time_local DESC, a.start_time_utc DESC, a.activity_id DESC LIMIT 1"""
        ).fetchone()
        recent = conn.execute(
            """SELECT a.title, a.start_time_local, a.calibrated_distance_m, a.moving_duration_s,
                      e.single_ability_score, e.single_quality_score
               FROM activities a
               LEFT JOIN activity_evaluations e ON e.activity_id=a.activity_id AND e.is_current=1
               WHERE a.status NOT IN ('ignored_short','conflict','error')
               ORDER BY a.start_time_local DESC, a.start_time_utc DESC, a.activity_id DESC LIMIT 1"""
        ).fetchone()
        gate = self.store.get("garmin_gate", {})
        if gate.get("until", 0) > time.time():
            auth_desc = "限流冷却中"
        elif gate.get("invalid"):
            auth_desc = "授权失效需更新"
        elif self.store.files.secret("garmin_key"):
            auth_desc = "Personal API Key 正常"
        elif self.manager.password and self.manager.password.directory.is_dir():
            auth_desc = "账密会话有效"
        else:
            auth_desc = "未授权"

        counts = conn.execute(
            """SELECT COALESCE(SUM(CASE WHEN run_subtype='trail_run' THEN 1 ELSE 0 END), 0) AS trail_n,
                      COALESCE(SUM(CASE WHEN run_subtype!='trail_run' THEN 1 ELSE 0 END), 0) AS road_n
               FROM activities
               WHERE status NOT IN ('ignored_short','conflict','error')"""
        ).fetchone()
        profile = resolve_discipline_profile(counts["road_n"] if counts else 0, counts["trail_n"] if counts else 0)

        lines = ["【Chasqui 当前状态】"]
        if snap:
            ov = json.loads(snap["snapshot_json"])
            parts = []
            if profile != "trail_only":
                parts.append(f"路跑综合分：{ov['road_ability_score']:.1f}（{ov['road_delta']:+.1f}）")
            if profile != "road_only":
                parts.append(f"越野综合分：{ov['trail_ability_score']:.1f}（{ov['trail_delta']:+.1f}）")
            lines.append("｜".join(parts))
        else:
            lines.append("能力总分：暂未建立（请先同步或导入历史记录）")
        if recent:
            dist_km = (recent["calibrated_distance_m"] or 0) / 1000.0
            pace_s = (recent["moving_duration_s"] * 1000 / recent["calibrated_distance_m"]) if recent["calibrated_distance_m"] else 0
            pace_txt = f"{round(pace_s) // 60}:{round(pace_s) % 60:02d}/km" if pace_s > 0 else "—"
            score_txt = (
                f"能力 {recent['single_ability_score']:.1f} / 执行 {recent['single_quality_score']:.1f}"
                if recent["single_ability_score"] is not None
                else "待评分"
            )
            lines.append(
                f"最近跑步：{recent['start_time_local'][:10]} {recent['title']} · {dist_km:.2f} km · {pace_txt}（{score_txt}）"
            )
        last_sync = self.store.get("last_sync") or "尚未同步"
        lines.append(f"上次同步：{str(last_sync)[:19].replace('T', ' ')}｜佳明通道：{auth_desc}")
        return "\n".join(lines)

    def reload(self):
        self.changed.set()
        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)

    def start(self):
        self.stop_event.clear()
        self.changed.clear()
        self.thread = threading.Thread(target=self.run, daemon=True, name="chasqui-feishu-ws")
        self.thread.start()

    def run(self):
        delay = 1
        while not self.stop_event.is_set():
            self.changed.clear()
            config = self.store.settings("feishu")
            if not (
                config["mode"] == "app_bot"
                and config["ws_enabled"]
                and config["app_id"]
                and config["app_secret"]
            ):
                self.state = "disabled"
                self.changed.wait(10)
                continue
            self.state = "connecting"
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.loop = loop
            try:
                import lark_oapi as lark
                from lark_oapi.ws import client as ws_module

                ws_module.loop = loop

                def handle(data):
                    message = data.event.message
                    if message.message_type == "text" and message.chat_type == "p2p":
                        self.receive(
                            data.event.sender.sender_id.open_id,
                            message.message_id,
                            data.header.event_id,
                            json.loads(message.content).get("text", ""),
                        )

                handler = (
                    lark.EventDispatcherHandler.builder("", "")
                    .register_p2_im_message_receive_v1(handle)
                    .build()
                )
                self.client = lark.ws.Client(
                    config["app_id"],
                    self.store.files.secret(config["app_secret"]),
                    event_handler=handler,
                    log_level=lark.LogLevel.ERROR,
                )
                self.client.start()
            except Exception:
                self.state = "reconnecting"
            finally:
                if self.client:
                    self.client._auto_reconnect = False
                for pending in asyncio.all_tasks(loop):
                    pending.cancel()
                if asyncio.all_tasks(loop):
                    loop.run_until_complete(asyncio.gather(*asyncio.all_tasks(loop), return_exceptions=True))
                if self.client:
                    loop.run_until_complete(self.client._disconnect())
                self.client = self.loop = None
                loop.close()
            if not self.stop_event.is_set():
                self.changed.wait(delay)
                delay = 1 if self.changed.is_set() else min(60, delay * 2)

    def status(self):
        return "online" if self.client and self.client._conn is not None else self.state

    def stop(self):
        self.stop_event.set()
        self.reload()
        if hasattr(self, "thread"):
            self.thread.join(timeout=2)
