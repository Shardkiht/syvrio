"""主库在线热备、.zip 快照打包、滚动清理与调度状态持久化。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.time import serialize_timestamp

from ..... import __version__
from ....infra.observability.diagnostics import record_event
from ....infra.persistence.backup import DATABASE_FILENAME, MANIFEST_FILENAME
from ....infra.persistence.database import (
    database_path,
    encode,
    require_current_schema,
    transaction,
)

SNAPSHOT_NAME_RE = re.compile(r"^syvrio-\d{8}-\d{6}(?:-\d+)?\.zip$")
SNAPSHOT_KEY_RE = re.compile(r"^syvrio-(\d{8}-\d{6})(?:-(\d+))?\.zip$")


def _snapshot_sort_key(path: Path) -> tuple[str, int]:
    """同秒多份快照按 (时间戳, 序号) 排序，序号按数值而非字符串比较。"""
    match = SNAPSHOT_KEY_RE.match(path.name)
    if match is None:
        return ("", -1)
    return (match.group(1), int(match.group(2) or 0))


def _vault_backup_subdir(paths: SyvrioPaths) -> str | None:
    """默认 vault 目录直接落到同级 backups/；同父目录下其他名称的 Vault 各自隔离在子目录。"""
    name = paths.vault_dir.name
    if name == "vault":
        return None
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-") or "vault"
    if safe != name or safe in {".", ".."}:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
        return f"{safe}-{digest}"
    return safe


def backups_dir(paths: SyvrioPaths) -> Path:
    root = paths.vault_dir.parent / "backups"
    subdir = _vault_backup_subdir(paths)
    return root if subdir is None else root / subdir


def list_snapshots(paths: SyvrioPaths) -> list[Path]:
    """按文件名（时间戳）降序返回当前 Vault 专属备份目录下的合法快照文件。"""
    root = paths.vault_dir.parent / "backups"
    directory = backups_dir(paths)
    if root.is_symlink() or directory.is_symlink() or not directory.is_dir():
        return []
    files = [
        item
        for item in directory.iterdir()
        if item.is_file() and not item.is_symlink() and SNAPSHOT_NAME_RE.match(item.name)
    ]
    files.sort(key=_snapshot_sort_key, reverse=True)
    return files


def read_backup_state(paths: SyvrioPaths) -> dict:
    if not database_path(paths).is_file():
        return {}
    try:
        with transaction(paths, write=False) as db:
            row = db.execute("SELECT state FROM backup_state WHERE singleton=1").fetchone()
        if not row:
            return {}
        data = json.loads(row["state"])
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, sqlite3.Error) as exc:
        record_event("degraded.backup_state", exc)
        return {}


def write_backup_state(paths: SyvrioPaths, state: dict) -> bool:
    try:
        with transaction(paths) as db:
            db.execute(
                """INSERT INTO backup_state(singleton, state) VALUES(1, ?)
                   ON CONFLICT(singleton) DO UPDATE SET state=excluded.state""",
                (encode(state),),
            )
        return True
    except (OSError, ValueError, sqlite3.Error) as exc:
        record_event("degraded.backup_state", exc)
        return False


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _hot_copy_database(source: Path, target: Path) -> None:
    if not source.is_file() or source.is_symlink() or source.resolve() != source:
        raise ValueError("Missing or redirected Vault database.")
    if any(
        source.with_name(source.name + suffix).is_symlink()
        for suffix in ("-wal", "-shm", "-journal")
    ):
        raise ValueError("Redirected database journal.")
    uri = source.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as live, closing(sqlite3.connect(target)) as db:
        live.backup(db)
        require_current_schema(db)
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Database integrity check failed.")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _unique_target(directory: Path, local_now: datetime) -> Path:
    stem = f"syvrio-{local_now.strftime('%Y%m%d-%H%M%S')}"
    timestamp = stem[len("syvrio-") :]
    highest = -1
    for item in directory.iterdir():
        match = SNAPSHOT_KEY_RE.match(item.name)
        if match is not None and match.group(1) == timestamp:
            highest = max(highest, int(match.group(2) or 0))
    counter = highest + 1
    candidate = directory / (f"{stem}.zip" if counter == 0 else f"{stem}-{counter}.zip")
    while candidate.exists():
        counter += 1
        candidate = directory / f"{stem}-{counter}.zip"
    return candidate


def create_snapshot_zip(
    paths: SyvrioPaths, *, keep: int, local_now: datetime, utc_now: datetime
) -> tuple[str, int, int]:
    """在线热备主库并原子写入当前 Vault 的备份目录，同时按 keep 滚动清理。"""
    source_db = database_path(paths)
    root = paths.vault_dir.parent / "backups"
    directory = backups_dir(paths)
    if root.is_symlink() or directory.is_symlink():
        raise ValueError("Backup directory cannot be a symbolic link.")
    directory.mkdir(parents=True, exist_ok=True)
    if root.resolve() != root.absolute() or directory.resolve() != directory.absolute():
        raise ValueError("Backup directory cannot be redirected.")

    created_at = serialize_timestamp(utc_now)
    with TemporaryDirectory(dir=directory, prefix=".syvrio-backup-") as temp:
        staging = Path(temp)
        copied_db = staging / DATABASE_FILENAME
        _hot_copy_database(source_db, copied_db)
        digest = _sha256(copied_db)
        db_size = copied_db.stat().st_size
        manifest = encode(
            {
                "version": 1,
                "kind": "snapshot",
                "vault": paths.vault_dir.name,
                "created_at": created_at,
                "app_version": __version__,
                "files": {DATABASE_FILENAME: digest},
                "size": db_size,
            }
        )
        temp_zip = staging / "snapshot.zip"
        with zipfile.ZipFile(
            temp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zf:
            zf.write(copied_db, arcname=DATABASE_FILENAME)
            zf.writestr(MANIFEST_FILENAME, manifest.encode("utf-8"))
        with zipfile.ZipFile(temp_zip, "r") as zf:
            if zf.testzip() is not None:
                raise ValueError("Backup archive CRC verification failed.")
        target = _unique_target(directory, local_now)
        os.replace(temp_zip, target)
        zip_size = target.stat().st_size

    pruned = 0
    snapshots = list_snapshots(paths)
    for stale in snapshots[max(1, keep) :]:
        try:
            stale.unlink(missing_ok=True)
            pruned += 1
        except OSError:
            pass
    return target.name, zip_size, pruned
