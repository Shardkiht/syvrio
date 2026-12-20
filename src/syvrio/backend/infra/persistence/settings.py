"""Vault 主库中的通用键值设置表（JSON 值）。"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.time import utc_timestamp

from .database import database_path, encode, transaction


def read_all_settings(paths: SyvrioPaths) -> dict[str, Any]:
    """读取全部动态设置；Vault 尚未建库时返回空字典。"""
    if not database_path(paths).is_file():
        return {}
    with transaction(paths, write=False) as db:
        rows = db.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
    return {str(row["key"]): json.loads(row["value"]) for row in rows}


def read_setting(paths: SyvrioPaths, key: str) -> Any | None:
    """读取单项设置；键不存在或尚未建库时返回 None。"""
    if not database_path(paths).is_file():
        return None
    with transaction(paths, write=False) as db:
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return None if row is None else json.loads(row["value"])


def write_settings(
    paths: SyvrioPaths,
    updates: Mapping[str, Any] | None = None,
    deletes: Iterable[str] = (),
) -> None:
    """在单次事务中原子更新或移除多项设置。"""
    to_write = dict(updates or {})
    to_delete = tuple(dict.fromkeys(deletes))
    if not to_write and not to_delete:
        return
    if not to_write and not database_path(paths).is_file():
        return
    now = utc_timestamp()
    with transaction(paths) as db:
        for key in to_delete:
            db.execute("DELETE FROM settings WHERE key=?", (key,))
        for key, value in to_write.items():
            db.execute(
                """INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, encode(value), now),
            )


def write_setting(paths: SyvrioPaths, key: str, value: Any) -> None:
    """写入单项设置。"""
    write_settings(paths, updates={key: value})


def delete_setting(paths: SyvrioPaths, key: str) -> None:
    """移除单项设置，恢复为默认值。"""
    write_settings(paths, deletes=(key,))
