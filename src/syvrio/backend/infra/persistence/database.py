"""按线程和 asyncio 任务划分连接；子操作加入当前工作单元并使用保存点。"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from syvrio.backend.infra.base.errors import SyvrioError
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.paths import same_storage_path


@dataclass
class Unit:
    path: Path
    connection: sqlite3.Connection
    owner: tuple
    writable: bool
    depth: int = 0
    preparing: list[Callable[[sqlite3.Connection], None]] = field(default_factory=list)
    committed: list = field(default_factory=list)


APPLICATION_ID = int.from_bytes(b"SYVR", "big")


def _schema_statements() -> list[str]:
    sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    statements: list[str] = []
    statement = ""
    for line in sql.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            statements.append(statement)
            statement = ""
    if statement.strip():
        raise DatabaseError("Incomplete schema.")
    return statements


_SETTINGS_TABLE_RE = re.compile(
    r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?settings\b", re.IGNORECASE
)


def _settings_table_sql() -> str:
    for statement in _schema_statements():
        stripped = statement.lstrip()
        if _SETTINGS_TABLE_RE.match(stripped):
            if re.match(r"^CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\b", stripped, re.IGNORECASE):
                return stripped
            return re.sub(
                r"^(CREATE\s+TABLE)\s+",
                r"\1 IF NOT EXISTS ",
                stripped,
                count=1,
                flags=re.IGNORECASE,
            )
    raise DatabaseError("Missing settings table definition in schema.sql.")


def _has_settings_table(db: sqlite3.Connection) -> bool:
    return bool(
        db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='settings'").fetchone()
    )


class DatabaseError(SyvrioError, ValueError):
    """数据库结构、归属或事务用法无效。"""


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


_current: ContextVar[Unit | None] = ContextVar("syvrio_db_unit", default=None)


def _owner() -> tuple:
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return threading.get_ident(), task


def database_path(paths: SyvrioPaths) -> Path:
    return paths.vault_dir / "syvrio.sqlite3"


def _ensure_settings_table(db: sqlite3.Connection) -> None:
    if _has_settings_table(db):
        return
    ddl = _settings_table_sql()
    if db.in_transaction:
        db.execute(ddl)
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute(ddl)
        db.commit()
    except BaseException:
        db.rollback()
        raise


_OBSOLETE_MEMORY_TRIGGERS = (
    "rev_memories_insert",
    "rev_memories_update",
    "rev_memories_delete",
    "history_memories_INSERT",
    "history_memories_UPDATE",
)


def _trigger_sql(db: sqlite3.Connection, name: str) -> str | None:
    row = db.execute(
        "SELECT sql FROM sqlite_schema WHERE type='trigger' AND name=?", (name,)
    ).fetchone()
    return row[0] if row is not None else None


_OBSOLETE_EXPORT_TRIGGER_RE = re.compile(r"^export_[A-Za-z0-9_]+$")


def _obsolete_export_triggers(db: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='trigger' AND name LIKE 'export\\_%' ESCAPE '\\'"
        ).fetchall()
        if _OBSOLETE_EXPORT_TRIGGER_RE.fullmatch(row[0])
    ]


def _memory_trigger_sync_needed(db: sqlite3.Connection) -> bool:
    placeholders = ",".join("?" for _ in _OBSOLETE_MEMORY_TRIGGERS)
    if db.execute(
        f"SELECT 1 FROM sqlite_schema WHERE type='trigger' AND name IN ({placeholders}) LIMIT 1",
        _OBSOLETE_MEMORY_TRIGGERS,
    ).fetchone():
        return True
    if _obsolete_export_triggers(db):
        return True
    if db.execute("SELECT 1 FROM revisions WHERE domain='git_export' LIMIT 1").fetchone():
        return True
    trigger_sql = _trigger_sql(db, "topic_visibility")
    if trigger_sql is None or "title" in trigger_sql.lower():
        return True
    topic_insert_sql = _trigger_sql(db, "history_topics_INSERT")
    if topic_insert_sql is not None and "update revisions" in topic_insert_sql.lower():
        return True
    return db.execute("SELECT 1 FROM revisions WHERE domain='topics'").fetchone() is None


def _apply_memory_trigger_sync(db: sqlite3.Connection) -> None:
    for name in _OBSOLETE_MEMORY_TRIGGERS:
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
    for name in _obsolete_export_triggers(db):
        db.execute(f'DROP TRIGGER IF EXISTS "{name}"')
    db.execute("DELETE FROM revisions WHERE domain='git_export'")
    trigger_sql = _trigger_sql(db, "topic_visibility")
    if trigger_sql is None or "title" in trigger_sql.lower():
        db.execute("DROP TRIGGER IF EXISTS topic_visibility")
        db.execute("""CREATE TRIGGER topic_visibility AFTER UPDATE OF archived ON topics
        WHEN new.archived<>old.archived BEGIN
            UPDATE revisions SET version=version+1 WHERE domain='memories';
        END""")
    topic_insert_sql = _trigger_sql(db, "history_topics_INSERT")
    if topic_insert_sql is not None and "update revisions" in topic_insert_sql.lower():
        db.execute("DROP TRIGGER IF EXISTS history_topics_INSERT")
        db.execute("""CREATE TRIGGER history_topics_INSERT BEFORE INSERT ON topics
            WHEN NOT EXISTS(SELECT 1 FROM topics WHERE name=NEW.name) BEGIN
                INSERT INTO topic_versions(name,commit_id,archived) SELECT NEW.name,coalesce(reserved,version),NEW.archived FROM revisions WHERE domain='evidence'
                ON CONFLICT DO UPDATE SET archived=excluded.archived;
            END""")
    db.execute("INSERT OR IGNORE INTO revisions(domain,version) VALUES ('topics',0)")


def _sync_memory_triggers_and_revisions(db: sqlite3.Connection) -> None:
    if not _memory_trigger_sync_needed(db):
        return
    if db.in_transaction:
        _apply_memory_trigger_sync(db)
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        if _memory_trigger_sync_needed(db):
            _apply_memory_trigger_sync(db)
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _check_layout(db: sqlite3.Connection) -> None:
    # 只编译查询来核对当前读写需要的结构，不扫描聊天记录。
    try:
        db.execute("""SELECT sess.pinned_at, t.description, soul.body, bs.state,
                        e.distilled, e.reasoning, e.tool_preview, e.tool_length, s.ready,
                        a.size, u.reason, u.resume_at,
                        v.reserved, m.commit_id, i.commit_id, tv.commit_id, l.memory_version,
                        log.reverts, log.memory_change, j.checkpoint, j.evidence_commit,
                        ms.first_revision, ms.second_revision, ms.kind, ms.state
                   FROM sessions sess, topics t, soul, backup_state bs,
                        session_events e, search_signatures s, attachments a,
                        provider_pauses u, revisions v, memory_versions m,
                        inference_versions i, topic_versions tv, inference_sources l,
                        audit log, jobs j, maintenance_suggestions ms LIMIT 0""")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_ERROR:
            raise
        raise DatabaseError("The Vault database does not have the current Syvrio layout.") from exc


def require_current_schema(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
        raise DatabaseError("The configured database does not belong to Syvrio.")
    _check_layout(db)
    if not _has_settings_table(db):
        raise DatabaseError("The Vault database does not have the current Syvrio layout.")


def _initialize(db: sqlite3.Connection) -> None:
    owner, pages = db.execute(
        "SELECT application_id,page_count FROM pragma_application_id,pragma_page_count"
    ).fetchone()
    if owner == APPLICATION_ID:
        _check_layout(db)
        _ensure_settings_table(db)
        _sync_memory_triggers_and_revisions(db)
        return
    if owner or pages:
        raise DatabaseError("Choose an empty database or an existing Syvrio Vault.")
    # 只为新库取得写锁。并发首次打开时，等待方复核先取得锁的一方已提交的结构。
    db.execute("BEGIN IMMEDIATE")
    owner = db.execute("PRAGMA application_id").fetchone()[0]
    if owner == APPLICATION_ID:
        db.commit()
        _check_layout(db)
        _ensure_settings_table(db)
        _sync_memory_triggers_and_revisions(db)
        return
    if owner or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
        db.rollback()
        raise DatabaseError("The configured database does not belong to Syvrio.")
    _create_schema(db)
    db.commit()


def _create_schema(db: sqlite3.Connection) -> None:
    # 逐条执行，保证当前表、索引、触发器和应用标识在同一事务内发布。
    for statement in _schema_statements():
        db.execute(statement)
    # memories 的内容版本由记忆仓储按业务语义推进；其余域暂保留机械触发器。
    for domain in ("inferences", "candidates"):
        for event in ("insert", "update", "delete"):
            db.execute(f"""CREATE TRIGGER rev_{domain}_{event} AFTER {event} ON {domain}
                BEGIN UPDATE revisions SET version=version+1 WHERE domain='{domain}'; END""")
    db.execute(f"PRAGMA application_id={APPLICATION_ID}")
    _install_projections(db)


def _install_projections(db: sqlite3.Connection) -> None:
    from . import evidence_schema, projection_revisions, session_indexes, usage_schema

    evidence_schema.install(db)
    session_indexes.install(db)
    projection_revisions.install(db)
    usage_schema.install(db)


def keep_wal_open(paths: SyvrioPaths) -> sqlite3.Connection:
    """由持有 Vault 的后端保留无事务连接，短事务关闭时无需反复清空 WAL。"""
    with transaction(paths):
        pass
    db = sqlite3.connect(database_path(paths), isolation_level=None, check_same_thread=False)
    try:
        db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone()
        return db
    except BaseException:
        db.close()
        raise


def transaction_mode() -> str | None:
    """返回当前任务的事务模式，用于决定是否可以共享或发布缓存。"""
    unit = _current.get()
    if unit is None or unit.owner != _owner():
        return None
    return "write" if unit.writable else "read"


def before_commit(callback: Callable[[sqlite3.Connection], None]) -> None:
    """登记当前写事务提交前的动作；保存点回滚时同时撤销登记。"""
    unit = _current.get()
    if unit is None or unit.owner != _owner() or not unit.writable:
        raise DatabaseError("Commit preparation outside its write transaction.")
    unit.preparing.append(callback)


def on_commit(callback):
    unit = _current.get()
    if unit is None or unit.owner != _owner():
        raise DatabaseError("Commit callback outside its transaction.")
    unit.committed.append(callback)


def after_commit(callback: Callable[[], None]) -> None:
    """没有活动事务时立即发布，嵌套事务回滚时随之丢弃。"""
    if transaction_mode() is None:
        callback()
    else:
        on_commit(callback)


@contextmanager
def wal_connection(
    path: Path, *, initialize: Callable[[sqlite3.Connection], None] | None = None
) -> Iterator[sqlite3.Connection]:
    """主库和派生缓存使用独立的 WAL，同时遵守同一套并发打开和刷盘设置。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("PRAGMA busy_timeout=10000")
        if initialize is not None:
            initialize(db)
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            deadline = time.monotonic() + 10
            while True:
                try:
                    mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                    break
                except sqlite3.OperationalError as exc:
                    if (
                        exc.sqlite_errorcode & 255 != sqlite3.SQLITE_BUSY
                        or time.monotonic() >= deadline
                    ):
                        raise
                    time.sleep(0.025)
            if mode != "wal":
                raise DatabaseError("WAL is unavailable for this database.")
        db.execute("PRAGMA synchronous=FULL")
        yield db
    finally:
        db.close()


@contextmanager
def transaction(paths: SyvrioPaths, *, write: bool = True) -> Iterator[sqlite3.Connection]:
    if sqlite3.sqlite_version_info < (3, 38, 0):
        raise DatabaseError("Syvrio requires SQLite 3.38 or later for built-in JSON support.")
    path = database_path(paths)
    owner = _owner()
    parent = _current.get()
    if parent is not None and parent.owner == owner:
        if not same_storage_path(path, parent.path) or write and not parent.writable:
            raise DatabaseError(
                "A nested operation cannot switch databases or promote a read snapshot."
            )
        db = parent.connection
        preparations = len(parent.preparing)
        callbacks = len(parent.committed)
        parent.depth += 1
        savepoint = f"nested_{parent.depth}"
        try:
            db.execute(f"SAVEPOINT {savepoint}")
            try:
                yield db
            except BaseException:
                del parent.preparing[preparations:]
                del parent.committed[callbacks:]
                db.execute(f"ROLLBACK TO {savepoint}")
                raise
            finally:
                db.execute(f"RELEASE {savepoint}")
        finally:
            parent.depth -= 1
        return
    # 嵌套操作已经绑定同一个已打开的句柄；只有重新打开文件才需检查路径。
    if not same_storage_path(path.resolve(), path):
        raise DatabaseError("The database must be inside the configured Vault.")
    with wal_connection(path, initialize=_initialize) as db:
        if not write:
            db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        unit = Unit(path, db, owner, write)
        token = _current.set(unit)
        try:
            yield db
            for callback in unit.preparing:
                callback(db)
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            _current.reset(token)
        for callback in unit.committed:
            callback()
