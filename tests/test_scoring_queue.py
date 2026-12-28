import json
import sqlite3
import threading
from datetime import UTC, datetime

import pytest
from conftest import START, make_fit, seed
from test_ai_synergy import InspectingExecutor

from chasqui.ai.schemas import ReviewOnlyOutput
from chasqui.garmin.dedup import ingest
from chasqui.scoring.engine import Engine
from chasqui.server.scheduler import Scheduler
from chasqui.server.task_manager import Context, TaskManager


def current(store, aid):
    row = store.one(
        """SELECT a.status,e.ai_provider,e.output_json FROM activities a JOIN activity_evaluations e USING(activity_id)
           WHERE a.activity_id=? AND e.is_current=1""",
        (aid,),
    )
    return row["status"], row["ai_provider"], json.loads(row["output_json"])


def execute(manager, task_id):
    task = manager.store.one("SELECT * FROM background_tasks WHERE task_id=?", (task_id,))
    manager._run_row(task)


@pytest.mark.parametrize("disable", [False, True])
def test_pending_trail_review_uses_published_numbers_and_live_local_only_switch(store, tmp_path, disable):
    store.update("ai", {"collaboration_mode": "algo_score_ai_review"})
    fit = tmp_path / "trail.fit"
    fit.write_bytes(make_fit(distance=15000, duration=5700))
    aid, _ = ingest(
        store,
        fit,
        {
            "activityId": 71094,
            "activityName": "合成越野",
            "activityType": {"typeKey": "trail_running"},
            "startTimeGMT": datetime.fromtimestamp(START, UTC).isoformat(),
            "distance": 15000,
            "duration": 5700,
        },
        "garmin_personal_api",
    )
    spy = InspectingExecutor()
    manager = TaskManager(store, None, None, Engine(store, spy))
    execute(manager, manager.submit("single", {"activity_id": aid})["task_id"])
    initial = current(store, aid)[2]
    assert initial["single_scores"]["itra_score"]["estimate_method"] == "wr_v2"
    store.update(
        "ai",
        {
            "itra_score_model": "legacy",
            "providers": {"local_algo": {"model": "speed_focus"}},
            "collaboration_mode": "local_only" if disable else "algo_score_ai_review",
        },
    )
    manager.drain_ai()
    status, provider, final = current(store, aid)
    assert status == "ready"
    assert provider == ("local_algo" if disable else "llm_api")
    assert spy.schemas == ([] if disable else [ReviewOnlyOutput])
    assert {**final, "ai_review": initial["ai_review"]} == initial


def test_attempt_budget_survives_interruption_and_releases_next_activity(store, tmp_path):
    a, b = seed(store, tmp_path, 2)
    store.update("ai", {"providers": {"llm_api": {"retries": 2, "cooldown_s": 0}}})
    store.update("feishu", {"mode": "app_bot"})
    calls = []

    class InterruptedProvider(InspectingExecutor):
        def call(self, name, config, prompt, schema, *, context=None):
            aid = json.loads(prompt)["data"]["activity_id"]
            calls.append(aid)
            if len(calls) == 1:
                raise SystemExit("simulate process exit during request")
            if aid == a and schema is not ReviewOnlyOutput:
                raise ValueError("unavailable")
            return super().call(name, config, prompt, schema, context=context)

    spy = InterruptedProvider()
    manager = TaskManager(store, None, None, Engine(store, spy))
    parent = manager.submit("incremental")["task_id"]
    manager.engine.score(Context(manager, parent), "incremental", [b, a], {"silent": [b]})
    with pytest.raises(SystemExit):
        manager.drain_ai()
    child = store.one("SELECT task_id FROM background_tasks WHERE task_type='ai_refine'")["task_id"]
    restarted = TaskManager(store, None, None, Engine(store, spy))
    execute(restarted, child)
    assert calls == [a, a, a, b]
    assert current(store, a)[:2] == ("review_missing", "local_algo")
    assert current(store, b)[:2] == ("ready", "llm_api")
    before_a, before_b = current(store, a)[2], current(store, b)[2]
    assert (
        spy.prompts[-1]["data"]["prior"]["road_ability_score"]
        == before_a["overall_scores_update"]["road_ability_score"]
    )
    with store.write() as conn:
        restarted.transition(conn, parent, "completed", "done")
    Scheduler(store, restarted).compensate()
    assert restarted.drain_ai() == []
    tid = restarted.retry_review(a)["task_id"]
    assert restarted.retry_review(a) == {"task_id": tid, "joined": True}
    restarted.drain_ai()
    now_a = current(store, a)[2]
    assert now_a["ai_review"] != before_a["ai_review"]
    assert {**now_a, "ai_review": before_a["ai_review"]} == before_a
    assert current(store, b)[2] == before_b
    assert store.rows("SELECT activity_id FROM notification_outbox WHERE card_type='single_run'") == [
        {"activity_id": a}
    ]


def test_atomic_handoff_and_superseded_cancellation(store, tmp_path, monkeypatch):
    (aid,) = seed(store, tmp_path)
    manager = TaskManager(store, None, None, Engine(store, InspectingExecutor()))
    parent = manager.submit("single", {"activity_id": aid})["task_id"]
    with monkeypatch.context() as patch:

        def unavailable(*args):
            raise sqlite3.OperationalError("simulated queue insertion failure")

        patch.setattr(manager, "insert", unavailable)
        execute(manager, parent)
    assert store.one("SELECT count(*) n FROM activity_evaluations WHERE is_current=1")["n"] == 0
    assert not store.rows("SELECT task_id FROM background_tasks WHERE task_type='ai_refine'")
    manager.control(parent, "resume")
    execute(manager, parent)
    old = store.one("SELECT task_id FROM background_tasks WHERE task_type='ai_refine'")["task_id"]
    execute(manager, manager.submit("single", {"activity_id": aid})["task_id"])
    manager.control(old, "cancel")
    assert current(store, aid)[0] == "ai_evaluating"
    manager.drain_ai()
    assert current(store, aid)[:2] == ("ready", "llm_api")


def test_live_replay_waits_for_active_ai_and_can_be_queued(store, tmp_path):
    (aid,) = seed(store, tmp_path)
    entered, release, replay = threading.Event(), threading.Event(), threading.Event()

    class Gate(InspectingExecutor):
        def call(self, name, config, prompt, schema, *, context=None):
            if context["purpose"] == "single":
                entered.set()
                assert release.wait(6)
            else:
                replay.set()
            return super().call(name, config, prompt, schema, context=context)

    manager = TaskManager(store, None, None, Engine(store, Gate()))
    manager.start()
    try:
        manager.submit("single", {"activity_id": aid})
        assert entered.wait(4)
        tid = manager.submit("full_replay")["task_id"]
        assert not replay.wait(0.3)
        assert store.one("SELECT status FROM background_tasks WHERE task_id=?", (tid,))["status"] == "queued"
        release.set()
        assert replay.wait(4)
    finally:
        release.set()
        manager.stop()


def test_historical_numeric_change_recomputes_deltas_atomically(store, tmp_path):
    a, b = seed(store, tmp_path, 2)
    manager = TaskManager(store, None, None, Engine(store, InspectingExecutor()))
    execute(manager, manager.submit("full_replay")["task_id"])
    before = current(store, a)[2]["overall_scores_update"]

    class AdjustFirst(InspectingExecutor):
        def call(self, name, config, prompt, schema, *, context=None):
            result = super().call(name, config, prompt, schema, context=context)
            if json.loads(prompt)["data"]["activity_id"] == a:
                result.overall_scores_update.road_ability_score += 1
            else:
                assert current(store, a)[2]["overall_scores_update"] == before
            return result

    provider = AdjustFirst()
    manager.engine.executor = provider
    execute(manager, manager.submit("single", {"activity_id": a})["task_id"])
    final_a = current(store, a)[2]["overall_scores_update"]
    final_b = current(store, b)[2]["overall_scores_update"]
    assert final_a["road_ability_score"] == before["road_ability_score"] + 1
    assert [p["data"]["activity_id"] for p in provider.prompts] == [a, b]
    assert provider.prompts[1]["data"]["prior"]["road_ability_score"] == final_a["road_ability_score"]
    assert round(final_b["road_ability_score"] - final_a["road_ability_score"], 1) == final_b["road_delta"]


def test_upgrade_recovers_legacy_orphan_and_delivers_one_notification(store, tmp_path):
    (aid,) = seed(store, tmp_path)
    store.update("feishu", {"mode": "app_bot"})
    spy = InspectingExecutor()
    manager = TaskManager(store, None, None, Engine(store, spy))
    parent = manager.submit("incremental")["task_id"]
    manager.engine.score(Context(manager, parent), "incremental", [aid], {})
    # Model the old database between the two commits, with a published base and no AI task.
    with store.write() as conn:
        conn.execute(
            "DELETE FROM task_events WHERE task_id IN (SELECT task_id FROM background_tasks WHERE task_type='ai_refine')"
        )
        conn.execute("DELETE FROM background_tasks WHERE task_type='ai_refine'")
        manager.transition(conn, parent, "completed", "done")
        manager._recover_reviews(conn)
        manager._recover_reviews(conn)
    assert len(manager.drain_ai()) == 1
    assert current(store, aid)[:2] == ("ready", "llm_api")
    assert len(spy.prompts) == 1
    assert store.rows("SELECT activity_id FROM notification_outbox WHERE card_type='single_run'") == [
        {"activity_id": aid}
    ]


def test_switch_to_local_while_provider_fails_stops_retries(store, tmp_path):
    (aid,) = seed(store, tmp_path)
    store.update("ai", {"providers": {"llm_api": {"retries": 2, "cooldown_s": 0}}})
    calls = []

    class ToggleDuringCall:
        def call(self, name, config, prompt, schema, *, context=None):
            calls.append(name)
            store.update("ai", {"collaboration_mode": "local_only"})
            raise ValueError("provider unavailable")

    manager = TaskManager(store, None, None, Engine(store, ToggleDuringCall()))
    execute(manager, manager.submit("single", {"activity_id": aid})["task_id"])
    manager.drain_ai()
    assert calls == ["llm_api"]
    assert current(store, aid)[:2] == ("ready", "local_algo")
