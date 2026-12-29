import io
import json
import stat
import zipfile
from datetime import UTC, datetime

from conftest import START, make_fit
from fastapi.testclient import TestClient

from chasqui.ai.providers import Executor
from chasqui.config import Files, dump, now
from chasqui.db.repositories import Store
from chasqui.garmin.dedup import ingest
from chasqui.scoring.engine import Engine
from chasqui.server.app import create_app
from chasqui.server.backup import BackupService
from chasqui.server.task_manager import Context, TaskManager


def _seed_activity(
    store: Store,
    tmp_dir,
    *,
    activity_id: int,
    title: str,
    start_offset_s: int = 0,
    sport: int = 1,
) -> str:
    stamp = START + start_offset_s
    fit_path = tmp_dir / f"seed-{activity_id}.fit"
    fit_path.write_bytes(make_fit(start=stamp, distance=10000, duration=3300, hr=148, sport=sport))
    summary = {
        "activityId": activity_id,
        "activityName": title,
        "startTimeGMT": datetime.fromtimestamp(stamp, UTC).isoformat(),
        "distance": 10000.0,
        "duration": 3300.0,
        "activityType": {"typeKey": "running"},
    }
    identity, _ = ingest(store, fit_path, summary, "garmin_personal_api")
    return identity


def _seed_server_a(data_dir, tmp_dir):
    files = Files(data_dir)
    store = Store(files)
    act1_id = _seed_activity(store, tmp_dir, activity_id=200001, title="服务器A 间歇跑", start_offset_s=0)
    act2_id = _seed_activity(store, tmp_dir, activity_id=200002, title="服务器A 长距离", start_offset_s=86400)

    # Configure local_only and run real scoring so evaluations & snapshots exist
    ai_cfg = store.settings("ai")
    ai_cfg["collaboration_mode"] = "local_only"
    ai_cfg["active"] = "local_algo"
    store.put("ai", ai_cfg)

    profile = store.settings("profile")
    profile["max_hr"] = 192
    profile["rest_hr"] = 48
    profile["notes"] = "备战秋季半马"
    store.put("profile", profile)

    feishu = store.settings("feishu")
    feishu["mode"] = "bot"
    feishu["app_id"] = "cli_server_a"
    feishu["chat_id"] = "oc_server_a"
    store.put("feishu", feishu)

    manager = TaskManager(store, None, None, Engine(store, Executor(files)))
    tid = manager.submit("full_replay", {})["task_id"]
    manager.engine.score(Context(manager, tid), "full_replay", None, {})
    with store.write() as conn:
        conn.execute("UPDATE background_tasks SET status='completed' WHERE task_id=?", (tid,))

    # Insert a periodic report row
    with store.write() as conn:
        conn.execute(
            """INSERT INTO periodic_reports
            (report_id,report_type,period_key,revision,period_start,period_end,is_partial,status,
             ai_provider,ai_model,headline,summary_metrics_json,content_markdown,structured_json,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "rep_a_1",
                "weekly",
                "2025-W23",
                1,
                "2025-06-02",
                "2025-06-08",
                0,
                "ready",
                "local_algo",
                "balanced_v1",
                "服务器A 第23周训练复盘",
                dump({"run_count": 2, "total_distance_km": 20.0}),
                "# 周报正文",
                dump({"headline": "服务器A 第23周训练复盘", "summary": "节奏稳健"}),
                now(),
                now(),
            ),
        )

    # Secrets + Garmin session file
    files.save_secret("garmin_api_key", "gmn-secret-from-server-a")
    files.save_secret("llm_api_key", "sk-secret-from-server-a")
    files.save_secret("feishu_app_secret", "fs-secret-from-server-a")
    session_dir = files.root / "credentials" / "garmin_session"
    session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    session_file = session_dir / "oauth.json"
    session_file.write_text('{"token":"garmin-oauth-a"}')
    session_file.chmod(0o600)
    return act1_id, act2_id


def test_full_migration_roundtrip_preserves_data_and_target_web_auth(tmp_path):
    dir_a = tmp_path / "server_a"
    dir_b = tmp_path / "server_b"
    act1_id, act2_id = _seed_server_a(dir_a, tmp_path)

    # Server A enables its own web password
    app_a = create_app(dir_a)
    with TestClient(app_a, base_url="http://127.0.0.1") as client_a:
        assert (
            client_a.put(
                "/api/v1/auth/password",
                json={"enabled": True, "new_password": "serverA-password-2026"},
            ).status_code
            == 200
        )

        # Unauthenticated export must be blocked
        anon_a = TestClient(app_a, base_url="http://127.0.0.1")
        assert anon_a.post("/api/v1/backup/export", json={"include_credentials": True}).status_code == 401

        exp = client_a.post("/api/v1/backup/export", json={"include_credentials": True})
        assert exp.status_code == 200
        exp_data = exp.json()
        assert exp_data["includes_credentials"] is True
        assert exp_data["counts"]["activities"] == 2
        assert exp_data["counts"]["evaluations"] == 2
        assert exp_data["counts"]["periodic_reports"] == 1
        assert exp_data["counts"]["raw_fit_files"] == 2

        dl = client_a.get(exp_data["download_url"])
        assert dl.status_code == 200
        assert dl.headers["content-type"] == "application/zip"
        assert dl.headers.get("cache-control") == "no-store"
        archive_bytes = dl.content

        # One-time token is consumed on first download
        assert client_a.get(exp_data["download_url"]).status_code == 404

    # Inspect exported archive contents: secrets present, web_auth NEVER exported
    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "run_analyzer.db" in names
        assert "credentials/secrets.json" in names
        assert "credentials/garmin_session/oauth.json" in names
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["format"] == "chasqui-backup"
        assert manifest["format_version"] == 1
        assert manifest["includes_credentials"] is True
        secrets_in_zip = json.loads(zf.read("credentials/secrets.json"))
        assert secrets_in_zip["garmin_api_key"] == "gmn-secret-from-server-a"
        assert secrets_in_zip["llm_api_key"] == "sk-secret-from-server-a"
        assert secrets_in_zip["feishu_app_secret"] == "fs-secret-from-server-a"
        assert "web_auth" not in secrets_in_zip

    # Prepare Server B with its own existing record + its own web password
    files_b = Files(dir_b)
    store_b = Store(files_b)
    _seed_activity(store_b, tmp_path, activity_id=300001, title="服务器B 旧数据", start_offset_s=172800)

    app_b = create_app(dir_b)
    with TestClient(app_b, base_url="http://127.0.0.1") as client_b:
        assert (
            client_b.put(
                "/api/v1/auth/password",
                json={"enabled": True, "new_password": "serverB-password-2026"},
            ).status_code
            == 200
        )

        # Unauthenticated upload/restore on Server B must be blocked
        anon_b = TestClient(app_b, base_url="http://127.0.0.1")
        assert (
            anon_b.post(
                "/api/v1/backup/upload",
                content=archive_bytes,
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 401
        )
        assert (
            anon_b.post(
                "/api/v1/backup/restore",
                json={"token": "deadbeef", "restore_credentials": True},
            ).status_code
            == 401
        )

        # Upload & preview staged archive on Server B
        up = client_b.post(
            "/api/v1/backup/upload",
            content=archive_bytes,
            headers={"Content-Type": "application/zip"},
        )
        assert up.status_code == 200
        preview = up.json()
        assert preview["includes_credentials"] is True
        assert preview["counts"]["activities"] == 2
        assert preview["counts"]["evaluations"] == 2
        assert preview["counts"]["periodic_reports"] == 1
        assert preview["current_counts"]["activities"] == 1

        # Confirm restore on Server B
        rest = client_b.post(
            "/api/v1/backup/restore",
            json={"token": preview["token"], "restore_credentials": True},
        )
        assert rest.status_code == 200
        rest_data = rest.json()
        assert rest_data["ok"] is True
        assert rest_data["restored_credentials"] is True
        assert rest_data["preserved_web_auth"] is True
        assert rest_data["counts"]["activities"] == 2

        # Existing Server B authenticated session must still work immediately (no lockout!)
        acts = client_b.get("/api/v1/activities")
        assert acts.status_code == 200
        act_ids = {row["activity_id"] for row in acts.json()}
        assert act_ids == {act1_id, act2_id}

        # Restored parsed series & dashboard & reports & settings all work seamlessly
        series_res = client_b.get(f"/api/v1/activities/{act1_id}/series")
        assert series_res.status_code == 200
        assert series_res.json()["point_count"] > 0

        dash = client_b.get("/api/v1/dashboard").json()
        assert dash["activity_count"] == 2
        assert dash["latest"] is not None

        reps = client_b.get("/api/v1/reports").json()
        assert len(reps) == 1
        assert reps[0]["headline"] == "服务器A 第23周训练复盘"

        settings_b = client_b.get("/api/v1/settings").json()
        assert settings_b["profile"]["max_hr"] == 192
        assert settings_b["profile"]["notes"] == "备战秋季半马"
        assert settings_b["feishu"]["app_id"] == "cli_server_a"

        # Destination Server B password is preserved; Server A password is rejected
        fresh_b = TestClient(app_b, base_url="http://127.0.0.1")
        assert fresh_b.post("/api/v1/auth/login", json={"password": "serverA-password-2026"}).status_code == 401
        assert fresh_b.post("/api/v1/auth/login", json={"password": "serverB-password-2026"}).status_code == 200

    # Verify restored credentials & hardened file permissions on disk
    assert files_b.secret("garmin_api_key") == "gmn-secret-from-server-a"
    assert files_b.secret("llm_api_key") == "sk-secret-from-server-a"
    assert files_b.secret("feishu_app_secret") == "fs-secret-from-server-a"
    assert (dir_b / "credentials" / "garmin_session" / "oauth.json").read_text() == '{"token":"garmin-oauth-a"}'
    assert stat.S_IMODE((dir_b / "run_analyzer.db").stat().st_mode) == 0o600
    assert stat.S_IMODE((dir_b / "credentials" / "secrets.json").stat().st_mode) == 0o600
    fit_files = list((dir_b / "raw_fit").rglob("*.fit"))
    assert len(fit_files) == 2
    for fit_path in fit_files:
        assert stat.S_IMODE(fit_path.stat().st_mode) == 0o400


def test_export_and_restore_without_credentials_keeps_target_secrets(tmp_path):
    dir_a = tmp_path / "a_nocred"
    dir_b = tmp_path / "b_nocred"
    _seed_server_a(dir_a, tmp_path)

    app_a = create_app(dir_a)
    with TestClient(app_a, base_url="http://127.0.0.1") as client_a:
        exp_no = client_a.post("/api/v1/backup/export", json={"include_credentials": False}).json()
        assert exp_no["includes_credentials"] is False
        zip_no_creds = client_a.get(exp_no["download_url"]).content

        exp_yes = client_a.post("/api/v1/backup/export", json={"include_credentials": True}).json()
        assert exp_yes["includes_credentials"] is True
        zip_with_creds = client_a.get(exp_yes["download_url"]).content

    with zipfile.ZipFile(io.BytesIO(zip_no_creds), "r") as zf:
        assert not any(name.startswith("credentials/") for name in zf.namelist())

    files_b = Files(dir_b)
    files_b.save_secret("llm_api_key", "sk-keep-server-b-key")
    files_b.save_secret("feishu_app_secret", "fs-keep-server-b")

    app_b = create_app(dir_b)
    with TestClient(app_b, base_url="http://127.0.0.1") as client_b:
        # Case 1: Archive without credentials -> target secrets untouched
        prev1 = client_b.post(
            "/api/v1/backup/upload",
            content=zip_no_creds,
            headers={"Content-Type": "application/zip"},
        ).json()
        assert prev1["includes_credentials"] is False
        r1 = client_b.post(
            "/api/v1/backup/restore",
            json={"token": prev1["token"], "restore_credentials": True},
        ).json()
        assert r1["restored_credentials"] is False
        assert files_b.secret("llm_api_key") == "sk-keep-server-b-key"
        assert files_b.secret("feishu_app_secret") == "fs-keep-server-b"

        # Case 2: Archive WITH credentials, but user unchecks restore_credentials -> target secrets still untouched
        prev2 = client_b.post(
            "/api/v1/backup/upload",
            content=zip_with_creds,
            headers={"Content-Type": "application/zip"},
        ).json()
        assert prev2["includes_credentials"] is True
        r2 = client_b.post(
            "/api/v1/backup/restore",
            json={"token": prev2["token"], "restore_credentials": False},
        ).json()
        assert r2["restored_credentials"] is False
        assert files_b.secret("llm_api_key") == "sk-keep-server-b-key"
        assert files_b.secret("feishu_app_secret") == "fs-keep-server-b"


def test_upload_security_rejections_and_discard(tmp_path):
    dir_a = tmp_path / "sec_a"
    dir_b = tmp_path / "sec_b"
    _seed_server_a(dir_a, tmp_path)

    app_a = create_app(dir_a)
    with TestClient(app_a, base_url="http://127.0.0.1") as client_a:
        exp = client_a.post("/api/v1/backup/export", json={"include_credentials": False}).json()
        valid_zip = client_a.get(exp["download_url"]).content

    app_b = create_app(dir_b)
    with TestClient(app_b, base_url="http://127.0.0.1") as client_b:
        # 1. Invalid non-zip payload
        assert (
            client_b.post(
                "/api/v1/backup/upload",
                content=b"not a zip at all",
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 422
        )

        # 2. Missing manifest
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("run_analyzer.db", b"fake")
        assert (
            client_b.post(
                "/api/v1/backup/upload",
                content=buf.getvalue(),
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 422
        )

        # 3. Zip-Slip path traversal
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../evil.txt", b"boom")
        assert (
            client_b.post(
                "/api/v1/backup/upload",
                content=buf.getvalue(),
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 422
        )

        # 4. Disallowed extra file outside allowlist
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(valid_zip), "r") as src, zipfile.ZipFile(buf, "w") as dst:
            for item in src.infolist():
                dst.writestr(item, src.read(item.filename))
            dst.writestr("unexpected/script.sh", b"#!/bin/sh")
        assert (
            client_b.post(
                "/api/v1/backup/upload",
                content=buf.getvalue(),
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 422
        )

        # 5. Symlink entry
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            info = zipfile.ZipInfo("raw_fit/link.fit")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
        assert (
            client_b.post(
                "/api/v1/backup/upload",
                content=buf.getvalue(),
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 422
        )

        # 6. Tampered DB checksum mismatch
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(valid_zip), "r") as src, zipfile.ZipFile(buf, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "run_analyzer.db":
                    data = data[:-1] + bytes([data[-1] ^ 0xFF])
                dst.writestr(item, data)
        assert (
            client_b.post(
                "/api/v1/backup/upload",
                content=buf.getvalue(),
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 422
        )

        # 7. Future schema_version rejected
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(valid_zip), "r") as src, zipfile.ZipFile(buf, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "manifest.json":
                    m = json.loads(data)
                    m["schema_version"] = 99
                    data = dump(m).encode("utf-8")
                dst.writestr(item, data)
        assert (
            client_b.post(
                "/api/v1/backup/upload",
                content=buf.getvalue(),
                headers={"Content-Type": "application/zip"},
            ).status_code
            == 422
        )

        # 8. Discard staged backup removes token
        staged = client_b.post(
            "/api/v1/backup/upload",
            content=valid_zip,
            headers={"Content-Type": "application/zip"},
        ).json()
        assert client_b.delete(f"/api/v1/backup/staged/{staged['token']}").status_code == 200
        assert (
            client_b.post(
                "/api/v1/backup/restore",
                json={"token": staged["token"], "restore_credentials": False},
            ).status_code
            == 404
        )


def test_restore_blocked_by_active_task_and_sanitizes_imported_active_tasks(tmp_path):
    dir_a = tmp_path / "task_a"
    dir_b = tmp_path / "task_b"
    _seed_server_a(dir_a, tmp_path)

    store_a = Store(Files(dir_a))
    app_a = create_app(dir_a)
    with TestClient(app_a, base_url="http://127.0.0.1") as client_a:
        # Insert an active running task & sending outbox row AFTER lifespan startup recovery
        with store_a.write() as conn:
            conn.execute(
                """INSERT INTO background_tasks
                (task_id,task_type,status,params_json,current_stage,current_message,created_at)
                VALUES('t_running_a','incremental','running','{}','scoring','执行中',?)""",
                (now(),),
            )
            conn.execute(
                """INSERT INTO notification_outbox
                (biz_key,card_type,channel_mode,payload_json,status,created_at)
                VALUES('k_sending_a','test','bot','{}','sending',?)""",
                (now(),),
            )
        exp = client_a.post("/api/v1/backup/export", json={"include_credentials": False}).json()
        zip_bytes = client_a.get(exp["download_url"]).content

    store_b = Store(Files(dir_b))
    app_b = create_app(dir_b)
    with TestClient(app_b, base_url="http://127.0.0.1") as client_b:
        staged = client_b.post(
            "/api/v1/backup/upload",
            content=zip_bytes,
            headers={"Content-Type": "application/zip"},
        ).json()

        # Simulate an active running task on Server B AFTER startup
        with store_b.write() as conn:
            conn.execute(
                """INSERT INTO background_tasks
                (task_id,task_type,status,params_json,current_stage,current_message,created_at)
                VALUES('t_busy_b','full_replay','running','{}','scoring','运行中',?)""",
                (now(),),
            )

        # Blocked with 409 while Server B has running task
        blocked = client_b.post(
            "/api/v1/backup/restore",
            json={"token": staged["token"], "restore_credentials": False},
        )
        assert blocked.status_code == 409

        # Finish Server B task -> restore succeeds
        with store_b.write() as conn:
            conn.execute("UPDATE background_tasks SET status='completed' WHERE task_id='t_busy_b'")

        ok = client_b.post(
            "/api/v1/backup/restore",
            json={"token": staged["token"], "restore_credentials": False},
        )
        assert ok.status_code == 200

    # Verify imported active rows were cleanly sanitized
    imported_task = store_b.one("SELECT status,current_stage FROM background_tasks WHERE task_id='t_running_a'")
    assert imported_task["status"] == "interrupted"
    imported_outbox = store_b.one("SELECT status FROM notification_outbox WHERE biz_key='k_sending_a'")
    assert imported_outbox["status"] == "uncertain"


def test_restore_atomic_rollback_on_failure(tmp_path, monkeypatch):
    dir_a = tmp_path / "rb_a"
    dir_b = tmp_path / "rb_b"
    _seed_server_a(dir_a, tmp_path)

    app_a = create_app(dir_a)
    with TestClient(app_a, base_url="http://127.0.0.1") as client_a:
        exp = client_a.post("/api/v1/backup/export", json={"include_credentials": True}).json()
        zip_bytes = client_a.get(exp["download_url"]).content

    files_b = Files(dir_b)
    store_b = Store(files_b)
    orig_id = _seed_activity(store_b, tmp_path, activity_id=300002, title="必须回滚保留的记录", start_offset_s=172800)
    files_b.save_secret("llm_api_key", "sk-original-b")

    app_b = create_app(dir_b)
    with TestClient(app_b, base_url="http://127.0.0.1", raise_server_exceptions=False) as client_b:
        assert (
            client_b.put(
                "/api/v1/auth/password",
                json={"enabled": True, "new_password": "keep-b-password-2026"},
            ).status_code
            == 200
        )
        staged = client_b.post(
            "/api/v1/backup/upload",
            content=zip_bytes,
            headers={"Content-Type": "application/zip"},
        ).json()

        def boom(self):
            raise RuntimeError("simulated disk error during finalize")

        monkeypatch.setattr(BackupService, "_finalize_restored_db", boom)

        failed = client_b.post(
            "/api/v1/backup/restore",
            json={"token": staged["token"], "restore_credentials": True},
        )
        assert failed.status_code == 500

        # Original Server B DB, FIT files, secrets, and web_auth must all remain completely intact
        acts = client_b.get("/api/v1/activities").json()
        assert len(acts) == 1
        assert acts[0]["activity_id"] == orig_id
        assert acts[0]["title"] == "必须回滚保留的记录"
        assert files_b.secret("llm_api_key") == "sk-original-b"
        assert len(list((dir_b / "raw_fit").rglob("*.fit"))) == 1
