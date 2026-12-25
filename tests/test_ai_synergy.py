import json

import pytest
from conftest import FakeExecutor, evaluation, make_fit, seed
from fastapi.testclient import TestClient

from chasqui.ai.local_algo import score_local
from chasqui.ai.schemas import (
    Review,
    ReviewOnlyOutput,
    SingleEvaluationOutput,
    WindowBatchReviewOnlyOutput,
    WindowReviewItem,
)
from chasqui.config import dump
from chasqui.garmin.dedup import ingest
from chasqui.scoring.engine import Engine, NeedsAI
from chasqui.server.app import create_app
from chasqui.server.task_manager import Context, TaskManager


class InspectingExecutor:
    """Captures exact prompts & schemas passed to LLM and returns controlled responses."""

    def __init__(self, hallucinate=False):
        self.hallucinate = hallucinate
        self.prompts = []
        self.schemas = []

    def call(self, name, config, prompt, schema, *, context=None):
        packet = json.loads(prompt)
        self.prompts.append(packet)
        self.schemas.append(schema)
        data = packet["data"]

        if schema is ReviewOnlyOutput:
            return ReviewOnlyOutput(
                ai_review=Review(
                    headline="AI 专职私教点评（单条）",
                    summary="基于锁定的本地算法分数，节奏与心率高度契合。",
                    highlights=["有氧稳定"],
                    issues=[],
                    next_workout_suggestion="下次安排 45 分钟 Z2 轻松跑",
                    recovery_tip="小腿拉伸与补水",
                )
            )
        if schema is WindowBatchReviewOnlyOutput:
            items = [
                WindowReviewItem(
                    activity_id=item["activity_id"],
                    ai_review=Review(
                        headline=f"AI 批量私教点评 #{idx + 1}",
                        summary="窗口批量纯评语模式返回。",
                        highlights=["配速稳健"],
                        issues=[],
                        next_workout_suggestion="继续巩固有氧底座",
                        recovery_tip="注意睡眠恢复",
                    ),
                )
                for idx, item in enumerate(data["ordered_activities"])
            ]
            return WindowBatchReviewOnlyOutput(items=items)

        base = data.get("algo_baseline")
        if self.hallucinate:
            bad = evaluation(data.get("prior"))
            bad["single_scores"]["ability_score"] = 92.0
            bad["overall_scores_update"]["road_ability_score"] = 90.0
            bad["overall_scores_update"]["road_five_dimensions"] = dict.fromkeys(
                ["endurance", "speed", "aerobic_efficiency", "running_economy", "consistency"], 90.0
            )
            return SingleEvaluationOutput.model_validate(bad)

        if base:
            # Realistic AI staying anchored to local_algo baseline with a small +1.0 contextual adjustment
            res = {k: v for k, v in json.loads(dump(base)).items() if k not in {"preset", "locked_scores"}}
            res["schema_version"] = "1.0"
            res["single_scores"]["ability_score"] = round(res["single_scores"]["ability_score"] + 1.0, 1)
            res["ai_review"] = {
                "headline": "基线协同微调点评",
                "summary": "结合高温语境微调 +1 分。",
                "highlights": ["执行到位"],
                "issues": [],
                "next_workout_suggestion": "明天轻松恢复跑 35 分钟",
                "recovery_tip": "补充电解质",
            }
            return SingleEvaluationOutput.model_validate(res)

        return SingleEvaluationOutput.model_validate(evaluation(data.get("prior")))


def test_algo_anchored_injects_facts_without_past_advice_and_blocks_hallucination(store, tmp_path):
    ids = seed(store, tmp_path, 2)
    assert store.settings("ai")["collaboration_mode"] == "algo_anchored"

    # 1. Hallucinated LLM far outside local_algo baseline must be rejected by bounded guard!
    bad_exec = InspectingExecutor(hallucinate=True)
    store.update("ai", {"providers": {"llm_api": {"model": "test", "retries": 1, "cooldown_s": 0}}})
    manager = TaskManager(store, None, None, Engine(store, bad_exec))
    tid = manager.submit("full_replay")["task_id"]
    with pytest.raises(NeedsAI):
        manager.engine.score(Context(manager, tid), "full_replay", None, {})
    assert len(bad_exec.prompts) == 2
    assert "偏离本地算法基线" in bad_exec.prompts[1]["correction"]

    # A historical replay carries measured facts but cannot turn later advice into a prior plan.
    good_exec = InspectingExecutor(hallucinate=False)
    manager2 = TaskManager(store, None, None, Engine(store, good_exec))
    tid2 = manager2.submit("full_replay")["task_id"]
    manager2.engine.score(Context(manager2, tid2), "full_replay", None, {})

    assert len(good_exec.prompts) == 2
    first_data = good_exec.prompts[0]["data"]
    second_data = good_exec.prompts[1]["data"]

    assert first_data["algo_baseline"]["locked_scores"] is False
    assert first_data["precomputed_facts"]["avg_pace_fmt"] == "6:00/km"
    assert first_data["last_coach_suggestion"] is None

    assert second_data["precomputed_facts"]["vs_recent_5_same_type"]["sample_count"] == 1
    assert second_data["recent"][0]["pace_fmt"] == "6:00/km"
    assert second_data["last_coach_suggestion"] is None
    assert "明天轻松恢复跑 35 分钟" not in dump(second_data)
    assert "update_reasoning" not in second_data["prior"]
    assert "headline" not in second_data["recent"][0]

    ev_row = store.one("SELECT scoring_version FROM activity_evaluations WHERE activity_id=? AND is_current=1", (ids[0],))
    assert ev_row["scoring_version"] == "1.0+algo_anchored"


def test_algo_score_ai_review_locks_deterministic_scores_for_single_and_window(store, tmp_path):
    ids = seed(store, tmp_path, 3)
    store.update("ai", {"collaboration_mode": "algo_score_ai_review"})

    # Per-item mode -> uses lightweight ReviewOnlyOutput schema and preserves exact local_algo scores
    exec_single = InspectingExecutor()
    manager = TaskManager(store, None, None, Engine(store, exec_single))
    tid = manager.submit("full_replay")["task_id"]
    manager.engine.score(Context(manager, tid), "full_replay", None, {})

    assert exec_single.schemas == [ReviewOnlyOutput, ReviewOnlyOutput, ReviewOnlyOutput]
    assert exec_single.prompts[0]["data"]["algo_baseline"]["locked_scores"] is True

    # Compare stored score on activity 0 against direct score_local computation -> must be 100% identical!
    first_pkt = {k: v for k, v in exec_single.prompts[0]["data"].items() if k != "algo_baseline"}
    direct = score_local(dump({"data": first_pkt}), {"model": "balanced_v1"}, SingleEvaluationOutput)
    saved = store.one(
        "SELECT single_ability_score, single_quality_score, scoring_version, output_json "
        "FROM activity_evaluations WHERE activity_id=? AND is_current=1",
        (ids[0],),
    )
    assert saved["scoring_version"] == "1.0+algo_score_ai_review"
    assert saved["single_ability_score"] == round(direct.single_scores.ability_score, 1)
    assert saved["single_quality_score"] == round(direct.single_scores.quality_score, 1)
    assert json.loads(saved["output_json"])["ai_review"]["headline"] == "AI 专职私教点评（单条）"

    # Window batch mode -> uses WindowBatchReviewOnlyOutput
    exec_win = InspectingExecutor()
    manager_w = TaskManager(store, None, None, Engine(store, exec_win))
    tid_w = manager_w.submit("full_replay", {"granularity": "window_batch", "window_size": 5})["task_id"]
    manager_w.engine.score(
        Context(manager_w, tid_w), "full_replay", None, {"granularity": "window_batch", "window_size": 5}
    )
    assert exec_win.schemas == [WindowBatchReviewOnlyOutput]
    saved_w = store.one("SELECT output_json FROM activity_evaluations WHERE activity_id=? AND is_current=1", (ids[2],))
    assert json.loads(saved_w["output_json"])["ai_review"]["headline"] == "AI 批量私教点评 #3"


def test_only_locked_review_can_see_advice_published_before_start(store, tmp_path):
    ids = seed(store, tmp_path, 2)
    spy = InspectingExecutor()
    manager = TaskManager(store, None, None, Engine(store, spy))

    def score_one(identity):
        task_id = manager.submit("single")["task_id"]
        manager.engine.score(Context(manager, task_id), "single", [identity], {})
        return store.one("SELECT scoring_run_id FROM background_tasks WHERE task_id=?", (task_id,))["scoring_run_id"]

    previous = score_one(ids[0])
    store.update("ai", {"collaboration_mode": "algo_score_ai_review"})
    score_one(ids[1])
    assert spy.prompts[-1]["data"]["last_coach_suggestion"] is None  # Backfill took place after both runs.
    with store.write() as conn:
        conn.execute("UPDATE activity_evaluations SET created_at='2025-06-01T02:15:00+00:00' WHERE scoring_run_id=?",
                     (previous,))
        conn.execute("UPDATE scoring_runs SET published_at='2025-06-01T02:16:00+00:00' WHERE scoring_run_id=?",
                     (previous,))
    score_one(ids[1])
    memory = spy.prompts[-1]["data"]["last_coach_suggestion"]
    assert memory["activity_id"] == ids[0] and memory["published_at"] < spy.prompts[-1]["data"]["start_time_utc"]
    assert memory["scoring_weight"] == 0 and memory["reference_weight"] == "very_low"
    store.update("ai", {"collaboration_mode": "algo_anchored"})
    score_one(ids[1])
    assert spy.prompts[-1]["data"]["last_coach_suggestion"] is None


@pytest.mark.parametrize("legacy_metrics", [False, True])
def test_fit_workout_targets_reach_scoring_input(store, tmp_path, legacy_metrics):
    path = tmp_path / "workout.fit"
    path.write_bytes(make_fit(workout=True))
    identity, _ = ingest(store, path, {}, "garmin_zip")
    if legacy_metrics:
        with store.write() as conn:
            conn.execute("UPDATE activity_metrics SET metrics_json=json_remove(metrics_json, '$.workout_steps', '$.workout_name')")
    spy = InspectingExecutor()
    manager = TaskManager(store, None, None, Engine(store, spy))
    tid = manager.submit("single")["task_id"]
    manager.engine.score(Context(manager, tid), "single", [identity], {})
    metrics = spy.prompts[-1]["data"]["metrics"]
    assert metrics["workout_name"] == "Threshold"
    step, = metrics["workout_steps"]
    assert step["duration_time"] == {"value": 600, "unit": "s"}
    assert step["target_hr_zone"] == 4


def test_scoring_prompt_includes_target_and_measured_paces(store, tmp_path):
    identity, = seed(store, tmp_path, 1)
    record = store.one("SELECT metrics_json FROM activity_metrics WHERE activity_id=?", (identity,))
    metrics = json.loads(record["metrics_json"])
    metrics["workout_steps"] = [
        {"custom_target_speed_low": {"value": 3.5, "unit": "m/s"},
         "custom_target_speed_high": {"value": 3.777, "unit": "m/s"}},
        {"custom_target_speed_low": {"value": 3.5, "unit": "unknown"}},
        {"target_hr_zone": 4},
    ]
    metrics["workout_blocks"] = [{"avg_speed_m_s": speed} for speed in (3.741, 3.790, 3.689, 0, None)]
    metrics["mmp_gap_speed_m_s"] = {"600": 3.741}
    with store.write() as conn:
        conn.execute("UPDATE activity_metrics SET metrics_json=? WHERE activity_id=?", (dump(metrics), identity))
    spy = InspectingExecutor()
    manager = TaskManager(store, None, None, Engine(store, spy))
    tid = manager.submit("single")["task_id"]
    manager.engine.score(Context(manager, tid), "single", [identity], {})
    sent = spy.prompts[-1]["data"]["metrics"]
    target, unknown_unit, heart_rate = sent["workout_steps"]
    assert (target["target_pace_fast_fmt"], target["target_pace_slow_fmt"]) == ("4:25/km", "4:46/km")
    assert target["custom_target_speed_high"]["value"] == 3.777
    assert "target_pace_slow_fmt" not in unknown_unit and heart_rate == {"target_hr_zone": 4}
    assert [b["avg_pace_fmt"] for b in sent["workout_blocks"]] == ["4:27/km", "4:24/km", "4:31/km", None, None]
    assert sent["mmp_gap_pace_fmt"] == {"600": "4:27/km"}


def test_pure_ai_omits_algo_baseline_and_settings_api_persists_mode(tmp_path):
    app = create_app(tmp_path / "data")
    store = app.state.store
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Default is algo_anchored
        assert client.get("/api/v1/settings").json()["ai"]["collaboration_mode"] == "algo_anchored"
        # Invalid mode rejected
        assert client.put("/api/v1/settings/ai", json={"collaboration_mode": "unknown"}).status_code == 422
        # Valid update persists
        assert client.put("/api/v1/settings/ai", json={"collaboration_mode": "pure_ai"}).status_code == 200
        assert client.get("/api/v1/settings").json()["ai"]["collaboration_mode"] == "pure_ai"

    seed(store, tmp_path, 1)
    insp = InspectingExecutor()
    manager = TaskManager(store, None, None, Engine(store, insp))
    tid = manager.submit("full_replay")["task_id"]
    manager.engine.score(Context(manager, tid), "full_replay", None, {})
    assert "algo_baseline" not in insp.prompts[0]["data"]
    assert "precomputed_facts" in insp.prompts[0]["data"]
    assert FakeExecutor is not None
