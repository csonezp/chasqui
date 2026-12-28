"""Periodic report lifecycle: stats snapshot first, decoupled AI/local interpretation, revisions, and archive queries."""

import json
import time
from datetime import date
from uuid import uuid4

import httpx
from pydantic import ValidationError

from chasqui.ai.call_log import call_context
from chasqui.ai.schemas import PeriodicReportOutput, scores_for_prompt
from chasqui.config import PublicError, dump, effective_report_provider, now
from chasqui.db.repositories import enqueue_card
from chasqui.reports.aggregator import aggregate_period, resolve_period


class ReportService:
    def __init__(self, store, executor):
        self.store = store
        self.executor = executor

    def generate(
        self,
        ctx,
        report_type: str,
        target_date: str | None = None,
        previous_complete: bool = False,
        notify: bool = True,
        scheduled: bool = False,
    ) -> dict:
        if report_type not in {"weekly", "monthly"}:
            raise PublicError("仅支持生成周报或月报", 422)
        sync_cfg = self.store.settings("sync")
        parsed_date = date.fromisoformat(target_date) if target_date else None
        period = resolve_period(report_type, sync_cfg["timezone"], parsed_date, previous_complete=previous_complete)

        # Idempotent guard for scheduled cron triggers
        if scheduled:
            existing = self.store.one(
                """SELECT report_id FROM periodic_reports
                   WHERE report_type=? AND period_key=? AND status='ready' LIMIT 1""",
                (report_type, period["period_key"]),
            )
            if existing:
                ctx.event("report", f"周期 {period['period_key']} 报告已存在，跳过重复定时生成", 1, 1)
                return {"report_id": existing["report_id"], "skipped": True}

        ctx.event("report", f"聚合 {period['period_key']} 周期客观统计", 0, 2)
        stats = aggregate_period(self.store, period)

        ai = self.store.settings("ai")
        provider_name = effective_report_provider(ai)
        provider_cfg = ai["providers"][provider_name]
        model_name = provider_cfg.get("model") or ""

        # Allocate next revision without overwriting previously published revisions
        report_id = uuid4().hex
        with self.store.write() as conn:
            rev_row = conn.execute(
                "SELECT coalesce(max(revision), 0) AS rev FROM periodic_reports WHERE report_type=? AND period_key=?",
                (report_type, period["period_key"]),
            ).fetchone()
            revision = int(rev_row["rev"]) + 1
            ts = now()
            conn.execute(
                """INSERT INTO periodic_reports(
                    report_id, report_type, period_key, revision, period_start, period_end,
                    is_partial, status, ai_provider, ai_model, headline, summary_metrics_json,
                    content_markdown, structured_json, last_error, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    report_id,
                    report_type,
                    period["period_key"],
                    revision,
                    period["period_start"],
                    period["period_end"],
                    1 if period["is_partial"] else 0,
                    "stats_ready",
                    provider_name,
                    model_name,
                    f"{period['period_key']} 统计已就绪",
                    dump(stats),
                    "",
                    None,
                    None,
                    ts,
                    ts,
                ),
            )

        ctx.event("report", f"统计快照已落盘（第 {revision} 版）", 1, 2)

        # Empty period short-circuit: do NOT call external model
        if stats["run_count"] == 0:
            label = "周报" if report_type == "weekly" else "月报"
            headline = f"{period['period_key']} 休整期{label}（0 次有效跑步）"
            summary = f"本周期（{period['period_start']} 至 {period['period_end']}）暂无有效跑步记录，未调用模型生成解读。"
            markdown = f"# {headline}\n\n{summary}\n\n恢复状态良好时可按计划逐步恢复低强度有氧跑。"
            structured = {
                "headline": headline,
                "summary": summary,
                "highlights": ["本周期无有效跑步记录，处于休整期"],
                "fatigue_and_risk": "无新增跑步负荷。",
                "next_period_focus": ["恢复训练时从 30–40 分钟 Z1–Z2 轻松跑平稳起步。"],
                "markdown_body": markdown,
            }
            with self.store.write() as conn:
                conn.execute(
                    """UPDATE periodic_reports
                       SET status='ready', ai_provider='none', ai_model='', headline=?,
                           content_markdown=?, structured_json=?, updated_at=?
                       WHERE report_id=?""",
                    (headline, markdown, dump(structured), now(), report_id),
                )
            ctx.event("report", "空周期报告已保存（跳过模型调用）", 2, 2)
            return {"report_id": report_id, "status": "ready"}

        return self._interpret(ctx, report_id, stats, ai, provider_name, notify=notify)

    def retry_interpretation(self, ctx, report_id: str, notify: bool = False) -> dict:
        row = self.store.one("SELECT * FROM periodic_reports WHERE report_id=?", (report_id,))
        if not row:
            raise PublicError("周期报告不存在", 404)
        stats = json.loads(row["summary_metrics_json"])
        ai = self.store.settings("ai")
        # Strictly preserve locked provider from the report row (do not silently switch!)
        provider_name = (
            row["ai_provider"]
            if row["ai_provider"] in ai["providers"]
            else effective_report_provider(ai)
        )
        return self._interpret(ctx, report_id, stats, ai, provider_name, notify=notify)

    def _interpret(self, ctx, report_id: str, stats: dict, ai: dict, provider_name: str, notify: bool) -> dict:
        provider_cfg = ai["providers"][provider_name]
        model_name = provider_cfg.get("model") or ""
        report_data = dict(stats)
        key_runs = stats.get("key_runs", [])
        activity_ids = report_data.pop("activity_ids", [run["activity_id"] for run in key_runs])
        report_data["key_runs"] = [{k: v for k, v in run.items() if k != "headline"} for run in key_runs]
        for key in ("ability_start", "ability_end"):
            report_data[key] = scores_for_prompt(stats.get(key))
        context = call_context(stats["report_type"] + "_report", task_id=ctx.task_id,
                               report_id=report_id, activity_ids=activity_ids)
        payload = {
            "coach": ai["coach"],
            "instructions": ai["prompt"],
            "data": {
                "task": "周期训练复盘报告",
                **report_data,
            },
        }
        started = time.monotonic()
        try:
            result = self.executor.call(provider_name, provider_cfg, dump(payload), PeriodicReportOutput,
                                        context=context)
            self.store.files.ai_audit(provider_name, "valid", time.monotonic() - started, 1, context=context)
        except (PublicError, ValidationError, httpx.HTTPError, ValueError, OSError, RuntimeError) as exc:
            self.store.files.ai_audit(provider_name, "provider_error", time.monotonic() - started, 1,
                                      context=context, detail=type(exc).__name__)
            err_msg = str(exc) if isinstance(exc, PublicError) else f"解读生成失败：{type(exc).__name__}"
            with self.store.write() as conn:
                conn.execute(
                    """UPDATE periodic_reports
                       SET status='interpretation_failed', last_error=?, updated_at=?
                       WHERE report_id=?""",
                    (err_msg, now(), report_id),
                )
            ctx.event("report", f"解读生成失败（统计已保留可读）：{err_msg}", 2, 2)
            return {"report_id": report_id, "status": "interpretation_failed", "error": err_msg}

        data = result.model_dump()
        with self.store.write() as conn:
            conn.execute(
                """UPDATE periodic_reports
                   SET status='ready', ai_provider=?, ai_model=?, headline=?,
                       content_markdown=?, structured_json=?, last_error=NULL, updated_at=?
                   WHERE report_id=?""",
                (
                    provider_name,
                    model_name,
                    data["headline"],
                    data["markdown_body"],
                    dump(data),
                    now(),
                    report_id,
                ),
            )
            if notify:
                channel = self.store.settings("feishu")["mode"]
                row = conn.execute("SELECT revision FROM periodic_reports WHERE report_id=?", (report_id,)).fetchone()
                rev = row["revision"] if row else 1
                enqueue_card(
                    conn,
                    f"report:{stats['report_type']}:{stats['period_key']}:r{rev}",
                    "periodic_report",
                    channel,
                    {
                        "report_id": report_id,
                        "report_type": stats["report_type"],
                        "period_key": stats["period_key"],
                        "title": data["headline"],
                        "stats": stats,
                        "report": data,
                    },
                )
        ctx.event("report", "周期复盘解读已生成并发布", 2, 2)
        return {"report_id": report_id, "status": "ready"}


def list_reports(store, report_type: str = "") -> list[dict]:
    items = []
    if report_type in {"", "weekly", "monthly"}:
        rows = store.rows(
            """SELECT report_id, report_type, period_key, revision, period_start, period_end,
                      is_partial, status, ai_provider, ai_model, headline, summary_metrics_json,
                      last_error, created_at, updated_at
               FROM periodic_reports
               WHERE (?='' OR report_type=?)
               ORDER BY period_start DESC, revision DESC, created_at DESC
               LIMIT 100""",
            (report_type, report_type),
        )
        for r in rows:
            stats = json.loads(r.pop("summary_metrics_json"))
            items.append(
                {
                    **r,
                    "is_partial": bool(r["is_partial"]),
                    "total_distance_km": stats.get("total_distance_km"),
                    "total_elevation_gain_m": stats.get("total_elevation_gain_m"),
                    "run_count": stats.get("run_count"),
                    "hr_coverage_ratio": stats.get("hr_coverage_ratio"),
                }
            )

    if report_type in {"", "baseline"}:
        base_rows = store.rows(
            """SELECT scoring_run_id, frozen_config_json, published_at, baseline_json
               FROM scoring_runs
               WHERE status='published' AND baseline_json IS NOT NULL
               ORDER BY rowid DESC LIMIT 20"""
        )
        for br in base_rows:
            base = json.loads(br["baseline_json"])
            cfg = json.loads(br["frozen_config_json"])
            pub = br["published_at"] or ""
            items.append(
                {
                    "report_id": f"baseline:{br['scoring_run_id']}",
                    "report_type": "baseline",
                    "period_key": "初始化基线",
                    "revision": 1,
                    "period_start": pub[:10],
                    "period_end": pub[:10],
                    "is_partial": False,
                    "status": "ready",
                    "ai_provider": cfg.get("provider", ""),
                    "ai_model": (cfg.get("provider_config") or {}).get("model", ""),
                    "headline": base.get("headline", "历史初始化基线报告"),
                    "last_error": None,
                    "created_at": pub,
                    "updated_at": pub,
                }
            )

    items.sort(key=lambda item: (item.get("created_at") or ""), reverse=True)
    return items


def get_report(store, report_id: str) -> dict:
    if report_id.startswith("baseline:"):
        run_id = report_id.split(":", 1)[1]
        row = store.one(
            """SELECT scoring_run_id, frozen_config_json, published_at, baseline_json
               FROM scoring_runs WHERE scoring_run_id=? AND status='published' AND baseline_json IS NOT NULL""",
            (run_id,),
        )
        if not row:
            raise PublicError("基线报告不存在", 404)
        base = json.loads(row["baseline_json"])
        cfg = json.loads(row["frozen_config_json"])
        recs = base.get("recommendations") or []
        md = f"# {base.get('headline', '初始化基线报告')}\n\n{base.get('summary', '')}"
        if recs:
            md += "\n\n## 训练建议\n\n" + "\n".join(f"- {item}" for item in recs)
        return {
            "report_id": report_id,
            "report_type": "baseline",
            "period_key": "初始化基线",
            "revision": 1,
            "period_start": (row["published_at"] or "")[:10],
            "period_end": (row["published_at"] or "")[:10],
            "is_partial": False,
            "status": "ready",
            "ai_provider": cfg.get("provider", ""),
            "ai_model": (cfg.get("provider_config") or {}).get("model", ""),
            "headline": base.get("headline", ""),
            "summary_metrics": None,
            "content_markdown": md,
            "structured": base,
            "last_error": None,
            "created_at": row["published_at"],
            "updated_at": row["published_at"],
            "revisions": [],
        }

    row = store.one("SELECT * FROM periodic_reports WHERE report_id=?", (report_id,))
    if not row:
        raise PublicError("周期报告不存在", 404)
    revs = store.rows(
        """SELECT report_id, revision, status, ai_provider, ai_model, created_at
           FROM periodic_reports
           WHERE report_type=? AND period_key=?
           ORDER BY revision DESC""",
        (row["report_type"], row["period_key"]),
    )
    return {
        "report_id": row["report_id"],
        "report_type": row["report_type"],
        "period_key": row["period_key"],
        "revision": row["revision"],
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "is_partial": bool(row["is_partial"]),
        "status": row["status"],
        "ai_provider": row["ai_provider"],
        "ai_model": row["ai_model"],
        "headline": row["headline"],
        "summary_metrics": json.loads(row["summary_metrics_json"]),
        "content_markdown": row["content_markdown"],
        "structured": json.loads(row["structured_json"]) if row["structured_json"] else None,
        "last_error": row["last_error"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "revisions": revs,
    }
