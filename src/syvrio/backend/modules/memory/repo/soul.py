"""Soul 人设的 SQLite 主库持久化。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.time import utc_timestamp

from ....infra.persistence.database import DatabaseError, database_path, transaction

# 新 Vault 的默认人设和聊天缺省人设使用同一份文本。
DEFAULT_PERSONA = "你是用户的个人记忆助手，运行在本地终端，拥有跨会话的长期记忆。"

SOUL_MAX_TOKENS = 10_000


def _to_paths(location: SyvrioPaths | Path) -> SyvrioPaths:
    if isinstance(location, SyvrioPaths):
        return location
    return SyvrioPaths(location, location)


def _normalize(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.endswith("\n"):
        normalized = normalized[:-1]
    return normalized


def is_vault_initialized(paths: SyvrioPaths) -> bool:
    """Vault 只有在完成初始化并写入 soul 记录后才算已初始化；仅提前建库写入 settings 不算。"""
    if not database_path(paths).is_file():
        return False
    try:
        with transaction(paths, write=False) as db:
            return db.execute("SELECT 1 FROM soul WHERE singleton=1").fetchone() is not None
    except sqlite3.OperationalError as exc:
        if (exc.sqlite_errorcode & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise DatabaseError(ErrorMessage.VAULT_DATABASE_IS_CURRENTLY_BUSY) from exc
        return False
    except (DatabaseError, sqlite3.Error, OSError):
        return False


def ensure_soul_initialized(paths: SyvrioPaths, *, seed_default: bool = True) -> None:
    """确保主库 soul 表已有记录；缺失时按需写入默认人设。"""
    with transaction(paths) as db:
        if db.execute("SELECT 1 FROM soul WHERE singleton=1").fetchone():
            return
        if not seed_default:
            return
        db.execute(
            "INSERT INTO soul(singleton, body, updated_at) VALUES(1, ?, ?)",
            (DEFAULT_PERSONA, utc_timestamp()),
        )


def load_persona(location: SyvrioPaths | Path) -> str:
    """读取主库中的人设正文；尚未初始化或为空时返回空串。"""
    paths = _to_paths(location)
    if database_path(paths).is_file():
        with transaction(paths, write=False) as db:
            row = db.execute("SELECT body FROM soul WHERE singleton=1").fetchone()
            if row is not None:
                return str(row["body"]).strip()
    return ""


def read_soul_document(location: SyvrioPaths | Path) -> tuple[str, bool]:
    """读取完整编辑文本与存在状态。"""
    paths = _to_paths(location)
    if database_path(paths).is_file():
        with transaction(paths, write=False) as db:
            row = db.execute("SELECT body FROM soul WHERE singleton=1").fetchone()
            if row is not None:
                return str(row["body"]), True
    return "", False


def save_soul_document(location: SyvrioPaths | Path, text: str) -> str:
    """校验并规范化人设正文，原子写入主库 soul 表。"""
    if "\x00" in text:
        raise ValueError(ErrorMessage.SOUL_TEXT_CONTAINS_NULL_BYTES)
    paths = _to_paths(location)
    normalized = _normalize(text)
    with transaction(paths) as db:
        db.execute(
            """INSERT INTO soul(singleton, body, updated_at) VALUES(1, ?, ?)
               ON CONFLICT(singleton) DO UPDATE SET body=excluded.body, updated_at=excluded.updated_at""",
            (normalized, utc_timestamp()),
        )
    return normalized
