import json
import math
import re
import shutil
import sqlite3
import tempfile
import zipfile
from calendar import monthrange
from contextlib import ExitStack, closing
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath

import ijson
from ijson.common import ObjectBuilder

from chasqui.config import PublicError, dump
from chasqui.fit.parser import subtype

CHUNK = 1024 * 1024
MAX_UPLOAD = 8 * 1024**3
MAX_EXPANDED = 24 * 1024**3
MAX_FIT = 64 * CHUNK


def three_months_before(day: date) -> date:
    year, month_index = divmod(day.year * 12 + (day.month - 1) - 3, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def epoch(value):
    if isinstance(value, (float, int)):
        stamp = value / 1000 if value > 10**11 else value
        return stamp if 0 < stamp < 4102444800 else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()
        except (ValueError, OverflowError):
            pass
    return None


def unit(value, factor, reference):
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise PublicError("活动摘要含无效数值")
    if reference:
        return min((value, value / factor), key=lambda option: abs(option - reference) / reference)
    return value / factor


def garmin_activity_id(item):
    identity = str(item.get("activityId") or item.get("activityID") or "")
    return identity if identity.isdecimal() else None


def activity_start(item):
    return epoch(
        item.get("startTimeGMT") or item.get("startTimeGmt") or item.get("beginTimestamp")
        or (item.get("summaryDTO") or {}).get("startTimeGMT")
    )


def normalize(item, export=False, parsed=None):
    parsed = parsed or {}
    detail = item.get("summaryDTO") or {}
    activity_type = item.get("activityType") or item.get("activityTypeDTO") or item.get("sportType")
    if isinstance(activity_type, dict):
        activity_type = activity_type.get("typeKey")
    normalized = {
        "id": garmin_activity_id(item),
        "title": str(item.get("activityName") or item.get("name") or "")[:300],
        "start": activity_start(item),
        "subtype": subtype(activity_type) if activity_type else None,
        "distance_m": unit(item.get("distance"), 100, parsed.get("raw_distance"))
        if export
        else detail.get("distance", item.get("distance")),
        "duration_s": unit(item.get("duration"), 1000, parsed.get("duration"))
        if export
        else detail.get("duration", item.get("duration")),
    }
    for key, limit in (("distance_m", 5_000_000), ("duration_s", 365 * 86400)):
        value = normalized[key]
        if value is not None and (not isinstance(value, (int, float)) or not 0 <= value <= limit):
            raise PublicError("活动摘要的距离或时长超出支持范围")
    return normalized


def summary_items(stream):
    containers = {"summarizedActivitiesExport", "summarizedActivities", "activities"}
    locations = {"", "item"} | {f"{prefix}{key}.item" for prefix in ("", "item.") for key in containers}
    builder = None
    start = None
    for prefix, event, value in ijson.parse(stream, use_float=True):
        if builder is not None and prefix == start and event == "map_key" and value in containers:
            builder = None
        elif builder is None and event == "start_map" and prefix in locations:
            builder, start = ObjectBuilder(), prefix
        if builder is not None:
            builder.event(event, value)
            if event == "end_map" and prefix == start:
                item = builder.value
                builder = None
                if "activityId" in item or "activityID" in item:
                    yield item


def entries(path, scratch, wanted, depth=0, budget=None):
    budget = budget if budget is not None else [0, 0]
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            name = PurePosixPath(member.filename.replace("\\", "/"))
            budget[1] += 1
            if (
                name.is_absolute()
                or ".." in name.parts
                or (member.external_attr >> 16) & 0o170000 == 0o120000
                or budget[1] > 150000
            ):
                raise PublicError("ZIP 成员路径或数量不被接受")
            if member.is_dir():
                continue
            nested = name.suffix.lower() == ".zip"
            target = (wanted == "fit" and name.suffix.lower() == ".fit") or (
                wanted == "summary"
                and "summarizedactivit" in name.name.lower()
                and name.suffix.lower() == ".json"
            )
            if not (target or nested):
                continue
            if nested and depth >= 3:
                raise PublicError("ZIP 嵌套超过限制")
            limit = MAX_UPLOAD if nested else 1024 * CHUNK if wanted == "summary" else MAX_FIT
            if member.file_size > limit or member.file_size + budget[0] > MAX_EXPANDED:
                raise PublicError("ZIP 解压体积超过限制")
            if member.file_size + 32 * CHUNK > shutil.disk_usage(scratch).free:
                raise PublicError("临时磁盘空间不足，已停止解压", 507)
            with tempfile.NamedTemporaryFile(dir=scratch) as spool, archive.open(member) as stream:
                size = 0
                while chunk := stream.read(CHUNK):
                    size += len(chunk)
                    budget[0] += len(chunk)
                    if size > limit or budget[0] > MAX_EXPANDED:
                        raise PublicError("ZIP 解压体积超过限制")
                    spool.write(chunk)
                spool.flush()
                if nested:
                    yield from entries(Path(spool.name), scratch, wanted, depth + 1, budget)
                else:
                    yield name.name, Path(spool.name)


class SummaryIndex:
    def __init__(self, path, scratch, check=None):
        with ExitStack() as resources:
            spool = resources.enter_context(tempfile.NamedTemporaryFile(dir=scratch, prefix="summary-index-"))
            self.db = resources.enter_context(closing(sqlite3.connect(spool.name)))
            self.db.executescript("""PRAGMA cache_size=-2048; PRAGMA journal_mode=OFF;
                CREATE TABLE summaries(id TEXT PRIMARY KEY,stamp INTEGER,raw TEXT);
                CREATE INDEX starts ON summaries(stamp);""")
            for _, entry in entries(path, scratch, "summary"):
                with entry.open("rb") as stream:
                    for index, item in enumerate(summary_items(stream)):
                        if check and index % 200 == 0:
                            check()
                        summary = normalize(item, export=True)
                        if summary["id"]:
                            self.db.execute(
                                "INSERT OR REPLACE INTO summaries VALUES(?,?,?)",
                                (summary["id"], summary["start"], dump(item)),
                            )
            self.db.commit()
            self.resources = resources.pop_all()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.resources.close()

    def match(self, filename, parsed):
        found = re.search(r"(?<!\d)(\d{5,})(?!\d)", filename)
        if found:
            row = self.db.execute("SELECT raw FROM summaries WHERE id=?", (found.group(1),)).fetchone()
            if row:
                return json.loads(row[0])
        stamp = int(parsed["start"])
        candidates = self.db.execute(
            "SELECT raw FROM summaries WHERE stamp BETWEEN ? AND ? LIMIT 2", (stamp - 10, stamp + 10)
        ).fetchall()
        return json.loads(candidates[0][0]) if len(candidates) == 1 else {}
