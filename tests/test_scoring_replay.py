import json

import pytest
from conftest import FakeExecutor, evaluation, seed

from chasqui.scoring.engine import Engine
from chasqui.server.task_manager import Context, Paused, TaskManager


def prepare(store, kind="full_replay", params=None):
    fake = FakeExecutor()
    manager = TaskManager(store, None, None, Engine(store, fake))
    identity = manager.submit(kind, params)["task_id"]
    return fake, manager, Context(manager, identity)


def test_causal_freeze_resume_publish(store, tmp_path, monkeypatch):
    ids = seed(store, tmp_path, 4)
    fake, manager, ctx = prepare(store)
    manager.engine.score(ctx, "full_replay", None, {})
    first = store.one("SELECT scoring_run_id FROM scoring_runs")["scoring_run_id"]
    second = Context(manager, manager.submit("full_replay")["task_id"])
    fake.calls.clear()

    def interrupt_after_two(stage, message, done=0, total=0):
        if done == 2:
            raise Paused()

    with monkeypatch.context() as patch:
        patch.setattr(second, "event", interrupt_after_two)
        with pytest.raises(Paused):
            manager.engine.score(second, "full_replay", None, {})
    assert [key for _, key in fake.calls] == ids[:2]
    assert (
        store.one(
            "SELECT count(*) n FROM activity_evaluations WHERE is_current=1 AND scoring_run_id=?", (first,)
        )["n"]
        == 4
    )
    store.update("ai", {"active": "codex"})
    seed(store, tmp_path, 5)
    fake.fail_at = None
    fake.calls.clear()
    manager.engine.score(second, "full_replay", None, {})
    assert fake.calls == [("llm_api", ids[2]), ("llm_api", ids[3])]
    assert (
        store.one(
            "SELECT count(*) n FROM activity_evaluations WHERE is_current=1 AND scoring_run_id=?", (first,)
        )["n"]
        == 0
    )
    current = store.rows("SELECT road_ability_score FROM ability_snapshots WHERE is_current=1 ORDER BY rowid")
    assert [row["road_ability_score"] for row in current] == [60, 60.5, 61, 61.5]


def test_window_and_historical_score_rebuilds_successors(store, tmp_path):
    ids = seed(store, tmp_path, 10)
    fake, manager, ctx = prepare(store)
    manager.engine.score(ctx, "full_replay", None, {"granularity": "window_batch", "window_size": 5})
    assert [identity for _, identity in fake.calls] == ids
    ctx = Context(
        manager, manager.submit("single", {"activity_id": ids[2], "recalibrate_fit": True})["task_id"]
    )
    row = store.one("SELECT * FROM background_tasks WHERE task_id=?", (ctx.task_id,))
    fake.calls.clear()
    manager.execute(ctx, row)
    manager.drain_ai()
    assert fake.calls == [("llm_api", aid) for aid in ids[2:]]
    latest = store.one("SELECT * FROM scoring_runs ORDER BY rowid DESC")
    assert json.loads(latest["frozen_activity_ids_json"]) == ids[2:]
    assert store.rows("SELECT activity_id FROM scoring_calibrations") == [{"activity_id": ids[2]}]
    assert store.one("SELECT count(*) n FROM activity_metrics WHERE is_current=1")["n"] == 10


def test_invalid_window_retries_without_partial_curve(store, tmp_path):
    ids = seed(store, tmp_path, 5)
    store.update(
        "ai",
        {
            "collaboration_mode": "algo_score_ai_review",
            "providers": {"llm_api": {"retries": 2, "cooldown_s": 0}},
        },
    )
    fake, manager, ctx = prepare(store)

    def reorder(name, config, prompt, schema, **kwargs):
        items = json.loads(prompt)["data"]["ordered_activities"]
        fake.calls.extend((name, item["activity_id"]) for item in items)
        return schema.model_validate(
            {
                "items": [
                    {"activity_id": item["activity_id"], "ai_review": evaluation()["ai_review"]}
                    for item in reversed(items)
                ]
            }
        )

    fake.call = reorder
    manager.engine.score(ctx, "full_replay", None, {"granularity": "window_batch", "window_size": 5})
    assert [identity for _, identity in fake.calls] == ids * 3
    assert store.one("SELECT count(*) n FROM activity_evaluations WHERE ai_provider='llm_api'")["n"] == 0
    assert store.one("SELECT count(*) n FROM ability_snapshots WHERE is_current=1")["n"] == len(ids)
    assert {row["status"] for row in store.rows("SELECT status FROM activities")} == {"review_missing"}


@pytest.mark.parametrize("have_archive", [True, False])
def test_replay_never_sends_stale_split_paces_to_ai(store, tmp_path, have_archive):
    (activity_id,) = seed(store, tmp_path)
    sql = "SELECT metrics_json FROM activity_metrics WHERE activity_id=? AND is_current=1"
    original = json.loads(store.one(sql, (activity_id,))["metrics_json"])
    with store.write() as conn:
        conn.execute(
            """UPDATE activity_metrics SET metrics_json=json_remove(
                 json_set(metrics_json, '$.splits[0].pace_s_km', 111), '$.splits_version')
               WHERE activity_id=? AND is_current=1""",
            (activity_id,),
        )
        if not have_archive:
            conn.execute(
                "UPDATE activities SET full_series_path=NULL, raw_fit_path='raw_fit/missing.fit' WHERE activity_id=?",
                (activity_id,),
            )
    fake, manager, ctx = prepare(store, "single", {"activity_id": activity_id})
    delegate = fake.call
    sent = []

    def inspect(name, config, prompt, schema, *, context=None):
        sent.append(json.loads(prompt)["data"]["metrics"]["splits"])
        return delegate(name, config, prompt, schema, context=context)

    fake.call = inspect
    manager.engine.score(ctx, "single", [activity_id], {})
    manager.drain_ai()
    assert sent == [original["splits"] if have_archive else []]
