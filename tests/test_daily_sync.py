import json
from datetime import UTC, datetime

import httpx
import pytest
from conftest import FakeExecutor, make_fit

from chasqui.feishu.ws_listener import Listener
from chasqui.garmin.dedup import ingest
from chasqui.garmin.password_auth import PasswordAuth
from chasqui.garmin.personal_api import LIST, TOKEN, PersonalAPI
from chasqui.scoring.engine import Engine
from chasqui.server.scheduler import Scheduler
from chasqui.server.task_manager import Context, Paused, TaskManager


@pytest.mark.parametrize("trigger", ["timer", "feishu"])
def test_daily_sync_only_processes_unseen_runs_in_trigger_window(store, tmp_path, monkeypatch, trigger):
    end = datetime(2026, 5, 1, 16, 30, tzinfo=UTC)  # 00:30 on May 2 in Shanghai
    until = int(end.timestamp())
    since = until - 86400
    store.files.save_secret("garmin_key", "test")
    store.update("sync", {"enabled": True, "quiet_start": "00:00", "quiet_end": "00:00",
                          "lookback_days": 90, "notify_changed": True})
    store.update("feishu", {"mode": "app_bot", "allowlist": ["tester"], "ws_enabled": True})
    fit = tmp_path / "existing.fit"
    fit.write_bytes(make_fit(start=since + 500))
    pending, _ = ingest(store, fit, {"activityId": 100, "activityName": "原始记录"}, "garmin_zip")
    fit.write_bytes(make_fit(start=since + 700))
    unlabelled, _ = ingest(store, fit, {}, "garmin_zip")
    runs = [
        {"activityId": 90, "startTimeGMT": until + 1},
        {"activityId": 200, "startTimeGMT": until},
        {"activityId": 100, "startTimeGMT": since + 500, "activityName": "已改名", "duration": -10},
        {"activityId": 101, "startTimeGMT": since + 700},
        {"activityId": 91, "startTimeGMT": since - 1},
        {"activityId": 92},
        {"activityID": 201, "summaryDTO": {"startTimeGMT": since}},
    ]
    calls = []

    def upstream(request):
        path = request.url.path
        calls.append(path)
        if path == TOKEN:
            return httpx.Response(200, text="token")
        if path == LIST:
            assert request.url.params["startDate"] == "2026-05-01"
            assert request.url.params["endDate"] == "2026-05-02"
            assert request.url.params["activityType"] == "running"
            return httpx.Response(200, json=runs)
        identity = int(path.rsplit("/", 1)[-1])
        assert identity in (101, 200, 201)
        if path.startswith("/activity-service/"):
            return httpx.Response(200, json={"activityId": identity})
        stamp = {101: since + 700, 200: until, 201: since}[identity]
        return httpx.Response(200, content=make_fit(start=stamp))

    executor = FakeExecutor()
    manager = TaskManager(store, PersonalAPI(store, httpx.MockTransport(upstream)), None, Engine(store, executor))
    monkeypatch.setattr(Context, "sleep", lambda self, delay: None)
    if trigger == "timer":
        Scheduler(store, manager).tick()
    else:
        Listener(store, manager).receive("tester", "message-1", "event-1", "同步")
    row = store.one("SELECT * FROM background_tasks")
    assert json.loads(row["params_json"])["new_only"] is True

    def run(row):
        # The first run is queued; both attempts must use its original trigger instant.
        with store.write() as conn:
            conn.execute("UPDATE background_tasks SET created_at=? WHERE task_id=?",
                         (end.isoformat(), row["task_id"]))
        row = store.one("SELECT * FROM background_tasks WHERE task_id=?", (row["task_id"],))
        manager._run_row(row)
        assert store.one("SELECT status FROM background_tasks WHERE task_id=?", (row["task_id"],))["status"] == "completed"

    run(row)
    assert store.one("SELECT title,status FROM activities WHERE activity_id=?", (pending,)) == {
        "title": "原始记录", "status": "pending_ai"}
    assert store.one("SELECT garmin_activity_id,status FROM activities WHERE activity_id=?", (unlabelled,)) == {
        "garmin_activity_id": "101", "status": "pending_ai"}
    # Phase 1: local algorithm immediately publishes scores and marks new runs as ai_evaluating
    local_scored = store.rows(
        "SELECT a.garmin_activity_id, a.status, e.ai_provider FROM activity_evaluations e "
        "JOIN activities a USING(activity_id) WHERE e.is_current=1"
    )
    assert {s["garmin_activity_id"] for s in local_scored} == {"200", "201"}
    assert all(s["status"] == "ai_evaluating" and s["ai_provider"] == "local_algo" for s in local_scored)
    assert len(executor.calls) == 0

    # Phase 2: async AI worker refines the two runs serially and transitions them to ready
    assert len(manager.drain_ai()) == 1
    scored = store.rows(
        "SELECT a.garmin_activity_id, a.status, e.ai_provider FROM activity_evaluations e "
        "JOIN activities a USING(activity_id) WHERE e.is_current=1"
    )
    assert {s["garmin_activity_id"] for s in scored} == {"200", "201"} and len(scored) == 2
    assert all(s["status"] == "ready" and s["ai_provider"] == "llm_api" for s in scored)
    assert len(executor.calls) == 2

    calls.clear()
    runs[1]["distance"] = -100  # Even a changed/invalid remote summary for a published run is skipped by ID.
    repeat = manager.submit("incremental", {"new_only": True})["task_id"]
    run({"task_id": repeat})
    assert calls == [LIST] and len(executor.calls) == 2
    assert store.one("SELECT scoring_run_id FROM background_tasks WHERE task_id=?", (repeat,))["scoring_run_id"] is None


def test_interrupted_new_insert_is_scored_by_original_task(store, monkeypatch):
    stamp = int(datetime.now(UTC).timestamp()) - 60
    calls = []

    def upstream(request):
        path = request.url.path
        calls.append(path)
        if path == TOKEN:
            return httpx.Response(200, text="token")
        if path == LIST:
            return httpx.Response(200, json=[{"activityId": 321, "startTimeGMT": stamp}])
        if path.startswith("/activity-service/"):
            return httpx.Response(200, json={"activityId": 321})
        return httpx.Response(200, content=make_fit(start=stamp))

    store.files.save_secret("garmin_key", "test")
    executor = FakeExecutor()
    manager = TaskManager(store, PersonalAPI(store, httpx.MockTransport(upstream)), None, Engine(store, executor))
    job = manager.submit("incremental", {"new_only": True})["task_id"]
    # Web refreshes can inspect changes and therefore cannot join the daily import.
    assert manager.submit("incremental")["task_id"] != job
    ctx = Context(manager, job)
    task_sql = "SELECT * FROM background_tasks WHERE task_id=?"
    with monkeypatch.context() as patch:
        collect = manager.collect

        def interrupt(*args, **kwargs):
            collect(*args, **kwargs)
            raise Paused()

        patch.setattr(manager, "collect", interrupt)
        with pytest.raises(Paused):
            manager.execute(ctx, store.one(task_sql, (job,)))
    calls.clear()
    row = store.one(task_sql, (job,))
    checkpoint = json.loads(row["cursor_json"])
    assert checkpoint["page_index"] == 1 and len(checkpoint["ids"]) == 1
    manager.execute(ctx, row)
    manager.drain_ai()
    assert not calls and [identity for _, identity in executor.calls] == checkpoint["ids"]


def test_password_sync_pages_use_garmin_date_filters(store, monkeypatch):
    class Garmin:
        garmin_connect_activities = LIST

        def connectapi(self, path, *, params):
            assert path == LIST
            assert params == {"start": 50, "limit": 50, "activityType": "running",
                              "startDate": "2026-05-01", "endDate": "2026-05-02"}
            return []

    client = PasswordAuth(store)
    monkeypatch.setattr(client, "session", Garmin)
    assert client.page(50, 50, start_date="2026-05-01", end_date="2026-05-02") == []
