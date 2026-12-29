"""Full data export & restore service for cross-server migration.

Archive format (`chasqui-backup` v1, standard `.zip`):
- `manifest.json`: format metadata, schema version, counts, and SHA-256 of `run_analyzer.db`
- `run_analyzer.db`: transactionally consistent SQLite snapshot (via sqlite3.backup)
- `raw_fit/...`: archived original FIT files
- `raw_json/...`: archived original Garmin summary JSON files
- `parsed_series/...`: calibrated 1s & overview curve cache files
- `credentials/secrets.json` & `credentials/garmin_session/...` (optional, excludes `web_auth`)

Security & consistency guarantees:
- Target server's `web_auth` (web console login password & session key) is NEVER overwritten
  during restore and NEVER exported in backups, preventing lockouts or unintended auth removal.
- Strict Zip-Slip, symlink, member-count, uncompressed-size, SHA-256, and SQLite integrity checks
  run in an isolated staging directory before touching live data.
- Background workers (task manager, outbox, Feishu WS, scheduler) are quiesced cleanly during
  the swap, stale SQLite `-wal`/`-shm` sidecars are removed, and any swap error rolls back
  atomically from the pre-swap directory snapshot.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from chasqui.config import PublicError, atomic_write, dump, now

BACKUP_FORMAT = "chasqui-backup"
BACKUP_FORMAT_VERSION = 1
MAX_SCHEMA_VERSION = 3
MAX_BACKUP_UPLOAD = 4 * 1024 * 1024 * 1024  # 4 GiB
MAX_UNCOMPRESSED_BYTES = 8 * 1024 * 1024 * 1024  # 8 GiB
MAX_ARCHIVE_MEMBERS = 200_000
TOKEN_TTL_S = 1800
SAFETY_FREE_BYTES = 64 * 1024 * 1024
COPY_CHUNK = 1024 * 1024

DATA_DIRS = ("raw_fit", "raw_json", "parsed_series")
REQUIRED_TABLES = {
    "activities",
    "activity_metrics",
    "scoring_runs",
    "activity_evaluations",
    "ability_snapshots",
    "background_tasks",
    "task_events",
    "notification_outbox",
    "app_settings",
    "periodic_reports",
}


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def _validate_archive_member(raw_name: str) -> tuple[str, ...]:
    if not raw_name or "\x00" in raw_name or "\\" in raw_name or raw_name.startswith("/"):
        raise PublicError("迁移包包含非法文件路径", 422)
    parts = tuple(p for p in raw_name.split("/") if p)
    if not parts or any(p in {".", ".."} or ":" in p for p in parts):
        raise PublicError("迁移包包含不安全的路径层级", 422)
    top = parts[0]
    if len(parts) == 1 and top in {"manifest.json", "run_analyzer.db"}:
        return parts
    if top in DATA_DIRS and len(parts) >= 2:
        return parts
    if top == "credentials":
        if parts == ("credentials", "secrets.json"):
            return parts
        if len(parts) >= 3 and parts[1] == "garmin_session":
            return parts
    raise PublicError(f"迁移包包含未授权条目：{raw_name[:80]}", 422)


def _validate_rel_db_path(value: str | None) -> bool:
    if not value:
        return True
    if "\x00" in value or "\\" in value or value.startswith("/"):
        return False
    parts = [p for p in value.split("/") if p]
    return bool(parts) and all(p not in {".", ".."} and ":" not in p for p in parts)


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _dir_stats(directory: Path) -> tuple[int, int]:
    if not directory.is_dir():
        return 0, 0
    count = 0
    total = 0
    for item in directory.rglob("*"):
        if item.is_file() and not item.is_symlink():
            count += 1
            total += item.stat().st_size
    return count, total


def _db_counts(db_path: Path) -> dict[str, int]:
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row

        def _count(sql: str) -> int:
            return int(conn.execute(sql).fetchone()[0] or 0)

        return {
            "activities": _count("SELECT count(*) FROM activities"),
            "evaluations": _count("SELECT count(*) FROM activity_evaluations WHERE is_current=1"),
            "scoring_runs": _count("SELECT count(*) FROM scoring_runs WHERE status='published'"),
            "periodic_reports": _count("SELECT count(*) FROM periodic_reports"),
        }


def _chmod_tree(root: Path, *, dir_mode: int, file_mode: int):
    if not root.exists():
        return
    root.chmod(dir_mode)
    for item in root.rglob("*"):
        if item.is_symlink():
            continue
        if item.is_dir():
            item.chmod(dir_mode)
        elif item.is_file():
            item.chmod(file_mode)


def _rmtree_force(path: Path):
    """Remove a directory tree even when archived files are chmod 0o400."""
    if not path.exists():
        return
    for item in path.rglob("*"):
        try:
            if item.is_dir():
                item.chmod(0o700)
            else:
                item.chmod(0o600)
        except OSError:
            pass
    try:
        path.chmod(0o700)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


class BackupService:
    def __init__(self, store, app_version: str = "0.2.0"):
        self.store = store
        self.files = store.files
        self.app_version = app_version
        self._op_lock = threading.Lock()
        self._registry_lock = threading.Lock()
        self._exports: dict[str, dict] = {}
        self._staged: dict[str, dict] = {}

    @property
    def tmp_dir(self) -> Path:
        return self.files.root / "uploads_tmp"

    def cleanup_stale(self, *, startup: bool = False):
        """Remove orphaned export/restore temp artifacts on startup or after expiry."""
        now_ts = time.time()
        with self._registry_lock:
            for reg in (self._exports, self._staged):
                expired = [tok for tok, meta in reg.items() if meta["expires_at"] <= now_ts]
                for tok in expired:
                    entry = reg.pop(tok, None)
                    if entry:
                        p = Path(entry["path"])
                        if p.is_dir():
                            _rmtree_force(p)
                        else:
                            p.unlink(missing_ok=True)
            active_paths = {
                Path(m["path"]).resolve()
                for reg in (self._exports, self._staged)
                for m in reg.values()
            }
        for pattern in ("export-*.zip", "export-*.db", "restore-*.zip", "restore-*.part", "restore-stage-*", "rollback-*"):
            for item in self.tmp_dir.glob(pattern):
                if item.resolve() in active_paths:
                    continue
                try:
                    age = now_ts - item.stat().st_mtime
                except OSError:
                    continue
                if startup or age > TOKEN_TTL_S:
                    if item.is_dir():
                        _rmtree_force(item)
                    else:
                        item.unlink(missing_ok=True)

    def current_summary(self) -> dict[str, int]:
        counts = _db_counts(self.store.path)
        fit_count, fit_bytes = _dir_stats(self.files.root / "raw_fit")
        json_count, json_bytes = _dir_stats(self.files.root / "raw_json")
        series_count, series_bytes = _dir_stats(self.files.root / "parsed_series")
        db_bytes = self.store.path.stat().st_size if self.store.path.exists() else 0
        return {
            **counts,
            "raw_fit_files": fit_count,
            "raw_json_files": json_count,
            "parsed_series_files": series_count,
            "total_bytes": db_bytes + fit_bytes + json_bytes + series_bytes,
        }

    def prepare_export(self, *, include_credentials: bool = True) -> dict:
        self.cleanup_stale()
        if not self._op_lock.acquire(blocking=False):
            raise PublicError("当前有数据迁移操作正在进行，请稍候", 409)
        token = uuid4().hex
        snap_db = self.tmp_dir / f"export-{token}.db"
        archive_path = self.tmp_dir / f"export-{token}.zip"
        try:
            summary = self.current_summary()
            free = shutil.disk_usage(self.tmp_dir).free
            estimated_needed = summary["total_bytes"] + SAFETY_FREE_BYTES
            if free < estimated_needed:
                raise PublicError("磁盘剩余空间不足，无法打包迁移文件", 507)

            # 1. Transactionally consistent SQLite snapshot via backup API
            with closing(self.store.connect()) as src_conn, closing(sqlite3.connect(snap_db)) as dst_conn:
                src_conn.backup(dst_conn)
                dst_conn.commit()
                schema_version = int(dst_conn.execute("PRAGMA user_version").fetchone()[0])
            snap_db.chmod(0o600)
            db_sha256 = _sha256_file(snap_db)
            snap_counts = _db_counts(snap_db)

            # 2. Snapshot secrets (excluding web_auth!) & file list under files.lock
            created_at = now()
            sanitized_secrets: bytes | None = None
            garmin_session_files: list[tuple[Path, str]] = []
            has_credentials = False

            with self.files.lock:
                if include_credentials:
                    if self.files.secrets.is_file():
                        raw_secrets = json.loads(self.files.secrets.read_bytes())
                        if isinstance(raw_secrets, dict):
                            exported = {k: v for k, v in raw_secrets.items() if k != "web_auth"}
                            if exported:
                                sanitized_secrets = dump(exported).encode("utf-8")
                                has_credentials = True
                    session_dir = self.files.root / "credentials" / "garmin_session"
                    if session_dir.is_dir():
                        for entry in sorted(session_dir.rglob("*")):
                            if entry.is_file() and not entry.is_symlink():
                                rel = entry.relative_to(self.files.root).as_posix()
                                garmin_session_files.append((entry, rel))
                                has_credentials = True

                data_files: dict[str, list[tuple[Path, str]]] = {}
                for dirname in DATA_DIRS:
                    base = self.files.root / dirname
                    items: list[tuple[Path, str]] = []
                    if base.is_dir():
                        for entry in sorted(base.rglob("*")):
                            if entry.is_file() and not entry.is_symlink():
                                items.append((entry, entry.relative_to(self.files.root).as_posix()))
                    data_files[dirname] = items

            full_counts = {
                **snap_counts,
                "raw_fit_files": len(data_files["raw_fit"]),
                "raw_json_files": len(data_files["raw_json"]),
                "parsed_series_files": len(data_files["parsed_series"]),
            }
            manifest = {
                "format": BACKUP_FORMAT,
                "format_version": BACKUP_FORMAT_VERSION,
                "app_version": self.app_version,
                "schema_version": schema_version,
                "created_at": created_at,
                "includes_credentials": has_credentials,
                "db_sha256": db_sha256,
                "counts": full_counts,
            }

            # 3. Assemble ZIP archive cleanly
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                zf.writestr("manifest.json", dump(manifest).encode("utf-8"))
                zf.write(snap_db, "run_analyzer.db")
                for dirname in DATA_DIRS:
                    for src_path, arcname in data_files[dirname]:
                        if not src_path.exists():
                            continue
                        comp = zipfile.ZIP_STORED if arcname.endswith(".gz") else zipfile.ZIP_DEFLATED
                        zf.write(src_path, arcname, compress_type=comp)
                if sanitized_secrets is not None:
                    zf.writestr("credentials/secrets.json", sanitized_secrets)
                for src_path, arcname in garmin_session_files:
                    if src_path.exists():
                        zf.write(src_path, arcname)

            archive_path.chmod(0o600)
            size_bytes = archive_path.stat().st_size
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            filename = f"chasqui-backup-{stamp}.zip"

            with self._registry_lock:
                self._exports[token] = {
                    "path": str(archive_path),
                    "filename": filename,
                    "size_bytes": size_bytes,
                    "expires_at": time.time() + TOKEN_TTL_S,
                }
            return {
                "token": token,
                "filename": filename,
                "size_bytes": size_bytes,
                "created_at": created_at,
                "includes_credentials": has_credentials,
                "counts": full_counts,
            }
        except Exception:
            archive_path.unlink(missing_ok=True)
            raise
        finally:
            snap_db.unlink(missing_ok=True)
            self._op_lock.release()

    def pop_export(self, token: str) -> tuple[Path, str]:
        self.cleanup_stale()
        with self._registry_lock:
            meta = self._exports.pop(token, None)
        if not meta:
            raise PublicError("导出文件已失效或已被下载，请重新打包", 404)
        path = Path(meta["path"])
        if not path.is_file():
            raise PublicError("导出文件不存在，请重新打包", 404)
        return path, meta["filename"]

    def _inspect_zip(self, zip_path: Path) -> dict:
        if not zipfile.is_zipfile(zip_path):
            raise PublicError("上传的文件不是有效的 ZIP 迁移包", 422)

        total_uncompressed = 0
        has_manifest = False
        has_db = False
        has_credentials = False
        file_counts = {d: 0 for d in DATA_DIRS}

        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                infos = zf.infolist()
                if len(infos) > MAX_ARCHIVE_MEMBERS:
                    raise PublicError("迁移包内文件数量超出安全上限", 422)
                for info in infos:
                    if info.is_dir():
                        continue
                    if _is_symlink(info):
                        raise PublicError("迁移包不允许包含符号链接", 422)
                    parts = _validate_archive_member(info.filename)
                    total_uncompressed += max(0, info.file_size)
                    if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                        raise PublicError("迁移包解压体积超出安全上限", 413)
                    if parts == ("manifest.json",):
                        has_manifest = True
                    elif parts == ("run_analyzer.db",):
                        has_db = True
                    elif parts[0] == "credentials":
                        has_credentials = True
                    elif parts[0] in file_counts:
                        file_counts[parts[0]] += 1

                if not has_manifest or not has_db:
                    raise PublicError("不是有效的 Chasqui 迁移包（缺少清单或数据库文件）", 422)

                try:
                    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise PublicError("迁移包清单损坏，无法解析", 422) from None

                if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
                    raise PublicError("不是有效的 Chasqui 迁移包格式", 422)
                if manifest.get("format_version") != BACKUP_FORMAT_VERSION:
                    raise PublicError("不支持该迁移包版本，请升级 Chasqui 后重试", 422)
                schema_ver = int(manifest.get("schema_version") or 0)
                if schema_ver <= 0 or schema_ver > MAX_SCHEMA_VERSION:
                    raise PublicError("迁移包数据库版本高于当前程序，请先升级 Chasqui", 422)
                expected_sha = str(manifest.get("db_sha256") or "")
                if len(expected_sha) != 64:
                    raise PublicError("迁移包缺少有效的数据库校验信息", 422)

                # Extract DB to temp file to verify SHA-256, SQLite integrity, schema, and relative paths
                with tempfile.NamedTemporaryFile(dir=self.tmp_dir, suffix=".db", delete=False) as tmp:
                    verify_db = Path(tmp.name)
                try:
                    hasher = hashlib.sha256()
                    with zf.open("run_analyzer.db", "r") as src, verify_db.open("wb") as dst:
                        while chunk := src.read(COPY_CHUNK):
                            hasher.update(chunk)
                            dst.write(chunk)
                    if hasher.hexdigest() != expected_sha:
                        raise PublicError("迁移包数据库校验失败，文件可能已损坏", 422)
                    db_counts = self._verify_sqlite_file(verify_db)
                finally:
                    verify_db.unlink(missing_ok=True)
        except zipfile.BadZipFile:
            raise PublicError("迁移包文件已损坏，无法解压", 422) from None

        return {
            "manifest": manifest,
            "uncompressed_bytes": total_uncompressed,
            "includes_credentials": has_credentials,
            "counts": {
                **db_counts,
                "raw_fit_files": file_counts["raw_fit"],
                "raw_json_files": file_counts["raw_json"],
                "parsed_series_files": file_counts["parsed_series"],
            },
        }

    @staticmethod
    def _verify_sqlite_file(db_path: Path) -> dict[str, int]:
        try:
            with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                integrity = conn.execute("PRAGMA integrity_check").fetchone()
                if not integrity or integrity[0] != "ok":
                    raise PublicError("迁移包中的数据库完整性检查未通过", 422)
                user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if user_ver > MAX_SCHEMA_VERSION:
                    raise PublicError("迁移包数据库版本高于当前程序，请先升级 Chasqui", 422)
                tables = {
                    row["name"]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if not REQUIRED_TABLES.issubset(tables):
                    raise PublicError("迁移包数据库缺少核心数据表", 422)
                for row in conn.execute(
                    "SELECT raw_fit_path,parsed_series_path,full_series_path FROM activities"
                ):
                    if not (
                        _validate_rel_db_path(row["raw_fit_path"])
                        and _validate_rel_db_path(row["parsed_series_path"])
                        and _validate_rel_db_path(row["full_series_path"])
                    ):
                        raise PublicError("迁移包包含不合法的内部文件路径", 422)
        except sqlite3.DatabaseError:
            raise PublicError("迁移包中的数据库文件已损坏", 422) from None
        return _db_counts(db_path)

    def stage_upload(self, uploaded_part: Path) -> dict:
        self.cleanup_stale()
        inspected = self._inspect_zip(uploaded_part)
        free = shutil.disk_usage(self.tmp_dir).free
        if inspected["uncompressed_bytes"] + SAFETY_FREE_BYTES > free:
            raise PublicError("目标服务器磁盘空间不足，无法导入该迁移包", 507)

        token = uuid4().hex
        staged_zip = self.tmp_dir / f"restore-{token}.zip"
        uploaded_part.chmod(0o600)
        uploaded_part.replace(staged_zip)
        size_bytes = staged_zip.stat().st_size
        manifest = inspected["manifest"]

        with self._registry_lock:
            self._staged[token] = {
                "path": str(staged_zip),
                "uncompressed_bytes": inspected["uncompressed_bytes"],
                "includes_credentials": inspected["includes_credentials"],
                "counts": inspected["counts"],
                "expected_db_sha256": manifest["db_sha256"],
                "expires_at": time.time() + TOKEN_TTL_S,
            }

        return {
            "token": token,
            "created_at": manifest.get("created_at"),
            "app_version": manifest.get("app_version"),
            "schema_version": manifest.get("schema_version"),
            "includes_credentials": inspected["includes_credentials"],
            "size_bytes": size_bytes,
            "uncompressed_bytes": inspected["uncompressed_bytes"],
            "counts": inspected["counts"],
            "current_counts": self.current_summary(),
        }

    def discard_staged(self, token: str):
        with self._registry_lock:
            meta = self._staged.pop(token, None)
        if meta:
            Path(meta["path"]).unlink(missing_ok=True)

    def restore(
        self,
        token: str,
        *,
        restore_credentials: bool = True,
        pause_services=None,
        resume_services=None,
    ) -> dict:
        self.cleanup_stale()
        if not self._op_lock.acquire(blocking=False):
            raise PublicError("当前有数据迁移操作正在进行，请稍候", 409)
        stage_dir: Path | None = None
        rollback_dir: Path | None = None
        try:
            with self._registry_lock:
                meta = self._staged.get(token)
            if not meta:
                raise PublicError("迁移包已过期或不存在，请重新上传", 404)
            staged_zip = Path(meta["path"])
            if not staged_zip.is_file():
                raise PublicError("迁移包临时文件已丢失，请重新上传", 404)

            active = self.store.one(
                "SELECT task_id FROM background_tasks WHERE status IN ('running','queued') LIMIT 1"
            )
            if active:
                raise PublicError("当前有正在执行的后台任务，请等待完成或暂停后再导入迁移包", 409)

            free = shutil.disk_usage(self.tmp_dir).free
            if meta["uncompressed_bytes"] + SAFETY_FREE_BYTES > free:
                raise PublicError("磁盘空间不足，无法完成导入", 507)

            # 1. Extract safely into isolated staging directory
            op_id = uuid4().hex
            stage_dir = self.tmp_dir / f"restore-stage-{op_id}"
            stage_dir.mkdir(mode=0o700, parents=True)
            extracted_bytes = 0
            with zipfile.ZipFile(staged_zip, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    if _is_symlink(info):
                        raise PublicError("迁移包不允许包含符号链接", 422)
                    parts = _validate_archive_member(info.filename)
                    target = stage_dir.joinpath(*parts)
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        while chunk := src.read(COPY_CHUNK):
                            extracted_bytes += len(chunk)
                            if extracted_bytes > MAX_UNCOMPRESSED_BYTES:
                                raise PublicError("迁移包解压体积超出安全上限", 413)
                            dst.write(chunk)

            staged_db = stage_dir / "run_analyzer.db"
            if not staged_db.is_file() or _sha256_file(staged_db) != meta["expected_db_sha256"]:
                raise PublicError("迁移包数据库校验失败，已中止导入", 422)
            self._verify_sqlite_file(staged_db)

            # 2. Quiesce background workers, perform atomic directory + DB swap with full rollback
            if pause_services:
                pause_services()
            try:
                # Re-verify no task started racing right before pause
                active_after = self.store.one(
                    "SELECT task_id FROM background_tasks WHERE status IN ('running','queued') LIMIT 1"
                )
                if active_after:
                    raise PublicError("检测到有后台任务正在运行，请先暂停后再导入", 409)

                with self.files.lock:
                    target_web_auth = self.files.secret("web_auth")
                    rollback_dir = self.tmp_dir / f"rollback-{op_id}"
                    rollback_dir.mkdir(mode=0o700, parents=True)

                    moved_dirs: list[str] = []
                    moved_db_files: list[str] = []
                    staged_creds = stage_dir / "credentials"
                    will_replace_creds = bool(
                        restore_credentials and meta["includes_credentials"] and staged_creds.is_dir()
                    )
                    dirs_to_swap = (*DATA_DIRS, "credentials") if will_replace_creds else DATA_DIRS
                    try:
                        # Move live data dirs (and credentials if replacing) to rollback dir
                        for name in dirs_to_swap:
                            live = self.files.root / name
                            if live.exists():
                                live.replace(rollback_dir / name)
                                moved_dirs.append(name)

                        # Move live SQLite DB and its WAL/SHM sidecars to rollback dir
                        for suffix in ("", "-wal", "-shm"):
                            db_file = Path(str(self.store.path) + suffix)
                            if db_file.exists():
                                db_file.replace(rollback_dir / db_file.name)
                                moved_db_files.append(db_file.name)

                        # Place restored data directories with hardened permissions
                        for name in DATA_DIRS:
                            src_dir = stage_dir / name
                            dst_dir = self.files.root / name
                            if src_dir.is_dir():
                                src_dir.replace(dst_dir)
                            else:
                                dst_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                            file_mode = 0o400 if name in {"raw_fit", "raw_json"} else 0o600
                            _chmod_tree(dst_dir, dir_mode=0o700, file_mode=file_mode)

                        # Reconstruct credentials (always preserve destination server's web_auth!)
                        restored_creds = False
                        if will_replace_creds:
                            live_creds = self.files.root / "credentials"
                            live_creds.mkdir(mode=0o700, parents=True, exist_ok=True)
                            staged_session = staged_creds / "garmin_session"
                            if staged_session.is_dir():
                                staged_session.replace(live_creds / "garmin_session")
                                _chmod_tree(live_creds / "garmin_session", dir_mode=0o700, file_mode=0o600)
                                restored_creds = True
                            merged_secrets: dict = {}
                            staged_secrets_file = staged_creds / "secrets.json"
                            if staged_secrets_file.is_file():
                                parsed = json.loads(staged_secrets_file.read_bytes())
                                if isinstance(parsed, dict):
                                    merged_secrets = {k: v for k, v in parsed.items() if k != "web_auth"}
                                    if merged_secrets:
                                        restored_creds = True
                            if target_web_auth:
                                merged_secrets["web_auth"] = target_web_auth
                            if merged_secrets:
                                atomic_write(self.files.secrets, dump(merged_secrets).encode("utf-8"), 0o600)
                            live_creds.chmod(0o700)

                        # Place restored SQLite database cleanly (zero stale -wal / -shm)
                        staged_db.chmod(0o600)
                        staged_db.replace(self.store.path)
                        self._finalize_restored_db()
                    except Exception:
                        # Automatic full rollback on any failure
                        for suffix in ("", "-wal", "-shm"):
                            Path(str(self.store.path) + suffix).unlink(missing_ok=True)
                        for db_name in moved_db_files:
                            rb_file = rollback_dir / db_name
                            if rb_file.exists():
                                rb_file.replace(self.files.root / db_name)
                        for name in dirs_to_swap:
                            live = self.files.root / name
                            if live.exists():
                                _rmtree_force(live)
                            rb_dir = rollback_dir / name
                            if rb_dir.exists():
                                rb_dir.replace(live)
                            elif name in moved_dirs:
                                live.mkdir(mode=0o700, parents=True, exist_ok=True)
                        raise

                # Clean up rollback & staged archive after committed swap
                _rmtree_force(rollback_dir)
                rollback_dir = None
                with self._registry_lock:
                    self._staged.pop(token, None)
                staged_zip.unlink(missing_ok=True)

                return {
                    "ok": True,
                    "counts": self.current_summary(),
                    "restored_credentials": restored_creds,
                    "preserved_web_auth": bool(target_web_auth),
                }
            finally:
                if resume_services:
                    resume_services()
        finally:
            if stage_dir and stage_dir.exists():
                _rmtree_force(stage_dir)
            if rollback_dir and rollback_dir.exists():
                _rmtree_force(rollback_dir)
            self._op_lock.release()

    def _finalize_restored_db(self):
        schema_sql = Path(__file__).resolve().parents[1] / "db" / "schema.sql"
        with closing(self.store.connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            conn.executescript(schema_sql.read_text())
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
            # Prevent phantom old tasks or half-sent notifications from firing on the new server
            conn.execute(
                """UPDATE background_tasks
                   SET status='interrupted', pause_requested=0,
                       current_stage='interrupted',
                       current_message='已从迁移包导入，原未完成任务已停止'
                   WHERE status IN ('running','queued')"""
            )
            conn.execute(
                """UPDATE notification_outbox
                   SET status='uncertain', last_error='迁移导入时原发送状态待确认'
                   WHERE status='sending'"""
            )
            conn.commit()
        self.store.path.chmod(0o600)
