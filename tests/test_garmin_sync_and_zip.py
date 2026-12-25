import json
import time
from datetime import UTC, datetime

import httpx
import pytest
from conftest import START, FakeExecutor, export_zip, make_fit, make_zip, seed

from chasqui.config import PublicError
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.garmin.dedup import ingest
from chasqui.garmin.password_auth import PasswordAuth
from chasqui.garmin.personal_api import LIST, TOKEN, PersonalAPI
from chasqui.garmin.zip_importer import SummaryIndex, entries
from chasqui.scoring.engine import Engine
from chasqui.server.task_manager import Context, TaskManager


def test_auth_cache_and_breaker(store):
    calls = []

    def handle(request):
        calls.append(request.url.path)
        if request.url.path == TOKEN:
            assert request.headers["Authorization"] == "ApiKey secret-example"
            return httpx.Response(200, text="opaque-test-token")
        assert request.headers["Authorization"] == "Bearer opaque-test-token"
        if len(calls) > 2:
            return httpx.Response(429, headers={"Retry-After": "360"})
        return httpx.Response(200, json=[])

    store.files.save_secret("garmin_key", "secret-example")
    client = PersonalAPI(store, httpx.MockTransport(handle))
    assert client.page(0) == []
    with pytest.raises(PublicError):
        client.page(0)
    with pytest.raises(PublicError):
        client.page(0)
    assert calls == [TOKEN, LIST, LIST]
    assert store.get("garmin_gate")["until"] >= time.time() + 350
    assert store.files.secrets.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("zip_first", [True, False])
def test_nested_cross_source(store, tmp_path, zip_first, request):
    path = tmp_path / "pack.zip"
    path.write_bytes(export_zip())
    index = SummaryIndex(path, tmp_path)
    request.addfinalizer(index.resources.close)
    for name, fit in entries(path, tmp_path, "fit"):
        try:
            parsed = read_fit(fit)
        except NotRunning:
            continue
        summary = index.match(name, parsed)
        api = {
            "activityId": 123456,
            "activityType": {"typeKey": "running"},
            "activityName": "六月晨跑",
            "startTimeGMT": START,
            "distance": 10200,
            "duration": 3600,
        }
        pairs = [("garmin_zip", summary), ("garmin_personal_api", api)]
        for source, item in pairs if zip_first else reversed(pairs):
            ingest(store, fit, item, source, parsed)
    rows = store.rows("SELECT * FROM activities")
    assert len(rows) == 1 and rows[0]["calibrated_distance_m"] == 10200
    assert json.loads(rows[0]["summary_json"])["duration_s"] == 3600


def test_distinct_and_conflict_and_short(store, tmp_path):
    seed(store, tmp_path, 2)
    path = tmp_path / "other.fit"
    path.write_bytes(make_fit(variant=2))
    _, state = ingest(store, path, {"activityId": 99999}, "garmin_zip")
    assert state == "conflict"
    path.write_bytes(make_fit(start=START + 86400, duration=120, distance=1000))
    assert ingest(store, path, {}, "garmin_zip")[1] == "ignored_short"
    assert store.one("SELECT count(*) n FROM activities")["n"] == 4


def test_full_then_incremental_only_one_list_call_and_changed_summary(store):
    stamp = int(datetime.now(UTC).timestamp()) - 7200
    summary = {
        "activityId": 654321,
        "activityType": {"typeKey": "running"},
        "startTimeGMT": stamp,
        "activityName": "初次",
        "distance": 10000,
        "duration": 3600,
    }
    calls = []

    def upstream(request):
        path = request.url.path
        calls.append(path)
        if path == TOKEN:
            return httpx.Response(200, text="opaque")
        if path == LIST:
            return httpx.Response(200, json=[summary])
        if path.startswith("/activity-service"):
            return httpx.Response(
                200, json={"activityId": 654321, "summaryDTO": {"distance": summary["distance"]}}
            )
        return httpx.Response(200, content=make_zip({"raw.fit": make_fit(start=stamp)}))

    store.files.save_secret("garmin_key", "test")
    store.update("feishu", {"mode": "app_bot"})
    manager = TaskManager(
        store, PersonalAPI(store, httpx.MockTransport(upstream)), None, Engine(store, FakeExecutor())
    )

    def run(kind):
        identity = manager.submit(kind)["task_id"]
        row = store.one("SELECT * FROM background_tasks WHERE task_id=?", (identity,))
        message = manager.execute(Context(manager, identity), row)
        with store.write() as conn:
            manager.transition(conn, identity, "completed", message)

    run("full_sync")
    assert store.one("SELECT count(*) n FROM notification_outbox WHERE card_type='backfill_summary'")["n"] == 1
    calls.clear()
    run("incremental")
    assert calls == [LIST]
    summary["distance"] = 10500
    summary["activityName"] = "改名"
    run("incremental")
    row = store.one("SELECT * FROM activities")
    assert row["title"] == "改名" and row["calibrated_distance_m"] == 10500
    assert store.one("SELECT count(*) n FROM activities")["n"] == 1
    assert not any("download" in url for url in calls)
    assert store.one("SELECT count(*) n FROM notification_outbox")["n"] == 1


@pytest.mark.parametrize("status", [401, 403])
def test_revoked_key_never_retries(store, status):
    store.files.save_secret("garmin_key", "test")
    calls = []

    def revoked(request):
        calls.append(request.url.path)
        return httpx.Response(status)

    client = PersonalAPI(store, httpx.MockTransport(revoked))
    for _ in range(2):
        with pytest.raises(PublicError):
            client.page(0)
    assert store.get("garmin_gate")["invalid"] and calls == [TOKEN]


def test_mfa_and_passwordless_restart(store, monkeypatch):
    from pathlib import Path

    credentials = []

    class StubGarmin:
        def __init__(self, email=None, password=None, **kwargs):
            credentials.append((email, password))
            self.client = self

        def login(self, folder):
            return "needs_mfa", {"challenge": "opaque"}

        def resume_login(self, state, code):
            assert state == {"challenge": "opaque"} and code == "111111"

        def dump(self, folder):
            (Path(folder) / "session").write_text("stored-token")

        def load(self, folder):
            assert (Path(folder) / "session").read_text() == "stored-token"

    monkeypatch.setattr("chasqui.garmin.password_auth.Garmin", StubGarmin)
    adapter = PasswordAuth(store)
    ticket = adapter.login("runner", "never-store-password")["session_id"]
    assert adapter.mfa(ticket, "111111")["status"] == "authorized"
    PasswordAuth(store).session()
    assert credentials == [("runner", "never-store-password"), (None, None), (None, None)]
    assert all(
        b"never-store-password" not in path.read_bytes()
        for path in store.files.root.rglob("*")
        if path.is_file()
    )
