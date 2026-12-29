import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
from conftest import START, make_fit, seed

from chasqui.ai.providers import Executor
from chasqui.ai.schemas import PeriodicReportOutput
from chasqui.config import PublicError
from chasqui.feishu.cards import make_card
from chasqui.feishu.sender import _api_failure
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


def test_rich_feishu_card_v2_splits_table_vchart_panels_and_size_guard():
    # 1. Single-run card: core KPI + per-km splits directly visible; HR chart, physiology, form & coach in collapsible panels
    splits_12k = [
        {
            "km": i,
            "distance_m": 1000.0 if i < 12 else 450.0,
            "time_s": 295.0 - (i % 3) * 8.0 if i < 12 else 135.0,
            "pace_s_km": 295.0 - (i % 3) * 8.0 if i < 12 else 300.0,
            "avg_gap_s_km": 290.0 - (i % 3) * 6.0,
            "avg_hr": 144.0 + i,
            "avg_cadence": 176.0 + (i % 4),
            "avg_power_w": 260.0 + i * 2,
            "elevation_gain_m": 12.0,
            "elevation_loss_m": 10.0,
            "is_partial": i == 12,
        }
        for i in range(1, 13)
    ]
    card = make_card(
        "single_run",
        {
            "activity_id": "act-rich-1",
            "title": "奥森 12K 阈值巡航",
            "run_subtype": "road_run",
            "start_time_local": "2026-12-28T07:15:00",
            "data_quality_grade": "A",
            "calibrated": True,
            "discipline_profile": "dual",
            "distance_m": 11450.0,
            "duration_s": 3340.0,
            "metrics": {
                "avg_pace_s_per_km": 291.7,
                "avg_gap_s_per_km": 287.0,
                "avg_hr": 152.0,
                "max_hr": 171.0,
                "hr_reserve_pct": 76.5,
                "hr_zones_s": [180.0, 1620.0, 920.0, 540.0, 80.0],
                "efficiency_factor": 1.41,
                "aerobic_decoupling_pct": 2.4,
                "effective_vdot": 51.2,
                "reference_anchor": 72.0,
                "banister_trimp": 118.4,
                "elevation_gain_m": 135.0,
                "climbing_vam_m_per_h": 620.0,
                "descending_vam_m_per_h": 740.0,
                "avg_cadence": 178.0,
                "avg_stride_length_m": 1.16,
                "gct_ms": 238.0,
                "vertical_oscillation_cm": 8.4,
                "vertical_ratio_pct": 7.2,
                "avg_power_w": 268.0,
                "normalized_power_w": 274.0,
                "intensity_factor": 0.91,
                "variability_index": 1.02,
                "pace_cv": 0.032,
                "split_ratio": 0.98,
                "aerobic_training_effect": 3.8,
                "anaerobic_training_effect": 1.2,
                "avg_respiration_rate": 32.0,
                "max_respiration_rate": 41.0,
                "atl_snapshot": 52.0,
                "ctl_snapshot": 56.0,
                "tsb_snapshot": 4.0,
                "terrain_pace_s_km": {"uphill": 318.0, "flat": 288.0, "downhill": 274.0},
                "segments": [{"type": "warmup", "duration_s": 600}, {"type": "tempo", "duration_s": 2140}, {"type": "cooldown", "duration_s": 600}],
                "splits": splits_12k,
            },
            "result": {
                "run_type_label_zh": "乳酸阈值跑",
                "single_scores": {
                    "ability_score": 73.4,
                    "quality_score": 92.0,
                    "quality_breakdown": {
                        "heart_rate_control": 94,
                        "pacing_stability": 91,
                        "aerobic_decoupling": 93,
                        "running_form": 90,
                        "training_fit": 92,
                    },
                },
                "overall_scores_update": {
                    "road_ability_score": 72.8,
                    "road_delta": 0.6,
                    "trail_ability_score": 66.1,
                    "trail_delta": 0.2,
                    "road_five_dimensions": {
                        "endurance": 72,
                        "speed": 74,
                        "aerobic_efficiency": 73,
                        "running_economy": 71,
                        "consistency": 75,
                    },
                    "estimated_race_times": {
                        "5k": "19:50 - 20:30",
                        "10k": "41:20 - 42:40",
                        "half_marathon": "1:32:00 - 1:36:00",
                        "marathon": "3:18:00 - 3:28:00",
                    },
                    "update_reasoning": "阈值段心率稳定且负劈明显",
                },
                "ai_review": {
                    "headline": "执行度极佳的乳酸阈值巡航",
                    "summary": "中后程配速稳健，心率解耦仅 2.4%。",
                    "highlights": ["负劈节奏控制稳健", "触地时间 238ms 经济性优秀"],
                    "issues": ["起跑第一公里略慢"],
                    "next_workout_suggestion": "明日安排 45 分钟 Z2 轻松恢复跑",
                    "recovery_tip": "跑后补充碳水与电解质，放松小腿",
                },
            },
        },
        dashboard="http://127.0.0.1:8080",
    )
    def _walk(node):
        if isinstance(node, dict):
            yield node
            for key in ("elements", "columns"):
                if isinstance(node.get(key), list):
                    for child in node[key]:
                        yield from _walk(child)
        elif isinstance(node, list):
            for child in node:
                yield from _walk(child)

    assert card["schema"] == "2.0"
    assert card["header"]["subtitle"]["content"] == "12-28 07:15 · 奥森 12K 阈值巡航"
    assert 1 <= len(card["header"]["text_tag_list"]) <= 2
    assert card["body"]["padding"] == "12px 12px 14px 12px"
    assert card["body"]["vertical_spacing"] == "10px"

    all_nodes = list(_walk(card["body"]["elements"]))
    assert len(all_nodes) <= 180  # safely under Feishu's 200-element cap
    assert all("padding" not in n for n in all_nodes if n.get("tag") == "column")
    text_sizes = {n.get("text_size") for n in all_nodes if n.get("tag") == "markdown"}
    assert {"heading-2", "heading", "normal", "notation"} <= text_sizes

    # Feishu rejects fixed table widths outside 80–600 px; use auto/percent for compact columns.
    for node in all_nodes:
        if node.get("tag") != "table":
            continue
        for column in node.get("columns", []):
            width = column.get("width", "auto")
            if width.endswith("px"):
                assert 80 <= int(width[:-2]) <= 600
            elif width.endswith("%"):
                assert 1 <= int(width[:-1]) <= 100
            else:
                assert width == "auto"

    top_elements = card["body"]["elements"]
    # Coach headline takeaway must be immediately visible at top level (before splits)
    top_md_dump = json.dumps([el for el in top_elements if el["tag"] == "markdown"], ensure_ascii=False)
    assert "执行度极佳的乳酸阈值巡航" in top_md_dump

    # Core KPI column_sets and splits table must be directly visible at top level
    top_tables = [el for el in top_elements if el["tag"] == "table"]
    assert len(top_tables) == 1
    splits_tbl = top_tables[0]
    assert splits_tbl["freeze_first_column"] is True
    assert splits_tbl["page_size"] == 8
    assert splits_tbl["columns"][0]["width"] == "auto"
    assert len(splits_tbl["rows"]) == 12
    tbl_dump = json.dumps(splits_tbl, ensure_ascii=False)
    assert ">快<" in tbl_dump and ">慢<" in tbl_dump and ">0.45<" in tbl_dump
    full_dump = json.dumps(card, ensure_ascii=False)
    assert "最快" in full_dump and "最慢" in full_dump
    assert "有氧解耦" in full_dump and "跑姿经济" in full_dump and "训练契合" in full_dump
    assert "NULL" not in full_dump and "参考锚点分" not in full_dump

    # Secondary physiology, power/form/terrain, snapshot, and coach review must be collapsible panels (collapsed by default)
    panels = [el for el in top_elements if el["tag"] == "collapsible_panel"]
    assert len(panels) == 4
    assert all(p["expanded"] is False for p in panels)

    # First collapsible panel must embed native VChart horizontal bar chart for Z1-Z5 HR zones
    charts = [el for el in panels[0]["elements"] if el["tag"] == "chart"]
    assert len(charts) == 1
    spec = charts[0]["chart_spec"]
    assert spec["type"] == "bar" and spec["direction"] == "horizontal"
    assert spec["xField"] == "pct" and spec["yField"] == "zone" and spec["seriesField"] == "zone"
    assert spec["legends"]["visible"] is False
    assert {ax["orient"] for ax in spec["axes"]} == {"left", "bottom"}
    assert len(spec["data"]["values"]) == 5
    assert spec["data"]["values"][0]["zone"] == "Z1 恢复"  # short Y-axis label so bars stay wide on mobile

    # Button uses Card 2.0 open_url behaviors
    btns = [el for el in top_elements if el["tag"] == "button"]
    assert len(btns) == 1 and btns[0]["behaviors"][0]["type"] == "open_url"
    assert len(full_dump.encode("utf-8")) < 28_000

    # 2. Ultra-long 100 km run auto-buckets splits into 5 km rows and stays safely under Feishu's 30 KB limit
    splits_100k = [
        {
            "km": i,
            "distance_m": 1000.0,
            "time_s": 540.0 + (i % 7) * 10.0,
            "pace_s_km": 540.0 + (i % 7) * 10.0,
            "avg_gap_s_km": 370.0,
            "avg_hr": 140.0,
            "elevation_gain_m": 50.0,
            "elevation_loss_m": 50.0,
        }
        for i in range(1, 101)
    ]
    ultra_card = make_card(
        "single_run",
        {
            "activity_id": "act-100k",
            "title": "崇礼 100K",
            "run_subtype": "trail_run",
            "discipline_profile": "trail_only",
            "distance_m": 100000.0,
            "duration_s": 57000.0,
            "metrics": {"avg_pace_s_per_km": 570.0, "elevation_gain_m": 5000.0, "splits": splits_100k},
            "result": {
                "run_type_label_zh": "百公里越野赛",
                "single_scores": {"ability_score": 76.0, "quality_score": 88.0},
                "overall_scores_update": {
                    "road_ability_score": 68.0,
                    "road_delta": 0.0,
                    "trail_ability_score": 75.5,
                    "trail_delta": 1.1,
                },
                "ai_review": {"headline": "百公里完赛", "summary": "分配稳健"},
            },
        },
    )
    ultra_tbl = next(el for el in ultra_card["body"]["elements"] if el["tag"] == "table")
    assert len(ultra_tbl["rows"]) == 20  # 100 km bucketed by 5 km
    assert "1–5K" in ultra_tbl["rows"][0]["km"]
    assert len(json.dumps(ultra_card, ensure_ascii=False).encode("utf-8")) < 28_000

    # 3. Periodic report card: KPI grid + key_runs table visible; VChart HR zones, upcoming goals & summary in panels
    rep_card = make_card(
        "periodic_report",
        {
            "report_id": "rep-rich-1",
            "report_type": "weekly",
            "period_key": "2026-W52",
            "title": "周报 · 52.4 km / 4 次训练",
            "stats": {
                "period_start": "2026-12-21",
                "period_end": "2026-12-27",
                "discipline_profile": "dual",
                "run_count": 4,
                "scored_count": 4,
                "total_distance_km": 52.4,
                "total_duration_s": 16200.0,
                "total_elevation_gain_m": 920.0,
                "volume_change_pct": 11.2,
                "hr_coverage_ratio": 0.98,
                "hr_zones_s": [1200, 11800, 1800, 1100, 300],
                "hr_zones_pct": [7.4, 72.8, 11.1, 6.8, 1.9],
                "seiler_80_20": {"low_pct": 80.2, "mid_pct": 11.1, "high_pct": 8.7},
                "ability_end": {"road_ability_score": 72.8, "trail_ability_score": 66.1},
                "road_delta": 0.6,
                "trail_delta": 0.4,
                "load_end": {"atl": 52.0, "ctl": 55.0, "tsb": 3.0},
                "key_runs": [
                    {"date": "2026-12-26", "title": "西山越野", "distance_km": 18.0, "elevation_gain_m": 820, "ability_score": 74.0, "quality_score": 90.0},
                    {"date": "2026-12-24", "title": "阈值巡航", "distance_km": 12.0, "elevation_gain_m": 40, "ability_score": 73.4, "quality_score": 92.0},
                ],
                "upcoming_goals": [
                    {
                        "name": "春季半马",
                        "days_to_race": 30,
                        "target": "1:35:00",
                        "prediction": {"estimated_range": "1:32:00 - 1:36:30", "target_gap_label_zh": "预估快于目标约 1分钟"},
                    }
                ],
            },
            "report": {
                "headline": "完美极化周",
                "summary": "本周训练节奏稳定，有氧占比 80.2%。",
                "highlights": ["跑量稳健提升 11.2%"],
                "fatigue_and_risk": "TSB +3.0，处于良性适应期。",
                "next_period_focus": ["保持 80/20 极化分布", "周末安排一次 22 km 长距离"],
            },
        },
        dashboard="http://127.0.0.1:8080",
    )
    rep_els = rep_card["body"]["elements"]
    assert any(el["tag"] == "table" and len(el["rows"]) == 2 for el in rep_els)
    rep_panels = [el for el in rep_els if el["tag"] == "collapsible_panel"]
    assert len(rep_panels) == 3
    assert any(el["tag"] == "chart" and el["chart_spec"]["direction"] == "horizontal" for el in rep_panels[0]["elements"])
    assert "春季半马" in json.dumps(rep_panels[1], ensure_ascii=False)

    # 4. Sample preview test card exercises table + VChart + collapsible_panel without technical Card JSON jargon
    tcard = make_card("test", {"title": "通道测试", "sample_preview": True}, dashboard="http://127.0.0.1:8080")
    t_els = tcard["body"]["elements"]
    assert any(el["tag"] == "table" for el in t_els)
    t_panels = [el for el in t_els if el["tag"] == "collapsible_panel"]
    assert len(t_panels) == 1 and t_panels[0]["elements"][0]["tag"] == "chart"
    t_dump = json.dumps(tcard, ensure_ascii=False)
    assert "Card JSON" not in t_dump and "Card 2.0" not in t_dump

    # 5. Flat road run omits noisy GAP/elevation columns in splits table so 4 cols fit 302px mobile cleanly
    flat_card = make_card(
        "single_run",
        {
            "activity_id": "act-flat",
            "title": "公园平路 5K",
            "run_subtype": "road_run",
            "distance_m": 5000.0,
            "duration_s": 1500.0,
            "metrics": {
                "avg_pace_s_per_km": 300.0,
                "elevation_gain_m": 12.0,
                "splits": [
                    {"km": i, "distance_m": 1000.0, "time_s": 300.0, "pace_s_km": 300.0, "avg_gap_s_km": 299.0, "avg_hr": 148.0, "avg_cadence": 178.0, "elevation_gain_m": 2.0, "elevation_loss_m": 2.0}
                    for i in range(1, 6)
                ],
            },
            "result": {
                "run_type_label_zh": "轻松有氧跑",
                "single_scores": {"ability_score": 68.0, "quality_score": 88.0},
                "overall_scores_update": {"road_ability_score": 68.5, "road_delta": 0.1, "trail_ability_score": 60.0, "trail_delta": 0.0},
                "ai_review": {"headline": "轻松稳态恢复", "summary": "心率平稳。"},
            },
        },
    )
    flat_tbl = next(el for el in flat_card["body"]["elements"] if el["tag"] == "table")
    flat_col_names = [c["name"] for c in flat_tbl["columns"]]
    assert flat_col_names == ["km", "pace", "hr", "cad"]



def test_feishu_api_failure_keeps_card_validation_details():
    response = SimpleNamespace(
        code=230099,
        msg="Failed to create card content, ext=ErrCode: 200912; ErrPath: ROOT -> body -> elements -> [6](tag: table); ErrMsg: column idx:1;",
        get_log_id=lambda: "20261228195521BE8BC1F2999AAE95336B",
    )
    error = _api_failure(response)
    assert "200912" in str(error)
    assert "column idx:1" in str(error)
    assert "log_id=20261228195521BE8BC1F2999AAE95336B" in str(error)


def test_feishu_pillow_png_rendering_and_hybrid_image_card_fallback(store):
    import io

    from PIL import Image, ImageDraw

    from chasqui.feishu.render import _BUNDLED_VF_FONT, _font, font_diagnostics, render_card_png
    from chasqui.feishu.sender import Outbox

    # Bundled Noto Sans SC must exist in package and render distinct Chinese glyphs (never tofu boxes)
    assert _BUNDLED_VF_FONT.is_file()
    finfo = font_diagnostics()
    assert finfo["bundled_exists"] is True and finfo["cjk_ready"] is True
    assert finfo["bundled_bytes"] > 1_000_000
    reg_f, bold_f = _font(36, bold=False), _font(36, bold=True)

    def _glyph_bytes(ch, fnt):
        im = Image.new("L", (48, 48), 255)
        ImageDraw.Draw(im).text((4, 4), ch, font=fnt, fill=0)
        return im.tobytes()

    g_pao, g_bu, g_xin = (_glyph_bytes(c, reg_f) for c in ("跑", "步", "心"))
    assert len({g_pao, g_bu, g_xin}) == 3
    # Bold variable weight (700) must deposit strictly more ink than regular (400) when FreeType supports VF
    try:
        has_var = bool(reg_f.get_variation_axes())
    except (AttributeError, OSError, NotImplementedError):
        has_var = False
    if has_var:
        assert sum(255 - px for px in _glyph_bytes("跑", bold_f)) > sum(255 - px for px in g_pao)

    single_payload = {
        "activity_id": "act-img-1",
        "title": "香山 20K 爬升拉练",
        "run_subtype": "trail_run",
        "start_time_local": "2026-12-28T07:00:00",
        "data_quality_grade": "A",
        "calibrated": True,
        "discipline_profile": "dual",
        "distance_m": 20000.0,
        "duration_s": 9000.0,
        "metrics": {
            "avg_pace_s_per_km": 450.0,
            "avg_gap_s_per_km": 325.0,
            "avg_hr": 152.0,
            "max_hr": 175.0,
            "hr_zones_s": [500, 3800, 2900, 1500, 300],
            "efficiency_factor": 1.25,
            "aerobic_decoupling_pct": 3.4,
            "elevation_gain_m": 1050.0,
            "climbing_vam_m_per_h": 720.0,
            "avg_cadence": 168.0,
            "terrain_pace_s_km": {"uphill": 600.0, "flat": 350.0, "downhill": 330.0},
            "splits": [
                {
                    "km": k,
                    "distance_m": 1000.0,
                    "time_s": 430.0 + (k % 4) * 20.0,
                    "pace_s_km": 430.0 + (k % 4) * 20.0,
                    "avg_gap_s_km": 320.0,
                    "avg_hr": 148.0 + k,
                    "elevation_gain_m": 55.0,
                    "elevation_loss_m": 45.0,
                }
                for k in range(1, 26)
            ],
        },
        "result": {
            "run_type_label_zh": "山地越野拉练",
            "single_scores": {"ability_score": 71.5, "quality_score": 89.0},
            "overall_scores_update": {
                "road_ability_score": 72.0,
                "road_delta": 0.1,
                "trail_ability_score": 71.2,
                "trail_delta": 0.8,
                "trail_breakdown": {"aerobic_base": 72, "climbing": 73, "trail_gap_efficiency": 70, "mountain_endurance": 69, "downhill_control": 71},
            },
            "ai_review": {
                "headline": "爬升节奏稳健",
                "summary": "上下坡控制良好，心率漂移低。",
                "next_workout_suggestion": "明日 40 分钟轻松恢复跑",
            },
        },
    }
    series = [{"time": i * 60, "speed": 2.3, "gap": 3.1, "hr": 145 + i % 15, "alt": 100 + i * 5} for i in range(40)]
    png_single = render_card_png("single_run", single_payload, series_points=series)
    assert png_single is not None and png_single.startswith(b"\x89PNG")
    im_s = Image.open(io.BytesIO(png_single))
    assert im_s.width == 1080 and 1200 <= im_s.height <= 4200

    periodic_payload = {
        "report_id": "rep-img-1",
        "report_type": "monthly",
        "period_key": "2026-12",
        "title": "月报 · 210.5 km",
        "stats": {
            "period_start": "2026-12-01",
            "period_end": "2026-12-31",
            "discipline_profile": "dual",
            "run_count": 16,
            "scored_count": 16,
            "total_distance_km": 210.5,
            "total_duration_s": 68400.0,
            "total_elevation_gain_m": 3200.0,
            "volume_change_pct": 8.5,
            "hr_coverage_ratio": 0.96,
            "hr_zones_s": [6000, 46000, 9000, 5600, 1800],
            "seiler_80_20": {"low_pct": 76.0, "mid_pct": 13.2, "high_pct": 10.8},
            "ability_end": {"road_ability_score": 73.1, "trail_ability_score": 71.2},
            "road_delta": 1.1,
            "trail_delta": 1.6,
            "load_end": {"atl": 58.0, "ctl": 60.0, "tsb": 2.0},
            "key_runs": [
                {"date": "2026-12-28", "title": "香山 20K", "distance_km": 20.0, "elevation_gain_m": 1050, "ability_score": 71.5, "quality_score": 89.0}
            ],
            "upcoming_goals": [
                {"name": "崇礼 50K", "days_to_race": 45, "target": "7h30m", "prediction": {"estimated_range": "6:50 - 8:10", "target_gap_label_zh": "预估快于目标约 10分钟"}}
            ],
        },
        "report": {"headline": "十二月稳步攀升", "summary": "跑量与爬升双增长。"},
    }
    png_rep = render_card_png("periodic_report", periodic_payload)
    assert png_rep is not None and png_rep.startswith(b"\x89PNG")
    assert Image.open(io.BytesIO(png_rep)).width == 1080

    png_test = render_card_png("test", {"sample_preview": True})
    assert png_test is not None and png_test.startswith(b"\x89PNG")
    assert render_card_png("ops_alert", {"title": "告警"}) is None

    # Hybrid Card 2.0 embeds full-bleed HD image + collapsible coach text + deep link
    hybrid_s = make_card("single_run", single_payload, dashboard="http://127.0.0.1:8080", image_key="img_v3_single")
    s_els = hybrid_s["body"]["elements"]
    assert s_els[0]["tag"] == "img" and s_els[0]["img_key"] == "img_v3_single"
    assert s_els[0]["scale_type"] == "fit_horizontal" and s_els[0]["preview"] is True
    assert s_els[1]["tag"] == "collapsible_panel"
    assert s_els[2]["tag"] == "button"

    hybrid_r = make_card("periodic_report", periodic_payload, dashboard="http://127.0.0.1:8080", image_key="img_v3_rep")
    assert hybrid_r["body"]["elements"][0]["img_key"] == "img_v3_rep"
    assert any(el["tag"] == "collapsible_panel" for el in hybrid_r["body"]["elements"])

    hybrid_t = make_card("test", {"title": "测试", "sample_preview": True}, image_key="img_v3_test")
    assert hybrid_t["body"]["elements"][0]["img_key"] == "img_v3_test"

    # Outbox._upload_card_image succeeds with mock client and degrades gracefully to None on permission error
    sender = Outbox(store)
    ok_client = SimpleNamespace(
        im=SimpleNamespace(
            v1=SimpleNamespace(
                image=SimpleNamespace(
                    create=lambda req: SimpleNamespace(
                        success=lambda: True,
                        data=SimpleNamespace(image_key="img_v3_uploaded"),
                    )
                )
            )
        )
    )
    assert sender._upload_card_image(ok_client, "test", {"sample_preview": True}) == "img_v3_uploaded"

    denied_client = SimpleNamespace(
        im=SimpleNamespace(
            v1=SimpleNamespace(
                image=SimpleNamespace(
                    create=lambda req: SimpleNamespace(success=lambda: False, code=99991672, data=None)
                )
            )
        )
    )
    assert sender._upload_card_image(denied_client, "test", {"sample_preview": True}) is None
