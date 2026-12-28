import json
import os
import tempfile
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MASK = "••••••••"
PROVIDERS = ("antigravity", "traecli", "codex", "llm_api", "local_algo")
AI_PROVIDERS = ("antigravity", "traecli", "codex", "llm_api")
ProviderName = Literal["antigravity", "traecli", "codex", "llm_api", "local_algo"]
CollaborationMode = Literal["algo_anchored", "algo_score_ai_review", "local_only"]


def effective_scoring_mode(ai: dict) -> str:
    """Resolve effective scoring collaboration mode (algorithm-first, AI-assisted)."""
    mode = ai.get("collaboration_mode") or "algo_anchored"
    if mode in {"local_only", "pure_ai"} or ai.get("active") == "local_algo":
        return "local_only"
    return mode


def effective_report_provider(ai: dict) -> str:
    """Resolve periodic report provider while respecting pure-local mode."""
    if ai.get("report_provider"):
        return ai["report_provider"]
    if effective_scoring_mode(ai) == "local_only":
        return "local_algo"
    return ai["active"]
LOCAL_ALGO_MODELS = {"", "balanced_v1", "endurance_focus", "speed_focus", "trail_focus"}
REASONING_EFFORTS = ("", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
ReasoningEffort = Literal["", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]
PROVIDER_EFFORTS: dict[str, tuple[str, ...]] = {
    "antigravity": ("low", "medium", "high", "xhigh", "max"),
    "traecli": ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
    "codex": ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
    "llm_api": ("none", "minimal", "low", "medium", "high", "xhigh"),
    "local_algo": (),
}
Clock = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]


class PublicError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def atomic_write(path, data, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            temp.chmod(mode)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


class Files:
    def __init__(self, root=None):
        self.root = Path(root or os.getenv("CHASQUI_DATA", "data")).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in (
            "credentials",
            "raw_fit",
            "raw_json",
            "parsed_series",
            "uploads_tmp",
            "ai_workdir",
            "logs",
            "logs/llm",
        ):
            path = self.root / name
            path.mkdir(exist_ok=True, mode=0o700)
        (self.root / "credentials").chmod(0o700)
        (self.root / "ai_workdir").chmod(0o500)
        self.secrets = self.root / "credentials" / "secrets.json"
        self.lock = threading.RLock()

    def secret(self, name):
        with self.lock:
            return json.loads(self.secrets.read_bytes()).get(name) if self.secrets.exists() else None

    def save_secret(self, name, value):
        with self.lock:
            values = json.loads(self.secrets.read_bytes()) if self.secrets.exists() else {}
            if value:
                values[name] = value
            else:
                values.pop(name, None)
            atomic_write(self.secrets, dump(values).encode())

    def llm_log_dir(self, context):
        return self.root / "logs" / "llm" / context["started_at"][:10] / context["call_id"]

    def ai_audit(self, provider, status, elapsed, attempt, *, context=None, detail=None):
        entry = {
            "time": now(),
            "provider": provider,
            "status": status,
            "elapsed_s": round(elapsed, 2),
            "attempt": attempt,
        }
        if context is not None and provider != "local_algo":
            entry.update(context)
            if detail:
                entry["detail"] = detail
            directory = self.llm_log_dir(context)
            if directory.is_dir():
                atomic_write(directory / "validation.json", dump(entry).encode())
        path = self.root / "logs" / "ai.jsonl"
        with self.lock:
            if path.exists() and path.stat().st_size >= 2_000_000:
                path.replace(path.with_suffix(".previous.jsonl"))
            with path.open("a", encoding="utf-8") as log:
                path.chmod(0o600)
                log.write(dump(entry) + "\n")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Goal(Model):
    name: str = Field(max_length=160)
    date: date
    type: str = "road"
    distance_km: float = Field(default=0, ge=0)
    elevation_m: float = Field(default=0, ge=0)
    target: str = ""


class Profile(Model):
    max_hr: int = Field(default=190, ge=60, le=240)
    rest_hr: int = Field(default=60, ge=25, le=130)
    threshold_hr: int | None = Field(default=None, ge=50, le=235)
    threshold_pace: float | None = Field(default=None, gt=0)
    zones: list[int] = Field(default_factory=list)
    notes: str = Field(default="", max_length=2000)
    goals: list[Goal] = Field(default_factory=list, max_length=40)
    share_profile: bool = False

    @model_validator(mode="after")
    def validate_zones(self):
        if self.rest_hr >= self.max_hr:
            raise ValueError("rest_hr must be below max_hr")
        if self.zones and (
            len(self.zones) != 4
            or sorted(set(self.zones)) != self.zones
            or not 25 <= self.zones[0] < self.zones[-1] <= 240
        ):
            raise ValueError("four ascending heart rate boundaries required")
        return self


class Sync(Model):
    enabled: bool = False
    interval_minutes: int = Field(default=30, ge=15, le=1440)
    lookback_days: int = Field(default=7, ge=1, le=90)
    timezone: str = "Asia/Shanghai"
    quiet_start: Clock = "00:00"
    quiet_end: Clock = "05:30"
    min_distance_m: float = Field(default=500, ge=0)
    min_duration_s: int = Field(default=180, ge=0)
    notify_changed: bool = False

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (KeyError, ValueError):
            raise ValueError("unknown timezone") from None
        return value


class Provider(Model):
    executable: str = ""
    model: str = ""
    reasoning_effort: ReasoningEffort = ""
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    profile: str = Field(default="", pattern=r"^[\w.-]{0,64}$")
    extra_args: list[str] = Field(default_factory=list, max_length=8)
    timeout_s: int = Field(default=180, ge=5, le=1200)
    cooldown_s: float = Field(default=3, ge=0, le=120)
    retries: int = Field(default=2, ge=0, le=2)
    temperature: float = Field(default=0.2, ge=0, le=2)

    @field_validator("base_url")
    @classmethod
    def verify_url(cls, value):
        parts = urlsplit(value)
        if (
            not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
            or not (
                parts.scheme == "https"
                or (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"})
            )
        ):
            raise ValueError("use HTTPS or an explicit loopback endpoint")
        return value.rstrip("/")


def _default_providers():
    return {
        name: (Provider(model="balanced_v1", cooldown_s=0) if name == "local_algo" else Provider())
        for name in PROVIDERS
    }


class AI(Model):
    itra_score_model: Literal["wr_v2", "course_refit_v1", "legacy"] = "wr_v2"
    active: ProviderName = "llm_api"
    report_provider: ProviderName | None = None
    collaboration_mode: CollaborationMode = "algo_anchored"
    providers: dict[str, Provider] = Field(default_factory=_default_providers)
    coach: str = "专业严谨且有鼓励感的私教"
    prompt: str = Field(default="", max_length=12000)

    @model_validator(mode="after")
    def validate_names(self):
        if set(self.providers) != set(PROVIDERS):
            raise ValueError("all provider configurations required")
        for name, provider in self.providers.items():
            if name == "local_algo" and provider.model not in LOCAL_ALGO_MODELS:
                raise ValueError("unsupported local algorithm preset")
            if provider.reasoning_effort and provider.reasoning_effort not in PROVIDER_EFFORTS[name]:
                raise ValueError("unsupported reasoning effort for provider")
            permitted = (
                {"--effort": {"low", "medium", "high", "xhigh", "max"}}
                if name == "antigravity"
                else ({} if name in {"llm_api", "local_algo"} else {"--color": {"auto", "always", "never"}})
            )
            flags = provider.extra_args
            if len(flags) % 2 or any(
                flags[pos + 1] not in permitted.get(flags[pos], set()) for pos in range(0, len(flags), 2)
            ):
                raise ValueError("unsupported additional CLI arguments")
        return self


class Feishu(Model):
    mode: Literal["off", "webhook", "app_bot"] = "off"
    webhook: str = ""
    signing_secret: str = ""
    app_id: str = ""
    app_secret: str = ""
    open_id: str = ""
    allowlist: list[str] = Field(default_factory=list, max_length=100)
    ws_enabled: bool = False
    cooldown_s: int = Field(default=120, ge=1, le=86400)
    dashboard_url: str = ""
    weekly_report_enabled: bool = False
    weekly_report_day: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = "sun"
    weekly_report_time: Clock = "21:00"
    monthly_report_enabled: bool = False
    monthly_report_day: int = Field(default=1, ge=1, le=28)
    monthly_report_time: Clock = "09:00"


SECTIONS = {"profile": Profile, "sync": Sync, "ai": AI, "feishu": Feishu}
