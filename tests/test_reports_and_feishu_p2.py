import json
from datetime import UTC, datetime

import httpx
from conftest import START, make_fit, seed

from chasqui.ai.providers import Executor
from chasqui.ai.schemas import PeriodicReportOutput
from chasqui.config import PublicError
from chasqui.feishu.cards import make_card
from chasqui.feishu.ws_listener import Listener
from chasqui.garmin.dedup import ingest
from chasqui.reports.aggregator import aggregate_period, resolve_period
from chasqui.reports.generator import ReportService, get_report, list_reports
from chasqui.server.task_manager import REPORT_TASKS, TaskManager


class FlakyReportExecutor:
    def __init__(self, should_fail=False):
        self.should_fail = should_fail
        self.calls = []

    def call(self, name, config, prompt, schema, *, context=None):
        self.calls.append(name)
        if self.should_fail:
            raise PublicError("模拟模型超时", 502)
        return PeriodicReportOutput(
            headline="测试周期稳健完成",
            summary="训练结构合理，低强度有氧占比达标。",
            highlights=["周跑量稳定", "心率控制优秀"],
            fatigue_and_risk="负荷适中，无过载风险。",
            next_period_focus=["维持轻松跑比例"],
            markdown_body="# 测试周期稳健完成\n\n- 周跑量稳定\n- 建议维持轻松跑比例",
        )


def _dummy_ctx():
    return type("C", (), {"task_id": "synthetic-report-task", "event": lambda *a, **k: None, "stop": lambda *a: False})()


def test_seiler_80_20_denominator_and_hr_coverage_ratio(store, tmp_path):
    # START is Sunday 2025-06-01 -> use Saturday + Sunday so both runs are in ISO week 2025-W22
    ts1 = START - 86400
    ts2 = START
    for idx, (ts, hr) in enumerate([(ts1, 142), (ts2, None)]):
        fit = tmp_path / f"hr-{idx}.fit"
        fit.write_bytes(make_fit(start=ts, distance=10000, duration=3600, hr=hr, variant=idx))
        ingest(
            store,
            fit,
            {
                "activityId": 61000 + idx,
                "activityName": f"心率覆盖测试-{idx}",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": datetime.fromtimestamp(ts, UTC).isoformat(),
                "distance": 10000,
                "duration": 3600,
            },
            "garmin_personal_api",
        )

    period = resolve_period("weekly", "Asia/Shanghai", datetime.fromtimestamp(ts1, UTC).date())
    stats = aggregate_period(store, period)
    assert stats["run_count"] == 2
    # Only ~50% of moving duration has valid HR!
    assert 0.45 <= stats["hr_coverage_ratio"] <= 0.55
    assert stats["seiler_80_20"] is not None
    # Percentages sum to ~100% of VALID HR duration (never counting the 1h HR-less run as Z1-Z2)
    s80 = stats["seiler_80_20"]
    assert 99.5 <= (s80["low_pct"] + s80["mid_pct"] + s80["high_pct"]) <= 100.5


def test_empty_period_skips_model_call(store):
    ex = FlakyReportExecutor(should_fail=True)
    svc = ReportService(store, ex)
    res = svc.generate(_dummy_ctx(), "weekly", target_date="2024-01-03", notify=False)
    assert res["status"] == "ready"
    assert ex.calls == []  # Zero AI calls for empty rest period!
    detail = get_report(store, res["report_id"])
    assert detail["ai_provider"] == "none"
    assert detail["summary_metrics"]["run_count"] == 0


def test_periodic_report_log_links_all_activities_and_retry_task(store, tmp_path):
    ids = seed(store, tmp_path, 5)
    replies = [httpx.Response(503, text="temporary error"), httpx.Response(200, json={
        "choices": [{"message": {"content": FlakyReportExecutor().call(None, None, None, None).model_dump_json()}}]
    })]
    service = ReportService(store, Executor(store, httpx.MockTransport(lambda request: replies.pop(0))))
    ctx = _dummy_ctx()
    first = service.generate(ctx, "weekly", target_date="2025-06-01", notify=False)
    assert first["status"] == "interpretation_failed"
    ctx.task_id = "retry-task"
    assert service.retry_interpretation(ctx, first["report_id"])["status"] == "ready"
    requests = [json.loads(p.read_bytes()) for p in (store.files.root / "logs/llm").rglob("request.json")]
    assert {r["task_id"] for r in requests} == {"synthetic-report-task", "retry-task"}
    for request in requests:
        assert request["activity_ids"] == ids and request["report_id"] == first["report_id"]
        packet = json.loads(request["request"]["messages"][1]["content"])["data"]
        assert len(packet["key_runs"]) == 4 and all("headline" not in run for run in packet["key_runs"])


def test_stats_interpretation_decoupling_retry_revisions_and_provider_override(store, tmp_path):
    fit = tmp_path / "wk.fit"
    fit.write_bytes(make_fit(start=START, distance=12000, duration=3600, hr=145))
    ingest(
        store,
        fit,
        {
            "activityId": 62001,
            "activityName": "周末长距离",
            "activityType": {"typeKey": "running"},
            "startTimeGMT": datetime.fromtimestamp(START, UTC).isoformat(),
            "distance": 12000,
            "duration": 3600,
        },
        "garmin_personal_api",
    )

    # Daily single uses local_algo, periodic report explicitly overrides to llm_api
    store.update("ai", {"active": "local_algo", "report_provider": "llm_api"})
    ex = FlakyReportExecutor(should_fail=True)
    svc = ReportService(store, ex)
    day_iso = datetime.fromtimestamp(START, UTC).date().isoformat()

    # 1. AI fails -> stats snapshot is still persisted & readable!
    res1 = svc.generate(_dummy_ctx(), "weekly", target_date=day_iso, notify=False)
    assert res1["status"] == "interpretation_failed"
    assert ex.calls == ["llm_api"]
    failed_doc = get_report(store, res1["report_id"])
    assert failed_doc["status"] == "interpretation_failed"
    assert failed_doc["summary_metrics"]["run_count"] == 1
    assert failed_doc["revision"] == 1

    # 2. Switch global provider elsewhere, then retry -> must keep locked provider `llm_api` & succeed
    store.update("ai", {"active": "local_algo", "report_provider": "local_algo"})
    ex.should_fail = False
    retry_res = svc.retry_interpretation(_dummy_ctx(), res1["report_id"], notify=False)
    assert retry_res["status"] == "ready"
    assert ex.calls[-1] == "llm_api"  # Preserved original locked provider!

    # 3. Regenerate same period (e.g. after late-arriving run) -> increments revision without overwriting r1
    res2 = svc.generate(_dummy_ctx(), "weekly", target_date=day_iso, notify=False)
    assert res2["status"] == "ready"
    assert res2["report_id"] != res1["report_id"]
    doc2 = get_report(store, res2["report_id"])
    assert doc2["revision"] == 2
    assert len(doc2["revisions"]) == 2
    assert len(list_reports(store, report_type="weekly")) == 2


def test_local_algo_offline_periodic_report(store, tmp_path):
    store.update("ai", {"active": "local_algo", "report_provider": None})
    fit = tmp_path / "local_wk.fit"
    fit.write_bytes(make_fit(start=START, distance=10000, duration=3400, hr=148))
    ingest(
        store,
        fit,
        {
            "activityId": 63001,
            "activityName": "离线算法周报跑",
            "activityType": {"typeKey": "running"},
            "startTimeGMT": datetime.fromtimestamp(START, UTC).isoformat(),
            "distance": 10000,
            "duration": 3400,
        },
        "garmin_personal_api",
    )
    svc = ReportService(store, Executor(store))
    res = svc.generate(_dummy_ctx(), "weekly", target_date=datetime.fromtimestamp(START, UTC).date().isoformat(), notify=False)
    assert res["status"] == "ready"
    doc = get_report(store, res["report_id"])
    assert doc["ai_provider"] == "local_algo"
    assert "总跑量" in doc["content_markdown"]


def test_feishu_card_v2_pace_format_and_ws_commands(store, tmp_path):
    # Verify Interactive Card 2.0 formats pace as 分:秒/km and includes deep-link button
    card = make_card(
        "single_run",
        {
            "activity_id": "act-999",
            "title": "奥森10K",
            "distance_m": 10000,
            "duration_s": 3000,
            "metrics": {"avg_pace_s_per_km": 300, "avg_hr": 148, "efficiency_factor": 1.35, "aerobic_decoupling_pct": 2.1},
            "result": {
                "run_type_label_zh": "轻松跑",
                "single_scores": {"ability_score": 68.2, "quality_score": 91.0},
                "overall_scores_update": {"road_ability_score": 68.5, "road_delta": 0.4, "trail_ability_score": 61.2, "trail_delta": 0.2},
                "ai_review": {"headline": "稳健有氧", "summary": "节奏均匀", "next_workout_suggestion": "继续有氧"},
            },
        },
        dashboard="http://127.0.0.1:8080",
    )
    dumped = json.dumps(card, ensure_ascii=False)
    assert card["schema"] == "2.0"
    assert "5:00/km" in dumped
    assert "300 秒" not in dumped
    assert "http://127.0.0.1:8080/#/activities/act-999" in dumped

    # Verify periodic_report card deep-links to /#/reports/{id}
    rcard = make_card(
        "periodic_report",
        {
            "report_id": "rep-42",
            "report_type": "weekly",
            "period_key": "2025-W22",
            "stats": {"total_distance_km": 42.5, "total_elevation_gain_m": 320, "run_count": 4, "volume_change_pct": 12.5, "hr_coverage_ratio": 1.0, "seiler_80_20": {"low_pct": 82, "mid_pct": 8, "high_pct": 10}},
            "report": {"headline": "完美极化周", "summary": "有氧扎实", "next_period_focus": ["下周加一次阈值课"]},
        },
        dashboard="http://127.0.0.1:8080",
    )
    assert "http://127.0.0.1:8080/#/reports/rep-42" in json.dumps(rcard, ensure_ascii=False)

    # Verify WS listener handles `状态` (local SQLite status reply) & `周报` (enqueues weekly_report) with allowlist & dedup
    manager = TaskManager(store, None, None, None)
    store.update("feishu", {"mode": "app_bot", "ws_enabled": True, "allowlist": ["ou_runner"], "cooldown_s": 60})
    listener = Listener(store, manager)

    # Unauthorized sender is ignored
    listener.receive("ou_stranger", "m0", "e0", "状态")
    assert store.one("SELECT count(*) AS n FROM notification_outbox")["n"] == 0

    # Authorized `状态` enqueues local reply immediately without calling Garmin or AI
    listener.receive("ou_runner", "m1", "e1", "状态")
    box = store.rows("SELECT card_type, payload_json FROM notification_outbox ORDER BY id")
    assert len(box) == 1 and box[0]["card_type"] == "reply"
    assert "Chasqui 当前状态" in box[0]["payload_json"]

    # Duplicate message_id ignored
    listener.receive("ou_runner", "m1", "e1", "状态")
    assert store.one("SELECT count(*) AS n FROM notification_outbox")["n"] == 1

    # Authorized `周报` inserts `weekly_report` into isolated report queue
    listener.receive("ou_runner", "m2", "e2", "周报")
    tasks = store.rows("SELECT task_type, status FROM background_tasks")
    assert len(tasks) == 1 and tasks[0]["task_type"] == "weekly_report"
    assert "weekly_report" in REPORT_TASKS
    assert "retry_report" in REPORT_TASKS


def test_equal_trail_feishu_cards_and_itra_top_runs(store, tmp_path):
    # 1. Verify ITRA equivalent distance elevates high-climb trail run in key_runs & populates subtype_breakdown elevation
    ts_road = START - 86400
    ts_trail = START
    fit_road = tmp_path / "eq-road.fit"
    fit_road.write_bytes(make_fit(start=ts_road, distance=12000, duration=3600, hr=148, variant=1))
    ingest(
        store,
        fit_road,
        {
            "activityId": 64001,
            "activityName": "河堤路跑12K",
            "activityType": {"typeKey": "running"},
            "startTimeGMT": datetime.fromtimestamp(ts_road, UTC).isoformat(),
            "distance": 12000,
            "duration": 3600,
        },
        "garmin_personal_api",
    )
    fit_trail = tmp_path / "eq-trail.fit"
    fit_trail.write_bytes(make_fit(start=ts_trail, distance=10000, duration=5400, hr=152, variant=2))
    trail_id, _ = ingest(
        store,
        fit_trail,
        {
            "activityId": 64002,
            "activityName": "西山爬升拉练",
            "activityType": {"typeKey": "trail_running"},
            "startTimeGMT": datetime.fromtimestamp(ts_trail, UTC).isoformat(),
            "distance": 10000,
            "duration": 5400,
        },
        "garmin_personal_api",
    )
    # Give the trail run 1200m elevation -> ITRA eq 22.0km > 12.0km road run
    with store.write() as conn:
        conn.execute("UPDATE activities SET elevation_gain_m=1200 WHERE activity_id=?", (trail_id,))

    period = resolve_period("weekly", "Asia/Shanghai", datetime.fromtimestamp(ts_trail, UTC).date())
    stats = aggregate_period(store, period)
    assert stats["discipline_profile"] == "dual"
    assert stats["subtype_breakdown"]["trail_run"]["elevation_gain_m"] == 1200.0
    assert stats["key_runs"][0]["run_subtype"] == "trail_run"

    # 2. Verify Feishu cards honor discipline_profile & surface trail VAM / ITRA eq km
    base_result = {
        "run_type_label_zh": "山野拉练",
        "single_scores": {"ability_score": 71.2, "quality_score": 88.0},
        "overall_scores_update": {
            "road_ability_score": 68.5,
            "road_delta": 0.0,
            "trail_ability_score": 71.0,
            "trail_delta": 0.8,
        },
        "ai_review": {"headline": "爬坡效率出色", "summary": "下坡控速稳定", "next_workout_suggestion": "安排恢复"},
    }
    trail_only_card = make_card(
        "single_run",
        {
            "activity_id": trail_id,
            "run_subtype": "trail_run",
            "discipline_profile": "trail_only",
            "distance_m": 18000,
            "duration_s": 9600,
            "metrics": {
                "avg_pace_s_per_km": 533,
                "avg_gap_s_per_km": 350,
                "elevation_gain_m": 1200,
                "itra_eq_km": 30.0,
                "climbing_vam_m_per_h": 710,
            },
            "result": base_result,
        },
    )
    dumped_to = json.dumps(trail_only_card, ensure_ascii=False)
    assert trail_only_card["header"]["template"] == "turquoise"
    assert "越野综合分" in dumped_to
    assert "路跑综合分" not in dumped_to
    assert "ITRA等强" in dumped_to
    assert "爬坡 VAM" in dumped_to

    road_only_card = make_card(
        "single_run",
        {
            "activity_id": "act-r",
            "run_subtype": "road_run",
            "discipline_profile": "road_only",
            "distance_m": 10000,
            "duration_s": 3000,
            "metrics": {"avg_pace_s_per_km": 300},
            "result": {**base_result, "run_type_label_zh": "轻松跑"},
        },
    )
    dumped_ro = json.dumps(road_only_card, ensure_ascii=False)
    assert "路跑综合分" in dumped_ro
    assert "越野综合分" not in dumped_ro

    trail_rep_card = make_card(
        "periodic_report",
        {
            "report_id": "rep-trail",
            "report_type": "weekly",
            "stats": {
                "discipline_profile": "trail_only",
                "run_count": 3,
                "total_distance_km": 48.0,
                "total_elevation_gain_m": 2600,
                "ability_end": {"road_ability_score": 60.0, "trail_ability_score": 71.0},
                "road_delta": 0.0,
                "trail_delta": 1.2,
            },
            "report": {"headline": "山地耐力稳步爬升", "summary": "爬升量达标"},
        },
    )
    assert trail_rep_card["header"]["template"] == "turquoise"
    dumped_tr = json.dumps(trail_rep_card, ensure_ascii=False)
    assert "越野综合分" in dumped_tr
    assert "路跑综合分" not in dumped_tr

