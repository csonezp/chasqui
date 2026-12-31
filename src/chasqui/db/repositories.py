import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from chasqui.config import MASK, SECTIONS, PublicError, dump, now


def merge(base, changes):
    result = base.copy()
    for key, value in changes.items():
        old = result.get(key)
        result[key] = merge(old, value) if isinstance(value, dict) and isinstance(old, dict) else value
    return result


def enqueue_card(conn, key, kind, mode, payload, activity_id=None):
    if mode != "off":
        conn.execute(
            """INSERT OR IGNORE INTO notification_outbox
            (biz_key,card_type,channel_mode,payload_json,activity_id,created_at) VALUES(?,?,?,?,?,?)""",
            (key, kind, mode, dump(payload), activity_id, now()),
        )


class Store:
    def __init__(self, files):
        self.files = files
        self.path = files.root / "run_analyzer.db"
        with closing(self.connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > 3:
                raise RuntimeError("Database was created by a newer release")
            conn.executescript(Path(__file__).with_name("schema.sql").read_text())
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(activities)")}
            if version == 1 and "api_list_hash" not in cols:
                conn.execute("ALTER TABLE activities ADD COLUMN api_list_hash TEXT")
            if version < 3:
                if "full_series_path" not in cols:
                    conn.execute("ALTER TABLE activities ADD COLUMN full_series_path TEXT")
                if "series_precision" not in cols:
                    conn.execute(
                        "ALTER TABLE activities ADD COLUMN series_precision TEXT NOT NULL DEFAULT 'downsampled_legacy'"
                    )
            conn.execute("PRAGMA user_version=3")
            conn.commit()
        self.path.chmod(0o600)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    @contextmanager
    def write(self):
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def rows(self, query, args=()):
        with closing(self.connect()) as conn:
            return [dict(row) for row in conn.execute(query, args)]

    def one(self, query, args=()):
        rows = self.rows(query, args)
        return rows[0] if rows else None

    def weekly_km_for_road_forecast(self, rows_6w, window_start):
        if not rows_6w:
            return None
        # A new log with just one activity has unknown habitual mileage. An established
        # log with one recent activity still provides evidence of a low-volume period.
        if len(rows_6w) == 1 and not self.one(
            """SELECT 1 FROM activities a JOIN activity_metrics m USING(activity_id)
               WHERE m.is_current=1 AND a.status NOT IN ('ignored_short','conflict','error')
                 AND a.start_time_local < ? LIMIT 1""", (window_start,)
        ):
            return None
        return round(sum((r["calibrated_distance_m"] or 0.0) for r in rows_6w) / 6000.0, 1)

    def get(self, key, default=None):
        row = self.one("SELECT value_json FROM app_settings WHERE key=?", (key,))
        return json.loads(row["value_json"]) if row else default

    def put(self, key, value):
        with self.write() as conn:
            conn.execute(
                """INSERT INTO app_settings(key,value_json,updated_at) VALUES(?,?,?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,
                config_version=config_version+1,updated_at=excluded.updated_at""",
                (key, dump(value), now()),
            )

    def settings(self, section, public=False):
        defaults = SECTIONS[section]().model_dump(mode="json")
        saved = self.get(section)
        values = merge(defaults, saved) if isinstance(saved, dict) else defaults
        if section == "ai" and values.get("collaboration_mode") == "pure_ai":
            values["collaboration_mode"] = "local_only"
        if public:
            for obj, key in self.secret_fields(section, values):
                obj[key] = MASK if obj.get(key) else ""
        return values

    @staticmethod
    def secret_fields(section, values):
        if section == "ai":
            return [(item, "api_key") for item in values["providers"].values()]
        if section == "feishu":
            return [(values, key) for key in ("app_secret", "signing_secret", "webhook")]
        return []

    def update(self, section, changes):
        if section not in SECTIONS:
            raise PublicError("未知设置", 404)
        with self.files.lock:
            old = self.settings(section)
            try:
                new = SECTIONS[section].model_validate(merge(old, changes)).model_dump(mode="json")
            except ValidationError:
                raise PublicError("设置字段或取值不合法", 422) from None
            for (obj, key), (prev, _) in zip(
                self.secret_fields(section, new), self.secret_fields(section, old)
            ):
                value = obj.get(key)
                if value == MASK or value == prev.get(key):
                    obj[key] = prev[key]
                elif value:
                    if key == "webhook" and not value.startswith(
                        "https://open.feishu.cn/open-apis/bot/v2/hook/"
                    ):
                        raise PublicError("只接受飞书官方 HTTPS Webhook")
                    ref = uuid4().hex
                    self.files.save_secret(ref, value)
                    obj[key] = ref
            self.put(section, new)
        return self.settings(section, public=True)
