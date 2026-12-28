import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from conftest import FakeExecutor, export_zip
from fastapi.testclient import TestClient

from chasqui.config import MASK
from chasqui.db.repositories import enqueue_card
from chasqui.feishu.sender import Outbox
from chasqui.feishu.ws_listener import Listener
from chasqui.server.app import create_app
from chasqui.server.task_manager import TaskManager


def test_outbox_uncertain_no_duplicate(store):
    store.update(
        "feishu",
        {
            "mode": "webhook",
            "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/test",
            "signing_secret": "synthetic",
        },
    )
    with store.write() as conn:
        for _ in range(2):
            enqueue_card(conn, "one", "test", "webhook", {"title": "测试"})

    def ambiguous(request):
        body = json.loads(request.content)
        assert body["sign"] and body["timestamp"] and body["card"]["schema"] == "2.0"
        raise httpx.ReadTimeout("simulated", request=request)

    sender = Outbox(store, httpx.MockTransport(ambiguous))
    assert sender.send_one() and not sender.send_one()
    row = store.one("SELECT * FROM notification_outbox")
    assert row["status"] == "uncertain" and row["attempt_count"] == 1


def test_feishu_dedup_lock_and_allowlist(store):
    store.files.save_secret("garmin_key", "test-key")
    manager = TaskManager(store, None, None, None)
    listener = Listener(store, manager)
    store.update("feishu", {"mode": "app_bot", "allowlist": ["authorized"], "ws_enabled": True})
    listener.receive("other", "bad", "bad", "同步")
    listener.receive("authorized", "one", "first", " Sync ")
    listener.receive("authorized", "one", "first", " Sync ")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: manager.submit("incremental", {"new_only": True}), range(6)))
    assert len({item["task_id"] for item in results}) == 1
    assert store.one("SELECT count(*) n FROM background_tasks")["n"] == 1
    assert store.one("SELECT count(*) n FROM feishu_event_dedup")["n"] == 1
    assert store.one("SELECT count(*) n FROM notification_outbox")["n"] == 1


def test_web_zip_to_baseline_sse_and_privacy(tmp_path):
    app = create_app(tmp_path / "data")
    app.state.manager.engine.executor = FakeExecutor()
    with TestClient(app, base_url="http://localhost") as client:
        assert client.put(
            "/api/v1/settings/ai",
            json={"providers": {"llm_api": {"api_key": "private-test-key", "model": "test", "cooldown_s": 0}}},
        ).is_success
        public = client.get("/api/v1/settings").json()["ai"]
        assert public["providers"]["llm_api"]["api_key"] == MASK
        client.put("/api/v1/settings/ai", json=public).raise_for_status()
        ref = app.state.store.settings("ai")["providers"]["llm_api"]["api_key"]
        assert app.state.store.files.secret(ref) == "private-test-key"
        assert (
            client.post("/api/v1/sync/full", headers={"Origin": "https://example.invalid"}).status_code == 403
        )
        response = client.post(
            "/api/v1/imports/zip", content=export_zip(), headers={"Content-Type": "application/zip"}
        )
        assert response.status_code == 202, response.text
        identity = response.json()["task_id"]
        for _ in range(120):
            task = client.get("/api/v1/tasks/" + identity).json()
            if task["status"] not in ("queued", "running"):
                break
            time.sleep(0.05)
        assert task["status"] == "completed", task
        # Wait for the spawned async ai_refine task to finish updating score & baseline
        for _ in range(120):
            all_tasks = client.get("/api/v1/tasks").json()
            ai_tasks = [t for t in all_tasks if t["task_type"] == "ai_refine"]
            if ai_tasks and all(t["status"] not in ("queued", "running") for t in ai_tasks):
                break
            time.sleep(0.05)
        assert ai_tasks and ai_tasks[0]["status"] == "completed", ai_tasks
        bootstrap = client.get("/api/v1/bootstrap").json()
        assert bootstrap["activity_count"] == 1 and bootstrap["latest"]["road_ability_score"] == 60
        assert bootstrap["baseline"]["headline"] == "基线"
        activity = client.get("/api/v1/activities").json()[0]
        assert activity["calibrated_distance_m"] == 10200 and activity["single_quality_score"] == 85
        assert activity["status"] == "ready"
        full = client.get(f"/api/v1/tasks/{identity}/events").text
        numbers = [int(line[4:]) for line in full.splitlines() if line.startswith("id: ")]
        assert numbers == sorted(set(numbers)) and len(numbers) > 2
        resumed = client.get(
            f"/api/v1/tasks/{identity}/events", headers={"Last-Event-ID": str(numbers[-2])}
        ).text
        assert f"id: {numbers[-1]}\n" in resumed and f"id: {numbers[-2]}\n" not in resumed
        assert "private-test-key" not in full + client.get("/api/v1/diagnostics").text
        assert "position_lat" not in full and "samples" not in full


def test_interrupted_task_requires_explicit_resume(store):
    manager = TaskManager(store, None, None, None)
    identity = manager.submit("full_replay")["task_id"]
    with store.write() as conn:
        manager.transition(conn, identity, "running", "started")
    manager.start()
    try:
        state = store.one("SELECT status FROM background_tasks WHERE task_id=?", (identity,))["status"]
        assert state == "interrupted"
        assert store.one("SELECT max(event_id) n FROM task_events")["n"] >= 3
        manager.control(identity, "cancel")
        assert (
            store.one("SELECT status FROM background_tasks WHERE task_id=?", (identity,))["status"]
            == "cancelled"
        )
    finally:
        manager.stop()
