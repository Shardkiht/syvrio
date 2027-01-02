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
from syvrio.backend.infra.base.time import utc_timestamp
from syvrio.backend.infra.persistence.paths import same_storage_path
from syvrio.backend.infra.persistence.session_indexes import index_message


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


_RETRY_ATTEMPTS_MIGRATED_KEY = "schema.retry_attempts_migrated"
_OUTPUT_EVENT_KINDS = ("assistant", "tool", "turn_failed")
_BRIDGE_ALLOWED_CONTROL_KINDS = frozenset({"closed", "distilled", "title"})


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return bool(
        db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone()
    )


def _session_event_columns(db: sqlite3.Connection) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA table_info(session_events)").fetchall()}


def _has_retry_attempts_marker(db: sqlite3.Connection) -> bool:
    if not _has_settings_table(db):
        return False
    row = db.execute(
        "SELECT value FROM settings WHERE key=?", (_RETRY_ATTEMPTS_MIGRATED_KEY,)
    ).fetchone()
    return row is not None and str(row[0]) in {"1", '"1"'}


def _write_retry_attempts_marker(db: sqlite3.Connection) -> None:
    db.execute(
        """INSERT OR REPLACE INTO settings(key, value, updated_at)
           VALUES(?, '1', ?)""",
        (_RETRY_ATTEMPTS_MIGRATED_KEY, utc_timestamp()),
    )


def _parse_event_payload(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _segment_signature(
    users: list[sqlite3.Row], attachments_by_msg: dict[str, tuple[tuple[str, str], ...]]
) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    return tuple(
        (str(row["content"] or ""), attachments_by_msg.get(str(row["message_id"] or ""), ()))
        for row in users
    )


def _referenced_message_ids(db: sqlite3.Connection, session_id: str) -> set[str]:
    referenced: set[str] = set()
    for table in ("memories", "candidates", "memory_versions"):
        if not _has_table(db, table):
            continue
        for (mid,) in db.execute(
            f"SELECT message_id FROM {table} WHERE session_id=? AND message_id IS NOT NULL",
            (session_id,),
        ):
            referenced.add(str(mid))
    return referenced


def _migrate_session_retry_chains(db: sqlite3.Connection, session_id: str) -> None:
    rows = db.execute(
        """SELECT seq, kind, active, message_id, role, distilled, content, payload, turn_root, attempt_id
           FROM session_events WHERE session_id=? ORDER BY seq ASC""",
        (session_id,),
    ).fetchall()
    if not rows:
        return

    attachments_by_msg: dict[str, list[tuple[str, str]]] = {}
    if _has_table(db, "attachments"):
        for msg_id, name, sha256 in db.execute(
            "SELECT message_id, name, sha256 FROM attachments WHERE session_id=?",
            (session_id,),
        ):
            attachments_by_msg.setdefault(str(msg_id), []).append((str(name), str(sha256)))
    sorted_attachments = {mid: tuple(sorted(items)) for mid, items in attachments_by_msg.items()}

    # 按普通用户消息切分逻辑段；段与段之间的过渡事件仅记录 undo 与允许穿插的控制事件。
    segments: list[dict] = []
    idx = 0
    total = len(rows)
    while idx < total:
        row = rows[idx]
        payload = _parse_event_payload(row["payload"])
        if (
            row["kind"] == "message"
            and row["role"] == "user"
            and not payload.get("turn_root")
            and row["message_id"]
        ):
            root_id = str(row["message_id"])
            users = [row]
            outputs: list[sqlite3.Row] = []
            idx += 1
            while idx < total:
                nxt = rows[idx]
                nxt_payload = _parse_event_payload(nxt["payload"])
                if (
                    nxt["kind"] == "message"
                    and nxt["role"] == "user"
                    and nxt_payload.get("turn_root") == root_id
                ):
                    if outputs:
                        break
                    users.append(nxt)
                    idx += 1
                elif nxt["kind"] in _OUTPUT_EVENT_KINDS:
                    outputs.append(nxt)
                    idx += 1
                else:
                    break
            bridge_undos: list[sqlite3.Row] = []
            bridge_ok = True
            bridge_idx = idx
            while bridge_idx < total:
                nxt = rows[bridge_idx]
                nxt_payload = _parse_event_payload(nxt["payload"])
                if nxt["kind"] == "undo":
                    if nxt_payload.get("message_id") == root_id and len(bridge_undos) == 0:
                        bridge_undos.append(nxt)
                    else:
                        bridge_ok = False
                    bridge_idx += 1
                elif nxt["kind"] in _BRIDGE_ALLOWED_CONTROL_KINDS:
                    bridge_idx += 1
                elif nxt["kind"] == "summary":
                    bridge_ok = False
                    break
                elif (
                    nxt["kind"] == "message"
                    and nxt["role"] == "user"
                    and not nxt_payload.get("turn_root")
                ):
                    break
                else:
                    bridge_ok = False
                    break
            segments.append(
                {
                    "root_id": root_id,
                    "users": users,
                    "outputs": outputs,
                    "signature": _segment_signature(users, sorted_attachments),
                    "bridge_undo": bridge_undos[0]
                    if (bridge_ok and len(bridge_undos) == 1)
                    else None,
                    "bridge_end": bridge_idx,
                    "has_next_user": (
                        bridge_idx < total
                        and rows[bridge_idx]["kind"] == "message"
                        and rows[bridge_idx]["role"] == "user"
                        and not _parse_event_payload(rows[bridge_idx]["payload"]).get("turn_root")
                    ),
                }
            )
            idx = bridge_idx
            continue
        idx += 1

    # 串联连续同原文重试链。
    chains: list[list[dict]] = []
    seg_idx = 0
    while seg_idx < len(segments):
        chain = [segments[seg_idx]]
        while seg_idx + 1 < len(segments):
            cur = segments[seg_idx]
            nxt = segments[seg_idx + 1]
            if (
                cur["bridge_undo"] is not None
                and cur["has_next_user"]
                and cur["signature"] == nxt["signature"]
            ):
                chain.append(nxt)
                seg_idx += 1
            else:
                break
        if len(chain) >= 2 and int(chain[-1]["users"][0]["active"]) == 1:
            chains.append(chain)
        seg_idx += 1

    if chains:
        referenced = _referenced_message_ids(db, session_id)
        old_seqs = [int(r["seq"]) for r in rows]
        # 记录每个 summary 原始 covered_records 指向的边界 seq，迁移后按新排序下标精确回填。
        summary_targets: list[tuple[int, int | None, int]] = []
        for r in rows:
            if r["kind"] == "summary":
                p = _parse_event_payload(r["payload"])
                covered = p.get("covered_records")
                if type(covered) is int and covered >= 0:
                    target_seq = old_seqs[covered] if covered < len(old_seqs) else None
                    summary_targets.append((int(r["seq"]), target_seq, covered))

        deleted_user_ids: dict[str, str] = {}
        distilled_target_ids: set[str] = set()
        undo_recorded_tool_seqs: list[int] = []
        delete_seqs: list[int] = []
        delete_att_msg_ids: list[str] = []
        reordered_chains: list[
            tuple[list[int], list[tuple[sqlite3.Row, str, str | None, int]]]
        ] = []

        for chain in chains:
            final_seg = chain[-1]
            final_root = final_seg["root_id"]
            prior_user_ids = [
                str(u["message_id"]) for seg in chain[:-1] for u in seg["users"] if u["message_id"]
            ]
            if any(uid in referenced for uid in prior_user_ids):
                continue

            slots: list[int] = []
            for seg in chain:
                slots.extend(int(u["seq"]) for u in seg["users"])
                slots.extend(int(o["seq"]) for o in seg["outputs"])
                if seg is not final_seg and seg["bridge_undo"] is not None:
                    slots.append(int(seg["bridge_undo"]["seq"]))
            slots.sort()

            # 同签名重试链按位置把旧用户消息映射到对应的最终用户消息（含插话 extra）。
            final_user_ids = [
                str(u["message_id"]) if u["message_id"] else final_root for u in final_seg["users"]
            ]
            for seg in chain[:-1]:
                for u, target_id in zip(seg["users"], final_user_ids, strict=True):
                    delete_seqs.append(int(u["seq"]))
                    if u["message_id"]:
                        uid = str(u["message_id"])
                        deleted_user_ids[uid] = target_id
                        delete_att_msg_ids.append(uid)
                        if int(u["distilled"]):
                            distilled_target_ids.add(target_id)
                for o in seg["outputs"]:
                    if o["kind"] == "tool":
                        undo_recorded_tool_seqs.append(int(o["seq"]))
                if seg["bridge_undo"] is not None:
                    delete_seqs.append(int(seg["bridge_undo"]["seq"]))

            plan: list[tuple[sqlite3.Row, str, str | None, int]] = []
            for u in final_seg["users"]:
                plan.append((u, final_root, None, 1))
            for seg in chain:
                seg_attempt = seg["root_id"]
                is_final = seg is final_seg
                for o in seg["outputs"]:
                    plan.append((o, final_root, seg_attempt, int(o["active"]) if is_final else 0))

            reordered_chains.append((slots, plan))

        if reordered_chains:
            for msg_id in delete_att_msg_ids:
                db.execute(
                    "DELETE FROM attachments WHERE session_id=? AND message_id=?",
                    (session_id, msg_id),
                )
            for seq in undo_recorded_tool_seqs:
                db.execute(
                    """UPDATE session_events
                       SET payload = json_remove(payload, '$.turn_undo_recorded')
                       WHERE seq=? AND json_type(payload, '$.turn_undo_recorded') IS NOT NULL""",
                    (seq,),
                )
            for seq in delete_seqs:
                db.execute("DELETE FROM session_events WHERE seq=?", (seq,))

            min_seq = int(
                db.execute("SELECT coalesce(min(seq), 0) FROM session_events").fetchone()[0]
            )
            temp_seq = min(0, min_seq) - 1
            moved_for_index: list[tuple[int, str, str | None]] = []

            for slots, plan in reordered_chains:
                staged: list[tuple[int, int, str, str | None, int, str, str | None]] = []
                for slot, (row, turn_root, attempt_id, active_flag) in zip(
                    slots, plan, strict=False
                ):
                    db.execute(
                        "UPDATE session_events SET seq=? WHERE seq=?",
                        (temp_seq, int(row["seq"])),
                    )
                    staged.append(
                        (
                            temp_seq,
                            slot,
                            turn_root,
                            attempt_id,
                            active_flag,
                            str(row["kind"]),
                            row["content"],
                        )
                    )
                    temp_seq -= 1
                for tmp_s, target_s, turn_root, attempt_id, active_flag, kind, content in staged:
                    db.execute(
                        """UPDATE session_events
                           SET seq=?, turn_root=?, attempt_id=?, active=?
                           WHERE seq=?""",
                        (target_s, turn_root, attempt_id, active_flag, tmp_s),
                    )
                    if kind in {"message", "assistant"} and content is not None:
                        moved_for_index.append((target_s, kind, content))

            # 改写指向已清理旧消息的 distilled 游标与 summary.distilled_ids。
            if deleted_user_ids:
                for row in db.execute(
                    "SELECT seq, payload FROM session_events WHERE session_id=? AND kind='distilled'",
                    (session_id,),
                ).fetchall():
                    payload = _parse_event_payload(row["payload"])
                    up_to = payload.get("up_to")
                    if isinstance(up_to, str) and up_to in deleted_user_ids:
                        new_up_to = deleted_user_ids[up_to]
                        payload["up_to"] = new_up_to
                        db.execute(
                            "UPDATE session_events SET payload=? WHERE seq=?",
                            (encode(payload), int(row["seq"])),
                        )
                        distilled_target_ids.add(new_up_to)

            for message_id in distilled_target_ids:
                db.execute(
                    """UPDATE session_events SET distilled=1
                       WHERE session_id=? AND kind='message' AND role='user' AND message_id=?""",
                    (session_id, message_id),
                )

            # 校准 summary.covered_records 下标与 summary.distilled_ids。
            if summary_targets:
                new_seqs = [
                    int(r[0])
                    for r in db.execute(
                        "SELECT seq FROM session_events WHERE session_id=? ORDER BY seq ASC",
                        (session_id,),
                    ).fetchall()
                ]
                seq_to_idx = {s: i for i, s in enumerate(new_seqs)}
                for sum_seq, target_seq, old_covered in summary_targets:
                    row = db.execute(
                        "SELECT payload FROM session_events WHERE seq=?", (sum_seq,)
                    ).fetchone()
                    if row is None:
                        continue
                    payload = _parse_event_payload(row["payload"])
                    changed = False
                    if target_seq is None:
                        new_covered = len(new_seqs)
                    elif target_seq in seq_to_idx:
                        new_covered = seq_to_idx[target_seq]
                    else:
                        new_covered = sum(1 for s in new_seqs if s < target_seq)
                    if new_covered != old_covered:
                        payload["covered_records"] = new_covered
                        changed = True
                    distilled_ids = payload.get("distilled_ids")
                    if isinstance(distilled_ids, list) and deleted_user_ids:
                        remapped = list(
                            dict.fromkeys(
                                deleted_user_ids.get(item, item) if isinstance(item, str) else item
                                for item in distilled_ids
                            )
                        )
                        if remapped != distilled_ids:
                            payload["distilled_ids"] = remapped
                            changed = True
                    if changed:
                        db.execute(
                            "UPDATE session_events SET payload=? WHERE seq=?",
                            (encode(payload), sum_seq),
                        )

            # 刷新受影响消息的 search_signatures（search_update 触发器会把 ready 置 0）。
            for target_s, _kind, content in moved_for_index:
                index_message(db, target_s, content)

            if distilled_target_ids or deleted_user_ids:
                undistilled = int(
                    db.execute(
                        """SELECT COUNT(*) FROM session_events
                           WHERE session_id=? AND active=1 AND kind='message'
                             AND role='user' AND distilled=0""",
                        (session_id,),
                    ).fetchone()[0]
                )
                db.execute(
                    "UPDATE sessions SET undistilled=? WHERE id=?",
                    (undistilled, session_id),
                )

    # 普通历史记录补列：确保其余 turn_root IS NULL 的用户与输出行都有完整归属。
    current_turn_root: str | None = None
    for row in db.execute(
        """SELECT seq, kind, message_id, role, payload, turn_root, attempt_id
           FROM session_events WHERE session_id=? ORDER BY seq ASC""",
        (session_id,),
    ).fetchall():
        kind = row["kind"]
        if kind == "undo":
            current_turn_root = None
            continue
        if kind == "message" and row["role"] == "user":
            payload = _parse_event_payload(row["payload"])
            raw_root = payload.get("turn_root")
            root = (
                str(row["turn_root"])
                if row["turn_root"] is not None
                else str(raw_root)
                if isinstance(raw_root, str) and raw_root
                else str(row["message_id"])
                if row["message_id"]
                else None
            )
            current_turn_root = root
            if row["turn_root"] is None and root is not None:
                db.execute(
                    "UPDATE session_events SET turn_root=?, attempt_id=NULL WHERE seq=?",
                    (root, int(row["seq"])),
                )
        elif kind in _OUTPUT_EVENT_KINDS:
            if row["turn_root"] is not None:
                current_turn_root = str(row["turn_root"])
                if row["attempt_id"] is None:
                    db.execute(
                        "UPDATE session_events SET attempt_id=? WHERE seq=?",
                        (current_turn_root, int(row["seq"])),
                    )
            elif current_turn_root is not None:
                db.execute(
                    "UPDATE session_events SET turn_root=?, attempt_id=? WHERE seq=?",
                    (current_turn_root, current_turn_root, int(row["seq"])),
                )


def _migrate_legacy_retry_attempts(db: sqlite3.Connection) -> None:
    session_ids = [str(row[0]) for row in db.execute("SELECT id FROM sessions ORDER BY id")]
    for session_id in session_ids:
        _migrate_session_retry_chains(db, session_id)
    _write_retry_attempts_marker(db)


def _session_attempt_schema_needed(db: sqlite3.Connection) -> bool:
    if not _has_table(db, "session_events"):
        return False
    cols = _session_event_columns(db)
    if "turn_root" not in cols or "attempt_id" not in cols:
        return True
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='index' AND name='events_by_turn'"
    ).fetchone():
        return True
    return not _has_retry_attempts_marker(db)


def _apply_session_attempt_schema(db: sqlite3.Connection) -> None:
    cols = _session_event_columns(db)
    if "turn_root" not in cols:
        db.execute("ALTER TABLE session_events ADD COLUMN turn_root TEXT")
    if "attempt_id" not in cols:
        db.execute("ALTER TABLE session_events ADD COLUMN attempt_id TEXT")
    db.execute(
        "CREATE INDEX IF NOT EXISTS events_by_turn ON session_events(session_id, turn_root, seq)"
    )
    if not _has_retry_attempts_marker(db):
        _migrate_legacy_retry_attempts(db)


def _ensure_session_attempt_schema(db: sqlite3.Connection) -> None:
    if not _session_attempt_schema_needed(db):
        return
    if db.in_transaction:
        _apply_session_attempt_schema(db)
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        if _session_attempt_schema_needed(db):
            _apply_session_attempt_schema(db)
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _check_layout(db: sqlite3.Connection) -> None:
    # 只编译查询来核对当前读写需要的结构，不扫描聊天记录。
    try:
        db.execute("""SELECT sess.pinned_at, t.description, soul.body, bs.state,
                        e.distilled, e.reasoning, e.tool_preview, e.tool_length,
                        e.turn_root, e.attempt_id, s.ready,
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
        if _has_table(db, "session_events"):
            _ensure_settings_table(db)
            _ensure_session_attempt_schema(db)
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
        if _has_table(db, "session_events"):
            _ensure_settings_table(db)
            _ensure_session_attempt_schema(db)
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
    _write_retry_attempts_marker(db)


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
