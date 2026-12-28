from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from chasqui.config import PublicError
from chasqui.garmin.personal_api import check_gate


class Scheduler:
    def __init__(self, store, manager):
        self.store, self.manager = store, manager
        self.clock = AsyncIOScheduler()

    def reload(self):
        sync = self.store.settings("sync")
        feishu = self.store.settings("feishu")
        tz = ZoneInfo(sync["timezone"])
        self.clock.add_job(
            self.tick,
            "interval",
            minutes=sync["interval_minutes"],
            id="sync",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        self.clock.add_job(
            self.compensate, "interval", minutes=30, id="ai-retry", replace_existing=True, max_instances=1
        )

        if feishu.get("weekly_report_enabled"):
            h, m = map(int, feishu.get("weekly_report_time", "21:00").split(":"))
            self.clock.add_job(
                self.weekly_report,
                CronTrigger(day_of_week=feishu.get("weekly_report_day", "sun"), hour=h, minute=m, timezone=tz),
                id="weekly-report",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        elif self.clock.get_job("weekly-report"):
            self.clock.remove_job("weekly-report")

        if feishu.get("monthly_report_enabled"):
            h, m = map(int, feishu.get("monthly_report_time", "09:00").split(":"))
            self.clock.add_job(
                self.monthly_report,
                CronTrigger(day=feishu.get("monthly_report_day", 1), hour=h, minute=m, timezone=tz),
                id="monthly-report",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        elif self.clock.get_job("monthly-report"):
            self.clock.remove_job("monthly-report")

    def tick(self):
        sync = self.store.settings("sync")
        if not sync["enabled"]:
            return
        minute = datetime.now(ZoneInfo(sync["timezone"])).strftime("%H:%M")
        start, end = sync["quiet_start"], sync["quiet_end"]
        if start <= minute < end if start <= end else minute >= start or minute < end:
            return
        try:
            check_gate(self.store)
        except PublicError:
            return
        if self.store.files.secret("garmin_key") or self.manager.password.directory.is_dir():
            self.manager.submit("incremental", {"new_only": True})

    def weekly_report(self):
        self.manager.submit("weekly_report", {"scheduled": True, "notify": True})

    def monthly_report(self):
        self.manager.submit("monthly_report", {"scheduled": True, "previous_complete": True, "notify": True})

    def compensate(self):
        first = self.store.one("""SELECT task_id,status,current_message FROM background_tasks
            WHERE task_type NOT IN ('weekly_report','monthly_report','retry_report','ai_refine')
              AND status IN ('paused','queued','running','interrupted') ORDER BY rowid LIMIT 1""")
        if first:
            if first["status"] == "paused" and first["current_message"].startswith("评分未通过"):
                self.manager.control(first["task_id"], "resume")
            return
        paused_ai = self.store.one("""SELECT task_id,current_message FROM background_tasks
            WHERE task_type='ai_refine' AND status='paused'
              AND (current_message LIKE 'AI 评价未通过%' OR current_message LIKE '评分未通过%')
            ORDER BY rowid LIMIT 1""")
        if paused_ai:
            self.manager.control(paused_ai["task_id"], "resume")
            return
        active_ai = self.store.one(
            "SELECT 1 FROM background_tasks WHERE task_type='ai_refine' AND status IN ('queued','running') LIMIT 1"
        )
        if active_ai:
            return
        if self.store.one("SELECT 1 FROM activities WHERE status IN ('pending_ai','ai_failed') LIMIT 1"):
            self.manager.submit("retry_pending")
