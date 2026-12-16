"""持有源 Vault 租约后，生成可独立还原的数据备份，支持目录备份与 .zip 快照还原。"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .attachment_objects import original_path
from .database import encode, require_current_schema

DATABASE_FILENAME = "syvrio.sqlite3"
MANIFEST_FILENAME = "manifest.json"
SNAPSHOT_MEMBERS = frozenset({DATABASE_FILENAME, MANIFEST_FILENAME})


def _require_regular_file(path: Path) -> None:
    if not path.is_file() or path.is_symlink() or path.resolve() != path:
        raise ValueError("Missing or redirected backup member.")


def _digest(path: Path) -> str:
    _require_regular_file(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _snapshot(path: Path, target: Path, checksums: dict[str, str] | None) -> None:
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Redirected database.")
    uri = path.as_uri() + "?mode=ro"
    if checksums is not None:
        if _digest(path) != checksums.get(path.name):
            raise ValueError(f"Database checksum mismatch: {path.name}")
        # 归档成员已经过校验并完成检查点，恢复只读取清单覆盖的数据库内容。
        uri += "&immutable=1"
    elif any(
        path.with_name(path.name + suffix).is_symlink() for suffix in ("-wal", "-shm", "-journal")
    ):
        raise ValueError("Redirected database journal.")
    with closing(sqlite3.connect(uri, uri=True)) as live, closing(sqlite3.connect(target)) as db:
        live.backup(db)
        require_current_schema(db)
        if (
            db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("Database integrity check failed.")


def _extract_snapshot_zip(archive: Path, staging: Path) -> Path:
    """校验并安全解包 .zip 快照到临时目录，拒绝路径穿越和多余成员。"""
    if archive.is_symlink() or not archive.is_file():
        raise ValueError("Missing or redirected backup archive.")
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            if zf.testzip() is not None:
                raise ValueError("Backup archive integrity check failed.")
            names = set(zf.namelist())
            if names != SNAPSHOT_MEMBERS:
                raise ValueError("Invalid snapshot archive members.")
            for member in SNAPSHOT_MEMBERS:
                (staging / member).write_bytes(zf.read(member))
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid backup archive.") from exc
    return staging


def _clear_restore_ephemeral_tables(db: sqlite3.Connection) -> None:
    for table in ("git_sync", "backup_state"):
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM file_cleanup")


def assemble(source: Path, destination: Path, *, restore: bool = False):
    raw_source = source
    source = source.resolve(strict=True)
    destination = destination.absolute()
    if (
        destination.resolve() != destination
        or destination.exists()
        or destination.is_relative_to(source)
    ):
        raise ValueError("Choose a new directory outside the source.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    name = DATABASE_FILENAME

    with TemporaryDirectory(dir=destination.parent, prefix=".syvrio-copy-") as temp:
        working_source = source
        if restore and source.is_file() and source.suffix.lower() == ".zip":
            if raw_source.is_symlink():
                raise ValueError("Missing or redirected backup archive.")
            staging = Path(temp) / "extracted"
            staging.mkdir(mode=0o700)
            working_source = _extract_snapshot_zip(source, staging)

        checksums = None
        is_snapshot = False
        manifest = working_source / MANIFEST_FILENAME
        if restore:
            _require_regular_file(manifest)
            ledger = json.loads(manifest.read_text(encoding="utf-8"))
            if ledger.get("version") != 1 or not isinstance(ledger.get("files"), dict):
                raise ValueError("Invalid backup manifest.")
            checksums = ledger["files"]
            is_snapshot = ledger.get("kind") == "snapshot"

        def copy(rel):
            path = working_source / rel
            target = out / rel
            if path.resolve() != path:
                raise ValueError("Redirected backup member.")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            return _digest(target)

        out = Path(temp) / "vault"
        out.mkdir(mode=0o700)
        _snapshot(working_source / name, out / name, checksums)
        with closing(sqlite3.connect(out / name)) as db:
            hashes = {}
            if not is_snapshot:
                for digest, size in db.execute(
                    "SELECT DISTINCT sha256,size FROM attachments ORDER BY sha256"
                ):
                    original = original_path(working_source / "attachments", digest)
                    rel = original.relative_to(working_source).as_posix()
                    hashes[rel] = copy(rel)
                    if hashes[rel] != digest or (out / rel).stat().st_size != size:
                        raise ValueError("Attachment verification failed.")
            if restore and "SOUL.md" in checksums:
                hashes["SOUL.md"] = copy("SOUL.md")
            if restore:
                if hashes != {k: v for k, v in checksums.items() if k != name}:
                    raise ValueError("Backup file manifest differs from database references.")
                with db:
                    _clear_restore_ephemeral_tables(db)
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if not restore:
            hashes[name] = _digest(out / name)
            (out / MANIFEST_FILENAME).write_text(
                encode({"version": 1, "files": hashes}), encoding="utf-8"
            )
        out.rename(destination)
    return destination
