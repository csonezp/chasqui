import asyncio
import fcntl
import json
import logging
import os
import shutil
import zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Body, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from chasqui.ai.call_log import call_context
from chasqui.ai.providers import Executor
from chasqui.ai.schemas import SingleEvaluationOutput
from chasqui.config import (
    MASK,
    PROVIDERS,
    SECTIONS,
    Files,
    Model,
    ProviderName,
    PublicError,
    dump,
    effective_scoring_mode,
    now,
)
from chasqui.db.repositories import Store, enqueue_card
from chasqui.feishu.render import font_diagnostics
from chasqui.feishu.sender import Outbox
from chasqui.feishu.ws_listener import Listener
from chasqui.fit.split_cache import backfill_legacy_treadmill_activities, refresh_legacy_splits
from chasqui.fit.treadmill import validate_treadmill_calibration
from chasqui.garmin.dedup import digest
from chasqui.garmin.password_auth import PasswordAuth
from chasqui.garmin.personal_api import PersonalAPI, check_gate
from chasqui.garmin.zip_importer import CHUNK, MAX_UPLOAD, three_months_before
from chasqui.reports.generator import ReportService, get_report, list_reports
from chasqui.scoring.engine import Engine, guard
from chasqui.server.analytics import (
    activity_series,
    activity_track,
    cascade_preview,
    dashboard_overview,
    enrich_snapshot,
    predict_race_goals,
    query_activities,
    resolve_conflict,
    resolve_discipline_profile,
    sync_profile_reference,
    treadmill_calibration_info,
)
from chasqui.server.auth import COOKIE_NAME, SESSION_TTL_S, AuthManager
from chasqui.server.backup import MAX_BACKUP_UPLOAD, SAFETY_FREE_BYTES, BackupService
from chasqui.server.scheduler import Scheduler
from chasqui.server.task_manager import TERMINAL, TaskManager

PREFIX = "/api/v1"
TASK_FIELDS = (
    "task_id,task_type,scoring_run_id,status,total_items,processed_items,skipped_items,failed_items,"
    "checkpoint_activity_id,current_stage,current_message,created_at,started_at,finished_at"
)
ACTIVITY_FIELDS = """a.activity_id,a.title,a.run_subtype,a.start_time_local,a.calibrated_distance_m,
 a.moving_duration_s,a.elevation_gain_m,a.data_quality_grade,a.conflict_flag,a.status,
 e.single_ability_score,e.single_quality_score"""


class Replay(Model):
    granularity: Literal["per_item", "window_batch"] = "per_item"
    recalibrate_fit: bool = False
    window_size: int = Field(default=5, ge=5, le=10)
    cascade: bool = False
    start_date: date | None = None


class AuthKey(Model):
    api_key: str = Field(max_length=4096)


class Login(Model):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=512)


class Mfa(Model):
    session_id: str = Field(max_length=100)
    code: str = Field(min_length=1, max_length=30)


class Probe(Model):
    provider: ProviderName | None = None


class TypeChange(Model):
    subtype: Literal["road_run", "track_run", "trail_run", "treadmill_run", "other_run"]


class TreadmillSegmentInput(Model):
    speed_kmh: float = Field(ge=3.0, le=26.0)
    distance_m: float | None = Field(default=None, gt=0, le=100000)
    start_s: float | None = Field(default=None, ge=0)
    end_s: float | None = Field(default=None, gt=0)


class TreadmillCalibrationUpdate(Model):
    mode: Literal["auto", "distance_segments", "time_segments"]
    segments: list[TreadmillSegmentInput] = Field(default_factory=list, max_length=40)
    total_distance_m: float | None = Field(default=None, gt=0, le=200000)
    cascade: bool = False


class ConflictAction(Model):
    action: Literal["keep", "ignore"]


class ReportGenerate(Model):
    report_type: Literal["weekly", "monthly"] = "weekly"
    target_date: date | None = None
    notify: bool = False


class GoalPreviewItem(Model):
    name: str = Field(default="", max_length=160)
    date: str = Field(default="", max_length=32)
    type: Literal["road", "trail"] = "road"
    distance_km: float = Field(default=0, ge=0, le=500)
    elevation_m: float = Field(default=0, ge=0, le=50000)
    target: str = Field(default="", max_length=120)


class GoalPredictRequest(Model):
    goals: list[GoalPreviewItem] = Field(default_factory=list, max_length=30)


class WebLogin(Model):
    password: str = Field(min_length=1, max_length=128)


class WebPasswordUpdate(Model):
    enabled: bool = True
    new_password: str | None = Field(default=None, max_length=128)
    current_password: str | None = Field(default=None, max_length=128)


class BackupExportRequest(Model):
    include_credentials: bool = True


class BackupRestoreRequest(Model):
    token: str = Field(min_length=8, max_length=64, pattern=r"^[a-f0-9]+$")
    restore_credentials: bool = True


DEFAULT_PROBE = Probe()
DEFAULT_REPLAY = Replay()
DEFAULT_REPORT_GEN = ReportGenerate()
DEFAULT_BACKUP_EXPORT = BackupExportRequest()


def _allowed_hosts():
    hosts = ["127.0.0.1", "localhost", "[::1]"]
    extra = os.getenv("CHASQUI_ALLOWED_HOSTS", "")
    for item in extra.split(","):
        cleaned = item.strip()
        if cleaned and cleaned not in hosts:
            hosts.append(cleaned)
    return hosts


def create_app(directory=None, web_dir=None):
    files = Files(directory)
    store = Store(files)
    auth = AuthManager(files)
    executor = Executor(store)
    reports = ReportService(store, executor)
    personal, password = PersonalAPI(store), PasswordAuth(store)
    manager = TaskManager(store, personal, password, Engine(store, executor), reports=reports)
    sender, listener = Outbox(store), Listener(store, manager)
    scheduler = Scheduler(store, manager)
    backup = BackupService(store, app_version="0.2.0")
    workers_started = False
    for logger in ("garminconnect", "garth", "lark_oapi", "Lark", "httpx", "httpcore"):
        logging.getLogger(logger).setLevel(logging.CRITICAL + 1)

    @asynccontextmanager
    async def lifespan(app):
        nonlocal workers_started
        with (files.root / ".service.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("数据目录已由另一个服务使用") from None
            for partial in (files.root / "uploads_tmp").glob("*.part"):
                partial.unlink(missing_ok=True)
            backup.cleanup_stale(startup=True)
            try:
                backfill_legacy_treadmill_activities(store)
            except Exception:
                logging.getLogger(__name__).warning("legacy treadmill backfill skipped on startup")
            manager.start()
            sender.start()
            listener.start()
            scheduler.reload()
            scheduler.clock.start()
            workers_started = True
            try:
                yield
            finally:
                workers_started = False
                scheduler.clock.shutdown(wait=False)
                listener.stop()
                sender.stop_event.set()
                await asyncio.to_thread(manager.stop)
                await asyncio.to_thread(sender.stop)

    app = FastAPI(title="Chasqui · 跑步训练日志", version="0.2.0", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.store, app.state.manager, app.state.listener, app.state.auth, app.state.backup = (
        store,
        manager,
        listener,
        auth,
        backup,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts())

    @app.get("/docs", include_in_schema=False)
    def api_docs():
        return RedirectResponse("/openapi.json")

    AUTH_EXEMPT = {PREFIX + "/health", PREFIX + "/auth/session", PREFIX + "/auth/login", PREFIX + "/auth/logout"}

    @app.middleware("http")
    async def local_only(request, call_next):
        origin = request.headers.get("origin")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and (
            request.headers.get("sec-fetch-site") == "cross-site"
            or (origin and urlsplit(origin).netloc != request.headers.get("host"))
        ):
            return JSONResponse({"detail": "拒绝跨站写入"}, 403)
        if (
            request.url.path.startswith(PREFIX)
            and request.url.path not in AUTH_EXEMPT
            and auth.is_enabled()
            and not auth.verify_cookie(request.cookies.get(COOKIE_NAME))
        ):
            return JSONResponse({"detail": "请先登录控制台"}, 401)
        response = await call_next(request)
        if request.url.path.startswith(PREFIX):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "img-src 'self' data: https://tile.openstreetmap.org https://a.tile.openstreetmap.org "
            "https://b.tile.openstreetmap.org https://c.tile.openstreetmap.org "
            "https://webrd01.is.autonavi.com https://webrd02.is.autonavi.com "
            "https://webrd03.is.autonavi.com https://webrd04.is.autonavi.com; "
            "object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    @app.exception_handler(PublicError)
    async def public_error(request, exc):
        return JSONResponse({"detail": str(exc)}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "请求字段或取值不合法"}, 422)

    def auth_status():
        gate = store.get("garmin_gate", {})
        return {
            "mode": "personal_api"
            if files.secret("garmin_key")
            else "password"
            if password.directory.is_dir()
            else "none",
            "invalid": bool(gate.get("invalid")),
            "cooldown_until": gate.get("until", 0),
            "last_auth": store.get("garmin_last_auth"),
            "api_key": MASK if files.secret("garmin_key") else "",
        }

    @app.get(PREFIX + "/health")
    def health():
        return {
            "status": "ok",
            "database": "sqlite-wal",
            "version": "0.2.0",
            "free_bytes": shutil.disk_usage(files.root).free,
        }

    def _is_https(request: Request) -> bool:
        return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"

    def _client_ip(request: Request) -> str:
        return request.client.host if request.client else "local"

    @app.get(PREFIX + "/auth/session")
    def auth_session(request: Request):
        enabled = auth.is_enabled()
        authenticated = (not enabled) or auth.verify_cookie(request.cookies.get(COOKIE_NAME))
        return {"enabled": enabled, "authenticated": authenticated}

    @app.post(PREFIX + "/auth/login")
    def web_login(body: WebLogin, request: Request, response: Response):
        if not auth.is_enabled():
            return {"ok": True, "enabled": False}
        ip = _client_ip(request)
        auth.check_rate_limit(ip)
        if not auth.verify_password(body.password):
            auth.record_failure(ip)
            raise PublicError("访问密码不正确", 401)
        auth.clear_failures(ip)
        token = auth.issue_cookie()
        response.set_cookie(
            key=COOKIE_NAME,
            value=token,
            max_age=SESSION_TTL_S,
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
            path="/",
        )
        return {"ok": True, "enabled": True}

    @app.post(PREFIX + "/auth/logout")
    def web_logout(response: Response):
        auth.logout()
        response.delete_cookie(key=COOKIE_NAME, path="/")
        return {"ok": True}

    @app.put(PREFIX + "/auth/password")
    def web_password(body: WebPasswordUpdate, request: Request, response: Response):
        if body.enabled:
            if not body.new_password:
                raise PublicError("请输入新访问密码（至少 8 位）", 422)
            auth.set_password(body.new_password, body.current_password)
            token = auth.issue_cookie()
            response.set_cookie(
                key=COOKIE_NAME,
                value=token,
                max_age=SESSION_TTL_S,
                httponly=True,
                samesite="lax",
                secure=_is_https(request),
                path="/",
            )
            return {"enabled": True, "authenticated": True}
        auth.disable_password(body.current_password or "")
        response.delete_cookie(key=COOKIE_NAME, path="/")
        return {"enabled": False, "authenticated": True}

    @app.get(PREFIX + "/bootstrap")
    def bootstrap():
        latest = store.one("""SELECT snapshot_json FROM ability_snapshots s JOIN activities a USING(activity_id)
            WHERE s.is_current=1 AND a.status NOT IN ('ignored_short','conflict') ORDER BY a.start_time_local DESC,
            a.start_time_utc DESC,a.activity_id DESC LIMIT 1""")
        baseline = store.one("""SELECT baseline_json FROM scoring_runs WHERE status='published' AND baseline_json IS NOT NULL
            ORDER BY rowid DESC LIMIT 1""")
        counts = store.one(
            """SELECT sum(run_subtype != 'trail_run') AS road_n, sum(run_subtype = 'trail_run') AS trail_n
               FROM activities WHERE status NOT IN ('ignored_short','conflict','error')"""
        )
        road_n, trail_n = int(counts["road_n"] or 0), int(counts["trail_n"] or 0)
        ai_cfg = store.settings("ai")
        return {
            "health": health(),
            "garmin": auth_status(),
            "feishu_ws": listener.status(),
            "provider": ai_cfg["active"],
            "collaboration_mode": effective_scoring_mode(ai_cfg),
            "local_algo_model": (ai_cfg["providers"].get("local_algo") or {}).get("model") or "balanced_v1",
            "auth_enabled": auth.is_enabled(),
            "discipline_profile": resolve_discipline_profile(road_n, trail_n),
            "road_activity_count": road_n,
            "trail_activity_count": trail_n,
            "latest": enrich_snapshot(json.loads(latest["snapshot_json"])) if latest else None,
            "baseline": json.loads(baseline["baseline_json"]) if baseline else None,
            "last_sync": store.get("last_sync"),
            "activity_count": store.one("SELECT count(*) n FROM activities")["n"],
        }

    @app.get(PREFIX + "/dashboard")
    def dashboard(
        range: Literal["3m", "6m", "1y", "all"] = "6m",
        compare_run_id: str | None = None,
    ):
        return dashboard_overview(store, range_key=range, compare_run_id=compare_run_id)

    @app.post(PREFIX + "/goals/predict")
    def goals_predict(body: GoalPredictRequest):
        return predict_race_goals(store, [item.model_dump() for item in body.goals])

    @app.post(PREFIX + "/garmin/profile/sync")
    def garmin_profile_sync():
        return sync_profile_reference(store)

    @app.get(PREFIX + "/settings")
    def get_settings():
        return {key: store.settings(key, public=True) for key in SECTIONS}

    @app.put(PREFIX + "/settings/{section}")
    def settings(section: str, changes: dict):
        result = store.update(section, changes)
        if section in {"sync", "feishu"}:
            scheduler.reload()
        if section == "feishu":
            listener.reload()
        return result

    @app.get(PREFIX + "/garmin/auth/status")
    def garmin_status():
        return auth_status()

    def reauthorize():
        gate = store.get("garmin_gate", {})
        if gate.get("invalid"):
            gate.pop("invalid")
            store.put("garmin_gate", gate)
        check_gate(store)

    @app.put(PREFIX + "/garmin/auth/personal-api-key")
    def put_key(body: AuthKey):
        if body.api_key != MASK:
            with files.lock:
                files.save_secret("garmin_key", body.api_key.strip())
                files.save_secret("garmin_bearer", None)
                gate = store.get("garmin_gate", {})
                gate.pop("invalid", None)
                store.put("garmin_gate", gate)
        return auth_status()

    @app.post(PREFIX + "/garmin/auth/test")
    def test_auth():
        check_gate(store)
        client = personal if files.secret("garmin_key") else password
        client.page(0, 1)
        return {"ok": True}

    @app.post(PREFIX + "/garmin/auth/login")
    def login(body: Login):
        if files.secret("garmin_key"):
            raise PublicError("请先清除 Personal API Key，再显式使用账密授权", 409)
        reauthorize()
        return password.login(body.email, body.password)

    @app.post(PREFIX + "/garmin/auth/mfa")
    def mfa(body: Mfa):
        check_gate(store)
        return password.mfa(body.session_id, body.code)

    @app.post(PREFIX + "/garmin/auth/logout")
    def logout():
        with files.lock:
            files.save_secret("garmin_key", None)
            files.save_secret("garmin_bearer", None)
        password.logout()
        return auth_status()

    @app.get(PREFIX + "/ai/providers/probe")
    def probes():
        ai = store.settings("ai")
        output = []
        for name in PROVIDERS:
            config = ai["providers"][name]
            result = executor.probe(name, config)
            tested = store.get("probe:" + name, {})
            result.update(
                tested=tested.get("fingerprint") == digest(config),
                tested_at=tested.get("at"),
                latency_s=tested.get("latency_s"),
            )
            output.append(result)
        return output

    @app.get(PREFIX + "/ai/providers/{provider}/capabilities")
    def provider_capabilities(provider: ProviderName, refresh: bool = False):
        import time

        ai = store.settings("ai")
        config = ai["providers"][provider]
        probe_info = executor.probe(provider, config)
        fingerprint = digest(
            {
                "executable": probe_info.get("executable"),
                "base_url": config["base_url"] if provider == "llm_api" else "",
            }
        )
        cache_key = "capabilities:" + provider
        ttl_s = 21600  # 6 hours

        # Local built-in and Codex file catalog are instant (<5ms); CLI subprocesses & HTTP benefit from caching.
        if not refresh and provider not in {"local_algo", "codex"}:
            cached = store.get(cache_key)
            if (
                isinstance(cached, dict)
                and cached.get("fingerprint") == fingerprint
                and isinstance(cached.get("data"), dict)
                and (provider == "llm_api" or time.time() - float(cached.get("ts", 0)) < ttl_s)
            ):
                return {**cached["data"], "cached": True}

        result = executor.discover_capabilities(
            provider,
            config,
            fetch_remote=(provider == "llm_api" and refresh),
        )
        if result.get("models") and not result.get("error"):
            store.put(cache_key, {"fingerprint": fingerprint, "ts": time.time(), "data": result})
        return result

    @app.post(PREFIX + "/ai/providers/test")
    def test_provider(body: Probe = DEFAULT_PROBE):
        import time

        ai = store.settings("ai")
        name = body.provider or ai["active"]
        config = ai["providers"][name]
        start = time.monotonic()
        context = call_context("provider_test")
        try:
            result = executor.call(
                name,
                config,
                dump(
                    {
                        "example": True,
                        "subtype": "road_run",
                        "distance_m": 6000,
                        "duration_s": 2100,
                        "avg_hr": 142,
                        "reference_anchor": 52,
                        "metrics": {
                            "avg_pace_s_per_km": 350.0,
                            "avg_gap_s_per_km": 348.0,
                            "avg_hr": 142.0,
                            "max_hr": 154.0,
                            "hr_reserve_pct": 63.1,
                            "hr_zones_s": [120.0, 1680.0, 300.0, 0.0, 0.0],
                            "efficiency_factor": 1.21,
                            "aerobic_decoupling_pct": 1.8,
                            "avg_cadence": 172.0,
                            "cadence_cv": 0.03,
                            "pace_cv": 0.032,
                            "late_fade_pct": -0.5,
                            "reference_anchor": 52.0,
                        },
                        "prior": None,
                        "road_count_90d": 1,
                        "trail_count_90d": 0,
                    }
                ),
                SingleEvaluationOutput,
                context=context,
            )
            guard(result, None, 0, road_count=1)
        except Exception as exc:
            files.ai_audit(name, "failed", time.monotonic() - start, 1, context=context, detail=type(exc).__name__)
            store.put("probe:" + name, {})
            raise PublicError("样例调用未通过，请检查安装、授权、模型和 JSON 契约", 422) from None
        latency = round(time.monotonic() - start, 2)
        files.ai_audit(name, "valid", latency, 1, context=context)
        store.put("probe:" + name, {"fingerprint": digest(config), "at": now(), "latency_s": latency})
        return {"ok": True, "provider": name, "latency_s": latency}

    def ensure_auth():
        check_gate(store)
        if auth_status()["mode"] == "none":
            raise PublicError("请先授权佳明或使用离线 ZIP 导入", 409)

    @app.post(PREFIX + "/sync/incremental", status_code=202)
    def incremental():
        ensure_auth()
        return manager.submit("incremental")

    @app.post(PREFIX + "/sync/full", status_code=202)
    def full(body: Replay = DEFAULT_REPLAY):
        ensure_auth()
        return manager.submit("full_sync", body.model_dump(mode="json"))

    @app.post(PREFIX + "/imports/zip", status_code=202)
    async def upload(
        request: Request,
        start_date: date | None = None,
        end_date: date | None = None,
        recent_three_months: bool = False,
    ):
        zone = store.settings("sync")["timezone"]
        if recent_three_months:
            if start_date or end_date:
                raise PublicError("最近三个月和自选日期不能同时使用", 422)
            end_date = datetime.now(ZoneInfo(zone)).date()
            start_date = three_months_before(end_date)
        if start_date and end_date and start_date > end_date:
            raise PublicError("开始日期不能晚于结束日期", 422)
        params = {}
        if start_date or end_date:
            params = {
                "start_date": start_date.isoformat() if start_date else None,
                "end_date": end_date.isoformat() if end_date else None,
                "timezone": zone,
            }
        identity = uuid4().hex
        target = files.root / "uploads_tmp" / f"{identity}.part"
        content_type = request.headers.get("content-type", "").split(";")[0]
        try:
            declared = int(request.headers.get("content-length", 0))
        except ValueError:
            raise PublicError("上传长度无效") from None
        if declared > MAX_UPLOAD or declared > shutil.disk_usage(target.parent).free - 32 * CHUNK:
            raise PublicError("上传过大或临时空间不足", 413)

        async def chunks():
            if content_type == "multipart/form-data":
                if not declared:
                    raise PublicError("表单上传需要 Content-Length", 411)
                async with request.form(max_files=1, max_fields=2) as form:
                    entry = form.get("file")
                    if not hasattr(entry, "read"):
                        raise PublicError("缺少 file 字段")
                    while part := await entry.read(CHUNK):
                        yield part
            elif content_type in {
                "application/zip",
                "application/octet-stream",
                "application/x-zip-compressed",
            }:
                async for part in request.stream():
                    yield part
            else:
                raise PublicError("请上传 ZIP 文件", 415)

        size = 0
        try:
            with target.open("xb") as output:
                target.chmod(0o600)
                async for chunk in chunks():
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise PublicError("ZIP 超过上传上限", 413)
                    if not declared and len(chunk) + 32 * CHUNK > shutil.disk_usage(target.parent).free:
                        raise PublicError("临时磁盘空间不足", 507)
                    await asyncio.to_thread(output.write, chunk)
            if not await asyncio.to_thread(zipfile.is_zipfile, target):
                raise PublicError("不是有效的 ZIP 包", 422)
            target.replace(target.with_suffix(".zip"))
            return manager.submit("zip", params, task_id=identity)
        finally:
            target.unlink(missing_ok=True)

    @app.post(PREFIX + "/replays/full", status_code=202)
    def replay(body: Replay = DEFAULT_REPLAY):
        return manager.submit("full_replay", body.model_dump(mode="json"))

    @app.post(PREFIX + "/replays/range", status_code=202)
    def replay_range(body: Replay):
        if not body.start_date:
            raise PublicError("必须选择起始日期")
        return manager.submit("range_replay", body.model_dump(mode="json"))

    @app.post(PREFIX + "/replays/retry-pending", status_code=202)
    def retry():
        first = store.one("""SELECT task_id FROM background_tasks WHERE status='paused'
            AND current_message LIKE '评分未通过%'
            ORDER BY rowid LIMIT 1""")
        return manager.control(first["task_id"], "resume") if first else manager.submit("retry_pending", {"include_missing_reviews": True})

    @app.get(PREFIX + "/tasks")
    def tasks():
        return store.rows(f"SELECT {TASK_FIELDS} FROM background_tasks ORDER BY rowid DESC LIMIT 100")

    @app.get(PREFIX + "/tasks/{identity}")
    def task(identity: str):
        result = store.one(f"SELECT {TASK_FIELDS} FROM background_tasks WHERE task_id=?", (identity,))
        if not result:
            raise PublicError("任务不存在", 404)
        return result

    @app.post(PREFIX + "/tasks/{identity}/{action}")
    def control(identity: str, action: Literal["pause", "resume", "cancel"]):
        return manager.control(identity, action)

    @app.get(PREFIX + "/tasks/{identity}/events")
    async def events(identity: str, request: Request, last_event_id: int = Header(0, alias="Last-Event-ID")):
        task(identity)

        async def generate():
            cursor = max(0, last_event_id)
            idle = 0
            while not await request.is_disconnected():
                state = task(identity)["status"]
                rows = store.rows(
                    "SELECT * FROM task_events WHERE task_id=? AND event_id>? ORDER BY event_id LIMIT 100",
                    (identity, cursor),
                )
                for row in rows:
                    cursor = row["event_id"]
                    yield f"id: {cursor}\nevent: {row['event_type']}\ndata: {row['payload_json']}\n\n"
                if len(rows) == 100:
                    continue
                if state in TERMINAL:
                    return
                if idle % 20 == 0:
                    yield ": heartbeat\n\n"
                idle += 1
                await asyncio.sleep(0.5)

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.get(PREFIX + "/activities")
    def activities(
        response: Response,
        subtype: str = "",
        status: str = "",
        grade: str = "",
        q: str = "",
        date_from: str = "",
        date_to: str = "",
        min_ability: float | None = None,
        max_ability: float | None = None,
        min_quality: float | None = None,
        max_quality: float | None = None,
        sort_by: Literal["date", "distance", "elevation", "ability", "quality"] = "date",
        sort_dir: Literal["asc", "desc"] = "desc",
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ):
        rows, total = query_activities(
            store,
            subtype=subtype,
            status=status,
            grade=grade,
            q=q,
            date_from=date_from,
            date_to=date_to,
            min_ability=min_ability,
            max_ability=max_ability,
            min_quality=min_quality,
            max_quality=max_quality,
            sort_by=sort_by,
            sort_dir=sort_dir,
            offset=offset,
            limit=limit,
        )
        response.headers["X-Total-Count"] = str(total)
        return rows

    @app.get(PREFIX + "/activities/{identity}")
    def detail(identity: str):
        row = store.one(
            f"""SELECT {ACTIVITY_FIELDS},a.calibration_log_json,a.series_precision,a.summary_json,m.calibration_version,m.metrics_json FROM activities a
            JOIN activity_metrics m ON m.activity_id=a.activity_id AND m.is_current=1 LEFT JOIN activity_evaluations e
            ON e.activity_id=a.activity_id AND e.is_current=1 WHERE a.activity_id=?""",
            (identity,),
        )
        if not row:
            raise PublicError("活动不存在", 404)
        summary_data = json.loads(row.pop("summary_json"))
        row["calibration_log"] = json.loads(row.pop("calibration_log_json"))
        row["metrics"] = json.loads(row.pop("metrics_json"))
        cal_ver = row.pop("calibration_version")
        prev_sv = row["metrics"].get("splits_version") or 0
        refresh_legacy_splits(store, identity, cal_ver, row["metrics"])
        if row["run_subtype"] == "treadmill_run" and prev_sv < (row["metrics"].get("splits_version") or 0):
            refreshed_log = store.one(
                "SELECT calibration_log_json FROM activities WHERE activity_id=?", (identity,)
            )
            if refreshed_log:
                row["calibration_log"] = json.loads(refreshed_log["calibration_log_json"])
        if row["run_subtype"] == "treadmill_run":
            saved_tcal = summary_data.get("treadmill_calibration")
            active_tcal = row["metrics"].get("treadmill_calibration")
            row["treadmill_calibration"] = {
                "mode": (saved_tcal or {}).get("mode", "auto") if isinstance(saved_tcal, dict) else "auto",
                "method": (active_tcal or {}).get("method") if isinstance(active_tcal, dict) else None,
                "active": active_tcal,
                "saved": saved_tcal if isinstance(saved_tcal, dict) else {"mode": "auto"},
            }
        cal_runs = {
            c["scoring_run_id"]
            for c in store.rows(
                "SELECT scoring_run_id FROM scoring_calibrations WHERE activity_id=?", (identity,)
            )
        }
        versions = store.rows(
            """SELECT e.scoring_run_id,e.ai_provider,e.ai_model,e.scoring_version,e.is_current,e.created_at,e.output_json
            FROM activity_evaluations e JOIN scoring_runs s USING(scoring_run_id)
            WHERE activity_id=? AND s.status='published' ORDER BY e.rowid DESC""",
            (identity,),
        )
        for version in versions:
            ev = json.loads(version.pop("output_json"))
            if isinstance(ev, dict) and isinstance(ev.get("overall_scores_update"), dict):
                ev["overall_scores_update"] = enrich_snapshot(ev["overall_scores_update"])
            version["evaluation"] = ev
            version["has_own_metrics"] = bool(version["is_current"] or version["scoring_run_id"] in cal_runs)
        counts = store.one(
            """SELECT sum(run_subtype != 'trail_run') AS road_n, sum(run_subtype = 'trail_run') AS trail_n
               FROM activities WHERE status NOT IN ('ignored_short','conflict','error')"""
        )
        row["discipline_profile"] = resolve_discipline_profile(
            int(counts["road_n"] or 0), int(counts["trail_n"] or 0)
        )
        row["versions"] = versions
        return row

    @app.get(PREFIX + "/activities/{identity}/series")
    def get_activity_series(
        identity: str,
        mode: Literal["overview", "range"] = "overview",
        start_s: float | None = None,
        end_s: float | None = None,
    ):
        return activity_series(store, identity, mode=mode, start_s=start_s, end_s=end_s)

    @app.get(PREFIX + "/activities/{identity}/track")
    def get_activity_track(identity: str):
        return activity_track(store, identity)

    @app.get(PREFIX + "/activities/{identity}/cascade-preview")
    def get_cascade_preview(identity: str):
        return cascade_preview(store, identity)

    @app.post(PREFIX + "/activities/{identity}/resolve-conflict")
    def post_resolve_conflict(identity: str, body: ConflictAction):
        return resolve_conflict(store, manager, identity, body.action)

    @app.get(PREFIX + "/reports")
    def get_reports(report_type: str = ""):
        return list_reports(store, report_type=report_type)

    @app.get(PREFIX + "/reports/{report_id}")
    def get_report_detail(report_id: str):
        return get_report(store, report_id)

    @app.post(PREFIX + "/reports/generate", status_code=202)
    def post_generate_report(body: ReportGenerate = DEFAULT_REPORT_GEN):
        kind = "weekly_report" if body.report_type == "weekly" else "monthly_report"
        return manager.submit(
            kind,
            {
                "target_date": body.target_date.isoformat() if body.target_date else None,
                "notify": body.notify,
            },
        )

    @app.post(PREFIX + "/reports/{report_id}/retry-interpretation", status_code=202)
    def post_retry_report(report_id: str, notify: bool = Body(False, embed=True)):
        get_report(store, report_id)
        return manager.submit("retry_report", {"report_id": report_id, "notify": notify})

    @app.post(PREFIX + "/reports/{report_id}/resend", status_code=202)
    def post_resend_report(report_id: str):
        item = get_report(store, report_id)
        mode = store.settings("feishu")["mode"]
        if mode == "off":
            raise PublicError("请先在系统设置配置飞书推送渠道", 409)
        if item["report_type"] == "baseline":
            with store.write() as conn:
                enqueue_card(
                    conn,
                    f"manual-report:{report_id}:{uuid4().hex[:8]}",
                    "backfill_summary",
                    mode,
                    {"title": item["headline"], "baseline": item["structured"]},
                )
            return {"queued": True}
        if item["status"] != "ready":
            raise PublicError("该周期报告解读尚未完成，无法推送飞书", 409)
        with store.write() as conn:
            enqueue_card(
                conn,
                f"manual-report:{report_id}:{uuid4().hex[:8]}",
                "periodic_report",
                mode,
                {
                    "report_id": report_id,
                    "report_type": item["report_type"],
                    "period_key": item["period_key"],
                    "title": item["headline"],
                    "stats": item["summary_metrics"],
                    "report": item["structured"],
                },
            )
        return {"queued": True}

    @app.post(PREFIX + "/activities/{identity}/recalc", status_code=202)
    def recalc(identity: str, body: Replay = DEFAULT_REPLAY):
        detail(identity)
        return manager.submit(
            "range_replay" if body.cascade else "single",
            {"activity_id": identity, **body.model_dump(mode="json")},
        )

    @app.post(PREFIX + "/activities/{identity}/retry-ai", status_code=202)
    def retry_activity_ai(identity: str):
        return manager.retry_review(identity)

    @app.patch(PREFIX + "/activities/{identity}/subtype", status_code=202)
    def subtype(identity: str, body: TypeChange):
        detail(identity)
        return manager.submit("single", {"activity_id": identity, "subtype_override": body.subtype})

    @app.get(PREFIX + "/activities/{identity}/treadmill-calibration")
    def get_treadmill_calibration(identity: str):
        return treadmill_calibration_info(store, identity)

    @app.patch(PREFIX + "/activities/{identity}/treadmill-calibration", status_code=202)
    def patch_treadmill_calibration(identity: str, body: TreadmillCalibrationUpdate):
        item = detail(identity)
        if item["run_subtype"] != "treadmill_run":
            raise PublicError("仅支持跑步机记录使用分段时速校准", 409)
        if item["status"] in {"ignored_short", "conflict", "error"}:
            raise PublicError("当前活动状态不支持分段校准", 409)
        try:
            normalized = validate_treadmill_calibration(
                body.model_dump(mode="json", exclude={"cascade"}),
                duration_s=item["moving_duration_s"],
            )
        except (ValueError, TypeError) as exc:
            raise PublicError(str(exc), 422) from None
        return manager.submit(
            "range_replay" if body.cascade else "single",
            {
                "activity_id": identity,
                "treadmill_calibration_override": normalized,
            },
        )

    @app.get(PREFIX + "/feishu/ws/status")
    def ws():
        return {"status": listener.status()}

    @app.post(PREFIX + "/feishu/test-card", status_code=202)
    def test_card():
        mode = store.settings("feishu")["mode"]
        if mode == "off":
            raise PublicError("请先设置通知渠道", 409)
        with store.write() as conn:
            enqueue_card(
                conn,
                uuid4().hex,
                "test",
                mode,
                {
                    "title": "Chasqui · 推送测试与战报预览",
                    "description": "飞书通知已连通，以下为单次跑步战报的排版示例。",
                    "sample_preview": True,
                },
            )
        return {"queued": True}

    @app.get(PREFIX + "/notifications/outbox")
    def outbox():
        return store.rows("""SELECT id,card_type,activity_id,status,attempt_count,last_error,created_at,sent_at
            FROM notification_outbox ORDER BY id DESC LIMIT 100""")

    @app.post(PREFIX + "/notifications/{identity}/resend", status_code=202)
    def resend(identity: int, confirmed: bool = Body(False, embed=True)):
        with store.write() as conn:
            row = conn.execute("SELECT * FROM notification_outbox WHERE id=?", (identity,)).fetchone()
            if not row:
                raise PublicError("通知不存在", 404)
            if row["status"] == "uncertain" and not confirmed:
                raise PublicError("此通知可能已送达，请先确认", 409)
            if row["status"] not in {"failed", "uncertain"}:
                raise PublicError("仅支持失败或待确认通知补发", 409)
            conn.execute(
                "UPDATE notification_outbox SET status='pending',last_error=NULL,attempt_count=0 WHERE id=?",
                (identity,),
            )
        return {"queued": True}

    @app.post(PREFIX + "/activities/{identity}/resend", status_code=202)
    def resend_activity(identity: str):
        item = detail(identity)
        current = next((ver for ver in item["versions"] if ver["is_current"]), None)
        mode = store.settings("feishu")["mode"]
        if not current or mode == "off":
            raise PublicError("需要有效评分和飞书渠道", 409)
        with store.write() as conn:
            enqueue_card(
                conn,
                "manual:" + uuid4().hex,
                "single_run",
                mode,
                {
                    "activity_id": identity,
                    "title": item["title"],
                    "run_subtype": item["run_subtype"],
                    "start_time_local": item.get("start_time_local"),
                    "data_quality_grade": item.get("data_quality_grade"),
                    "discipline_profile": item.get("discipline_profile", "dual"),
                    "metrics": item["metrics"],
                    "distance_m": item["calibrated_distance_m"],
                    "duration_s": item["moving_duration_s"],
                    "calibrated": any(step.get("applied") for step in (item.get("calibration_log") or [])[:3]),
                    "result": current["evaluation"],
                },
                identity,
            )
        return {"queued": True}

    @app.get(PREFIX + "/diagnostics")
    def diagnostics():
        return {
            "health": health(),
            "ws": listener.status(),
            "feishu_font": font_diagnostics(),
            "storage": {
                key: sum(path.stat().st_size for path in (files.root / key).rglob("*") if path.is_file())
                for key in ("raw_fit", "raw_json", "parsed_series")
            },
            "sqlite_bytes": store.path.stat().st_size,
            "tasks": store.rows("SELECT status,count(*) count FROM background_tasks GROUP BY status"),
            "recent_events": store.rows(
                "SELECT event_type,payload_json,created_at FROM task_events ORDER BY event_id DESC LIMIT 20"
            ),
        }

    @app.post(PREFIX + "/backup/export")
    async def export_backup(body: BackupExportRequest = DEFAULT_BACKUP_EXPORT):
        result = await asyncio.to_thread(
            backup.prepare_export, include_credentials=body.include_credentials
        )
        return {
            **result,
            "download_url": f"{PREFIX}/backup/export/{result['token']}",
        }

    @app.get(PREFIX + "/backup/export/{token}")
    def download_backup(token: str):
        if not token or not all(ch in "0123456789abcdef" for ch in token):
            raise PublicError("无效的下载凭证", 400)
        path, filename = backup.pop_export(token)
        return FileResponse(
            path,
            media_type="application/zip",
            filename=filename,
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(path.unlink, missing_ok=True),
        )

    @app.post(PREFIX + "/backup/upload")
    async def upload_backup(request: Request):
        identity = uuid4().hex
        target = files.root / "uploads_tmp" / f"restore-{identity}.part"
        content_type = request.headers.get("content-type", "").split(";")[0]
        try:
            declared = int(request.headers.get("content-length", 0))
        except ValueError:
            raise PublicError("上传长度无效") from None
        if declared > MAX_BACKUP_UPLOAD or declared > shutil.disk_usage(target.parent).free - SAFETY_FREE_BYTES:
            raise PublicError("迁移包过大或服务器磁盘空间不足", 413)

        async def chunks():
            if content_type == "multipart/form-data":
                if not declared:
                    raise PublicError("表单上传需要 Content-Length", 411)
                async with request.form(max_files=1, max_fields=2) as form:
                    entry = form.get("file")
                    if not hasattr(entry, "read"):
                        raise PublicError("缺少 file 字段")
                    while part := await entry.read(CHUNK):
                        yield part
            elif content_type in {
                "application/zip",
                "application/octet-stream",
                "application/x-zip-compressed",
            }:
                async for part in request.stream():
                    yield part
            else:
                raise PublicError("请上传 Chasqui 导出的 .zip 迁移包", 415)

        size = 0
        try:
            with target.open("xb") as output:
                target.chmod(0o600)
                async for chunk in chunks():
                    size += len(chunk)
                    if size > MAX_BACKUP_UPLOAD:
                        raise PublicError("迁移包超过上传上限", 413)
                    if not declared and len(chunk) + SAFETY_FREE_BYTES > shutil.disk_usage(target.parent).free:
                        raise PublicError("临时磁盘空间不足", 507)
                    await asyncio.to_thread(output.write, chunk)
            return await asyncio.to_thread(backup.stage_upload, target)
        finally:
            target.unlink(missing_ok=True)

    @app.delete(PREFIX + "/backup/staged/{token}")
    def discard_staged_backup(token: str):
        if token and all(ch in "0123456789abcdef" for ch in token):
            backup.discard_staged(token)
        return {"ok": True}

    @app.post(PREFIX + "/backup/restore")
    async def restore_backup(body: BackupRestoreRequest):
        def _pause_workers():
            password.pending.clear()
            if workers_started:
                listener.stop()
                sender.stop()
                manager.stop()

        def _resume_workers():
            if workers_started:
                manager.start()
                sender.start()
                listener.start()

        scheduler_was_running = bool(scheduler.clock.running)
        if scheduler_was_running:
            scheduler.clock.pause()
        try:
            return await asyncio.to_thread(
                backup.restore,
                body.token,
                restore_credentials=body.restore_credentials,
                pause_services=_pause_workers,
                resume_services=_resume_workers,
            )
        finally:
            if scheduler_was_running:
                try:
                    scheduler.reload()
                finally:
                    scheduler.clock.resume()

    dist = Path(web_dir or os.getenv("CHASQUI_WEB", "web/dist"))
    if (dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=dist, html=True), name="console")
    else:

        @app.get("/")
        def build_hint():
            return {"message": "网页尚未构建：在 web 目录运行 npm ci && npm run build，再重启服务。"}

    return app
