from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from datetime import tzinfo
from pathlib import Path
from typing import Literal

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.attachments import AttachmentBatch
from syvrio.backend.infra.persistence.database import transaction, transaction_mode
from syvrio.backend.infra.persistence.documents import DocumentError
from syvrio.backend.infra.persistence.paths import SESSION_ID_RE, vault_paths
from syvrio.backend.infra.persistence.session_indexes import (
    PENDING_USER,
    TOOL_PREVIEW_SIZE,
)

from ..models import HistoryWindow, Session, first_title_exchange
from .browse import (
    SESSION_READ_DEFAULT_CHARS,
    SESSION_READ_DEFAULT_MESSAGES,
    list_sessions_page,
    read_session_slice,
    search_chats_filtered,
)


class SessionQuery:
    def __init__(self, vault: Path | SyvrioPaths):
        self.paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)
        self.attachments_dir = self.paths.attachments_dir
        self.runtime_dir = self.paths.runtime_dir

    @contextmanager
    def history_view(self, session_id: str):
        """在同一快照内读取历史，只有可共享的版本才提供缓存标识。"""
        with transaction(self.paths, write=False):
            version = self.history_version(session_id)
            yield version if transaction_mode() == "read" else None

    def latest_history_page(
        self,
        session_id: str,
        *,
        limit: int,
        tool_preview: int,
        known_revision: int | None,
    ) -> tuple[int | None, HistoryWindow | None]:
        """版本与首页必须来自同一快照。调用方已持有该版本时跳过正文读取。"""
        with self.history_view(session_id) as revision:
            if revision is not None and revision == known_revision:
                return revision, None
            page = self.history_window(
                session_id, limit, archived=False, before_seq=None, tool_preview=tool_preview
            )
            return revision, page

    @staticmethod
    def _validate_session_id(session_id):
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            raise KeyError(ErrorMessage.INVALID_SESSION_ID)

    def exists(self, session_id, *, archived=False):
        self._validate_session_id(session_id)
        with transaction(self.paths, write=False) as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM sessions WHERE id=? AND archived=?", (session_id, archived)
                ).fetchone()
            )

    def load(self, session_id, *, include_reasoning=True, archived=False):
        self._validate_session_id(session_id)
        with transaction(self.paths, write=False) as db:
            session = db.execute(
                "SELECT started_at FROM sessions WHERE id=? AND archived=?", (session_id, archived)
            ).fetchone()
            if not session:
                raise KeyError(session_id)
            body = "e.reasoning" if include_reasoning else "NULL"
            select = f"SELECT e.kind,e.message_id,e.role,e.at,e.content,e.payload,e.turn_root,e.attempt_id,{body} AS body FROM session_events e"
            event_attachments = {}
            for attachment in db.execute(
                """SELECT a.message_id,a.id,a.name,a.media_type,a.sha256,a.size FROM attachments a WHERE a.session_id=? ORDER BY a.rowid""",
                (session_id,),
            ):
                meta = dict(attachment)
                event_attachments.setdefault(meta.pop("message_id"), []).append(meta)
            records = []
            for row in db.execute(select + " WHERE e.session_id=? ORDER BY e.seq", (session_id,)):
                records.append(self._record(row, event_attachments))
            return Session(id=session_id, started_at=session[0], records=records)

    def latest_turn_inputs(self, session_id: str) -> list[dict]:
        """仅读取最后一轮活跃用户输入及其附件，避免编辑草稿时加载整条会话历史。"""
        self._validate_session_id(session_id)
        with transaction(self.paths, write=False) as db:
            exists = db.execute(
                "SELECT 1 FROM sessions WHERE id=? AND archived=0", (session_id,)
            ).fetchone()
            if not exists:
                raise KeyError(session_id)
            tail = db.execute(
                """SELECT seq, message_id, content,
                       coalesce(turn_root, json_extract(payload, '$.turn_root')) AS turn_root
                FROM session_events
                WHERE session_id=? AND active=1 AND kind='message' AND role='user'
                ORDER BY seq DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
            if tail is None:
                return []
            root = tail["turn_root"] or tail["message_id"]
            if not tail["turn_root"] or tail["turn_root"] == tail["message_id"]:
                selected = [tail]
            else:
                selected = []
                matched_root = False
                for row in db.execute(
                    """SELECT seq, message_id, content,
                           coalesce(turn_root, json_extract(payload, '$.turn_root')) AS turn_root
                    FROM session_events
                    WHERE session_id=? AND active=1 AND kind='message' AND role='user' AND seq<=?
                    ORDER BY seq DESC""",
                    (session_id, tail["seq"]),
                ):
                    if row["message_id"] == root:
                        selected.append(row)
                        matched_root = True
                        break
                    if row["turn_root"] == root:
                        selected.append(row)
                        continue
                    break
                else:
                    matched_root = bool(selected and selected[-1]["message_id"] == root)
                if not matched_root:
                    return []
                selected.reverse()

            message_ids = [row["message_id"] for row in selected if row["message_id"] is not None]
            by_message: dict[str, list[dict]] = {}
            if message_ids:
                placeholders = ",".join("?" for _ in message_ids)
                for attachment in db.execute(
                    f"""SELECT message_id, id, name, media_type, sha256, size
                    FROM attachments
                    WHERE session_id=? AND message_id IN ({placeholders})
                    ORDER BY rowid""",
                    (session_id, *message_ids),
                ):
                    meta = dict(attachment)
                    by_message.setdefault(meta.pop("message_id"), []).append(meta)

            result: list[dict] = []
            for row in selected:
                item: dict = {
                    "id": row["message_id"],
                    "content": "" if row["content"] is None else row["content"],
                }
                if parts := by_message.get(row["message_id"]):
                    item["attachments"] = parts
                result.append(item)
            return result

    @staticmethod
    def _record(row, attachments):
        record = json.loads(row["payload"])
        record["type"] = row["kind"]
        if row["message_id"] is not None:
            record["id"] = row["message_id"]
        if row["role"] is not None:
            record["role"] = row["role"]
        if row["kind"] != "meta":
            record["at"] = row["at"]
        if row["content"] is not None:
            record["content"] = row["content"]
        if (
            "turn_root" in row.keys()
            and row["turn_root"] is not None
            and (row["kind"] != "message" or row["turn_root"] != row["message_id"])
        ):
            record["turn_root"] = row["turn_root"]
        if "attempt_id" in row.keys() and row["attempt_id"] is not None:
            record["attempt_id"] = row["attempt_id"]
        if row["kind"] == "tool" and "tool_length" in row.keys() and row["tool_length"] is not None:
            record["tool_content_length"] = row["tool_length"]
        if row["body"]:
            record["reasoning"] = json.loads(row["body"])
        if parts := attachments.get(row["message_id"]):
            record["attachments"] = parts
        return record

    def context_history(
        self, session_id: str, *, include_reasoning: bool, active_message_id: str | None
    ) -> tuple[str, list[dict], bool]:
        """只取上下文实际重放的记录。已压缩的历史、附件原件及控制事件不参与统计。"""
        with transaction(self.paths, write=False) as db:
            summary = db.execute(
                """
                SELECT content, json_extract(payload,'$.covered_records') FROM session_events
                WHERE session_id=? AND active=1 AND kind='summary' ORDER BY seq DESC LIMIT 1
            """,
                (session_id,),
            ).fetchone()
            covered = int(summary[1] or 0) if summary else 0
            # covered_records 是该会话原始事件的数量，多个会话的全库 seq 可以交错。
            start = ""
            args = [session_id]
            if covered:
                start = """AND e.seq >= (SELECT seq FROM session_events WHERE session_id=?
                           ORDER BY seq LIMIT 1 OFFSET ?)"""
                args.extend((session_id, min(covered, 2**63 - 1)))
            body = "e.reasoning" if include_reasoning else "NULL"
            event_attachments: dict[str, list[dict]] = {}
            for attachment in db.execute(
                """SELECT a.message_id,a.id,a.name,a.media_type,a.sha256,a.size
                FROM attachments a WHERE a.session_id=? ORDER BY a.rowid""",
                (session_id,),
            ):
                meta = dict(attachment)
                event_attachments.setdefault(meta.pop("message_id"), []).append(meta)
            rows = db.execute(
                f"""
                SELECT e.kind,e.message_id,e.role,e.at,e.payload,e.content,e.turn_root,e.attempt_id,{body} AS body
                FROM session_events e WHERE e.session_id=? AND e.active=1
                AND e.kind IN ('message','assistant','tool') {start} ORDER BY e.seq
            """,
                args,
            )
            history = [self._record(row, event_attachments) for row in rows]
            active = False
            if active_message_id:
                last = db.execute(
                    """SELECT message_id FROM session_events WHERE session_id=? AND active=1
                    AND kind='message' AND role='user' ORDER BY seq DESC LIMIT 1""",
                    (session_id,),
                ).fetchone()
                active = last is not None and last[0] == active_message_id
            return summary[0] or "" if summary else "", history, active

    @staticmethod
    def _first_title_exchange(db: sqlite3.Connection, session_id: str) -> tuple[dict, dict] | None:
        rows = db.execute(
            """SELECT kind AS type, role, message_id AS id, content,
                coalesce(turn_root, json_extract(payload,'$.turn_root')) AS turn_root,
                json_extract(payload,'$.interrupted') AS interrupted,
                json_array_length(payload,'$.tool_calls') AS tool_calls
            FROM session_events WHERE session_id=? AND active=1
            AND kind IN ('message','assistant') ORDER BY seq""",
            (session_id,),
        )
        return first_title_exchange(dict(row) for row in rows)

    def untitled_exchange(self, session_id: str) -> tuple[dict, dict] | None:
        with transaction(self.paths, write=False) as db:
            if not self.exists(session_id):
                return None
            pair = self._first_title_exchange(db, session_id)
            if pair and not self._saved_title(db, session_id, pair[1]["id"]):
                return pair
            return None

    @staticmethod
    def _saved_title(db: sqlite3.Connection, session_id: str, answer_id: str | None) -> str:
        row = db.execute(
            """SELECT json_extract(payload,'$.title') FROM session_events
            WHERE session_id=? AND kind='title' AND coalesce(json_extract(payload,'$.title'),'')<>''
            AND (json_extract(payload,'$.source') IS NOT 'llm' OR json_extract(payload,'$.answer_id')=?)
            ORDER BY seq DESC LIMIT 1""",
            (session_id, answer_id),
        ).fetchone()
        return row[0] if row else ""

    def session_title(self, session_id: str) -> str:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                "SELECT title FROM sessions WHERE id=? AND archived=0", (session_id,)
            ).fetchone()
            if row is None:
                raise KeyError(session_id)
            return row[0] or "Untitled session"

    def history_version(self, session_id: str) -> int:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                "SELECT history_revision FROM sessions WHERE id=? AND archived=0", (session_id,)
            ).fetchone()
            if row is None:
                raise KeyError(session_id)
            return row[0]

    def history_window(
        self,
        session_id: str,
        limit: int,
        *,
        archived: bool,
        before_seq: int | None,
        tool_preview: int,
    ) -> HistoryWindow:
        self._validate_session_id(session_id)
        if before_seq is not None and not (1 <= before_seq < 2**63):
            raise ValueError(ErrorMessage.INVALID_HISTORY_CURSOR)
        if tool_preview < 0:
            raise ValueError(ErrorMessage.INVALID_HISTORY_PREVIEW_SIZE)
        with transaction(self.paths, write=False) as db:
            session = db.execute(
                "SELECT title FROM sessions WHERE id=? AND archived=?", (session_id, archived)
            ).fetchone()
            if session is None:
                raise KeyError(session_id)
            bounds = " AND e.seq < ?" if before_seq is not None else ""
            args = (session_id, before_seq) if before_seq is not None else (session_id,)
            db.create_function("tool_excerpt", 1, lambda text: (text or "")[:tool_preview])
            db.create_function("tool_length", 1, lambda text: len(text or ""))
            preview = "e.kind='tool' AND e.message_id IS NOT NULL"
            # 较短的预生成摘要可直接命中；请求更长时按本次长度读取原文。
            excerpt = (
                "coalesce(e.tool_preview,tool_excerpt(e.content))"
                if tool_preview <= TOOL_PREVIEW_SIZE
                else "tool_excerpt(e.content)"
            )
            select = f"""SELECT e.seq,e.kind,e.message_id,e.role,e.at,e.payload,e.turn_root,e.attempt_id,e.reasoning AS body,
                CASE WHEN {preview} THEN {excerpt} ELSE e.content END AS content,
                CASE WHEN {preview} THEN coalesce(e.tool_length,tool_length(e.content)) END AS tool_length FROM session_events e
                WHERE e.session_id=? AND e.active=1
                AND e.kind IN ('message','assistant','tool','summary','turn_failed')"""
            rows = db.execute(
                select + bounds + " ORDER BY e.seq DESC LIMIT ?", (*args, limit + 1)
            ).fetchall()
            has_earlier = len(rows) > limit
            rows = rows[:limit]
            if has_earlier and rows[-1]["kind"] == "tool":
                # 工具结果和前一个助手调用一起展示，游标不能切在这组记录中间。
                first = rows[-1]["seq"]
                owner = db.execute(
                    """SELECT seq,kind FROM session_events WHERE session_id=?
                    AND active=1 AND kind IN ('message','assistant','summary','turn_failed')
                    AND seq<? ORDER BY seq DESC LIMIT 1""",
                    (session_id, first),
                ).fetchone()
                if owner is not None and owner["kind"] == "assistant":
                    rows.extend(
                        db.execute(
                            select + " AND e.seq>=? AND e.seq<? ORDER BY e.seq DESC",
                            (session_id, owner["seq"], first),
                        )
                    )
                    has_earlier = (
                        db.execute(
                            """SELECT 1 FROM session_events WHERE session_id=? AND active=1
                        AND kind IN ('message','assistant','tool','summary','turn_failed') AND seq<? LIMIT 1""",
                            (session_id, owner["seq"]),
                        ).fetchone()
                        is not None
                    )
            ids = [r["message_id"] for r in rows if r["kind"] == "message"]
            attachments = {}
            if ids:
                for item in db.execute(
                    """SELECT a.message_id,a.id,a.name,a.media_type,a.sha256,a.size
                    FROM attachments a WHERE a.session_id=?
                    AND a.message_id IN (SELECT value FROM json_each(?)) ORDER BY a.rowid""",
                    (session_id, json.dumps(ids)),
                ):
                    data = dict(item)
                    attachments.setdefault(data.pop("message_id"), []).append(data)
            summary = db.execute(
                """SELECT content FROM session_events WHERE session_id=? AND active=1
                AND kind='summary' ORDER BY seq DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
            records = [self._record(row, attachments) for row in reversed(rows)]
            if tool_preview < TOOL_PREVIEW_SIZE:
                for record in records:
                    if record.get("tool_content_length") is not None:
                        record["content"] = record["content"][:tool_preview]
            attempts: dict[str, dict] = {}
            turn_roots = sorted(
                {
                    str(r["turn_root"] or r["message_id"])
                    for r in rows
                    if r["turn_root"]
                    or (r["kind"] == "message" and r["role"] == "user" and r["message_id"])
                }
            )
            if turn_roots:
                placeholders = ",".join("?" for _ in turn_roots)
                grouped: dict[str, list[tuple[str, int]]] = {}
                for row in db.execute(
                    f"""SELECT turn_root, attempt_id, MAX(active) AS is_active, MIN(seq) AS first_seq
                        FROM session_events
                        WHERE session_id=? AND turn_root IN ({placeholders})
                          AND attempt_id IS NOT NULL
                          AND kind IN ('assistant','tool','turn_failed')
                        GROUP BY turn_root, attempt_id
                        ORDER BY first_seq ASC""",
                    (session_id, *turn_roots),
                ):
                    grouped.setdefault(str(row["turn_root"]), []).append(
                        (str(row["attempt_id"]), int(row["is_active"]))
                    )
                for root, entries in grouped.items():
                    if len(entries) >= 2:
                        attempt_ids = [aid for aid, _ in entries]
                        active_id = next((aid for aid, flag in entries if flag), None)
                        if active_id is None:
                            continue
                        attempts[root] = {"ids": attempt_ids, "active_id": active_id}
            return HistoryWindow(
                session_id,
                session[0] or "Untitled session",
                summary[0] if summary else None,
                records,
                rows[-1]["seq"] if has_earlier else None,
                attempts=attempts,
            )

    def read_attempt(
        self,
        session_id: str,
        turn_root: str,
        attempt_id: str,
        *,
        archived: bool = False,
        tool_preview: int = TOOL_PREVIEW_SIZE,
    ) -> tuple[list[dict], dict]:
        """读取指定轮次某一版本的输出记录与版本元数据；已被彻底 undo 的回合不可查。"""
        self._validate_session_id(session_id)
        if tool_preview < 0:
            raise ValueError(ErrorMessage.INVALID_HISTORY_PREVIEW_SIZE)
        with transaction(self.paths, write=False) as db:
            if not db.execute(
                "SELECT 1 FROM sessions WHERE id=? AND archived=?", (session_id, archived)
            ).fetchone():
                raise KeyError(session_id)
            if not db.execute(
                """SELECT 1 FROM session_events
                   WHERE session_id=? AND message_id=? AND kind='message'
                     AND role='user' AND active=1
                   LIMIT 1""",
                (session_id, turn_root),
            ).fetchone():
                raise KeyError(turn_root)
            meta_rows = db.execute(
                """SELECT attempt_id, MAX(active) AS is_active, MIN(seq) AS first_seq
                   FROM session_events
                   WHERE session_id=? AND turn_root=? AND attempt_id IS NOT NULL
                     AND kind IN ('assistant','tool','turn_failed')
                   GROUP BY attempt_id
                   ORDER BY first_seq ASC""",
                (session_id, turn_root),
            ).fetchall()
            ids = [str(row["attempt_id"]) for row in meta_rows]
            if attempt_id not in ids:
                raise KeyError(attempt_id)
            active_id = next(
                (str(row["attempt_id"]) for row in meta_rows if int(row["is_active"])),
                str(attempt_id),
            )
            db.create_function("tool_excerpt", 1, lambda text: (text or "")[:tool_preview])
            db.create_function("tool_length", 1, lambda text: len(text or ""))
            preview = "e.kind='tool' AND e.message_id IS NOT NULL"
            excerpt = (
                "coalesce(e.tool_preview,tool_excerpt(e.content))"
                if tool_preview <= TOOL_PREVIEW_SIZE
                else "tool_excerpt(e.content)"
            )
            rows = db.execute(
                f"""SELECT e.seq,e.kind,e.message_id,e.role,e.at,e.payload,e.turn_root,e.attempt_id,e.reasoning AS body,
                    CASE WHEN {preview} THEN {excerpt} ELSE e.content END AS content,
                    CASE WHEN {preview} THEN coalesce(e.tool_length,tool_length(e.content)) END AS tool_length
                    FROM session_events e
                    WHERE e.session_id=? AND e.turn_root=? AND e.attempt_id=?
                      AND e.kind IN ('assistant','tool','turn_failed')
                    ORDER BY e.seq ASC""",
                (session_id, turn_root, attempt_id),
            ).fetchall()
            records = [self._record(row, {}) for row in rows]
            if tool_preview < TOOL_PREVIEW_SIZE:
                for record in records:
                    if record.get("tool_content_length") is not None:
                        record["content"] = record["content"][:tool_preview]
            meta = {
                "ids": ids,
                "active_id": active_id,
                "index": ids.index(attempt_id) + 1,
                "active_index": ids.index(active_id) + 1,
                "total": len(ids),
            }
            return records, meta

    def export_session(self, session_id: str, *, archived: bool = False) -> dict:
        """只读读取单条会话的全部活跃可见记录（不分页），供 Markdown 导出使用。"""
        self._validate_session_id(session_id)
        with transaction(self.paths, write=False) as db:
            session = db.execute(
                "SELECT title, started_at, updated_at FROM sessions WHERE id=? AND archived=?",
                (session_id, archived),
            ).fetchone()
            if session is None:
                raise KeyError(session_id)
            rows = db.execute(
                """SELECT e.kind, e.message_id, e.role, e.at, e.content, e.payload, NULL AS body
                FROM session_events e
                WHERE e.session_id=? AND e.active=1
                AND e.kind IN ('message','assistant','tool','summary','turn_failed')
                ORDER BY e.seq ASC""",
                (session_id,),
            ).fetchall()
            message_ids = [row["message_id"] for row in rows if row["kind"] == "message"]
            attachments: dict[str, list[dict]] = {}
            if message_ids:
                for item in db.execute(
                    """SELECT a.message_id, a.id, a.name, a.media_type, a.sha256, a.size
                    FROM attachments a WHERE a.session_id=?
                    AND a.message_id IN (SELECT value FROM json_each(?)) ORDER BY a.rowid""",
                    (session_id, json.dumps(message_ids)),
                ):
                    data = dict(item)
                    attachments.setdefault(data.pop("message_id"), []).append(data)
            summary = db.execute(
                """SELECT content FROM session_events WHERE session_id=? AND active=1
                AND kind='summary' ORDER BY seq DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
            records = [self._record(row, attachments) for row in rows]
            return {
                "session_id": session_id,
                "title": session["title"] or "",
                "started_at": session["started_at"] or "",
                "updated_at": session["updated_at"] or "",
                "summary": summary[0] if summary and summary[0] else None,
                "items": records,
            }

    def tool_content(self, session_id: str, record_id: str, *, archived: bool) -> str | None:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                """SELECT e.content,e.seq FROM sessions s LEFT JOIN session_events e
                ON e.session_id=s.id AND e.message_id=? AND e.kind='tool'
                   AND (
                       e.active=1
                       OR (
                           e.turn_root IS NOT NULL
                           AND EXISTS(
                               SELECT 1 FROM session_events u
                               WHERE u.session_id=e.session_id AND u.message_id=e.turn_root
                                 AND u.kind='message' AND u.role='user' AND u.active=1
                           )
                       )
                   )
                WHERE s.id=? AND s.archived=?""",
                (record_id, session_id, archived),
            ).fetchone()
            if row is None:
                raise KeyError(session_id)
            return (row["content"] or "") if row["seq"] is not None else None

    def tool_record(
        self, session_id: str, record_id: str, *, archived: bool
    ) -> tuple[str, bool, str] | None:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                """SELECT e.content,e.payload,e.seq FROM sessions s LEFT JOIN session_events e
                ON e.session_id=s.id AND e.message_id=? AND e.kind='tool'
                   AND (
                       e.active=1
                       OR (
                           e.turn_root IS NOT NULL
                           AND EXISTS(
                               SELECT 1 FROM session_events u
                               WHERE u.session_id=e.session_id AND u.message_id=e.turn_root
                                 AND u.kind='message' AND u.role='user' AND u.active=1
                           )
                       )
                   )
                WHERE s.id=? AND s.archived=?""",
                (record_id, session_id, archived),
            ).fetchone()
            if row is None:
                raise KeyError(session_id)
            if row["seq"] is None:
                return None
            payload = json.loads(row["payload"]) if row["payload"] else {}
            return (
                str(payload.get("name") or ""),
                bool(payload.get("ok")),
                row["content"] or "",
            )

    def tool_contents(
        self,
        session_id: str,
        record_ids: Sequence[str],
        *,
        archived: bool = False,
        include_inactive: bool = False,
    ) -> dict[str, str]:
        if not record_ids:
            return {}
        active_filter = "" if include_inactive else " AND e.active=1"
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                f"""SELECT e.message_id, e.content FROM sessions s
                JOIN session_events e ON e.session_id=s.id{active_filter} AND e.kind='tool'
                WHERE s.id=? AND s.archived=?
                  AND e.message_id IN (SELECT value FROM json_each(?))""",
                (session_id, archived, json.dumps(list(record_ids))),
            ).fetchall()
            return {str(row["message_id"]): row["content"] or "" for row in rows}

    def earlier_memory_snapshot(
        self,
        session_id: str,
        before_record_id: str,
        memory_id: str,
        *,
        archived: bool = False,
        current: dict | None = None,
    ) -> dict | None:
        """从同一会话更早的工具输出中找回同 ID 记忆在被原地修订前的快照。"""
        with transaction(self.paths, write=False) as db:
            anchor = db.execute(
                """SELECT e.seq FROM sessions s
                JOIN session_events e ON e.session_id=s.id AND e.active=1 AND e.kind='tool'
                WHERE s.id=? AND s.archived=? AND e.message_id=? LIMIT 1""",
                (session_id, archived, before_record_id),
            ).fetchone()
            if anchor is None:
                return None
            rows = db.execute(
                """SELECT e.content FROM session_events e
                WHERE e.session_id=? AND e.active=1 AND e.kind='tool' AND e.seq<?
                ORDER BY e.seq DESC""",
                (session_id, anchor["seq"]),
            ).fetchall()
        cur_rev = current.get("revision") if isinstance(current, dict) else None
        for row in rows:
            raw = row["content"] or ""
            if memory_id not in raw:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            candidates: list[dict] = []
            if isinstance(data.get("memory"), dict):
                candidates.append(data["memory"])
            for key in ("related", "results", "entries"):
                items = data.get(key)
                if isinstance(items, list):
                    candidates.extend(item for item in items if isinstance(item, dict))
            for item in candidates:
                if item.get("id") != memory_id:
                    continue
                item_rev = item.get("revision")
                if isinstance(cur_rev, int) and isinstance(item_rev, int) and item_rev >= cur_rev:
                    continue
                if current is not None and (
                    item.get("topic") == current.get("topic")
                    and item.get("status") == current.get("status")
                    and item.get("text") == current.get("text")
                    and (item.get("context") or None) == (current.get("context") or None)
                ):
                    continue
                return dict(item)
        return None

    def copy_message_attachment(
        self, session_id, message_id, attachment_id, destination, *, archived=False
    ):
        self._validate_session_id(session_id)
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                """SELECT a.id,a.name,a.media_type,a.sha256,a.size FROM attachments a
                JOIN sessions s ON s.id=a.session_id
                JOIN session_events e ON (e.session_id,e.message_id)=(a.session_id,a.message_id)
                WHERE s.id=? AND s.archived=? AND e.active=1 AND a.message_id=? AND a.id=?""",
                (session_id, archived, message_id, attachment_id),
            ).fetchone()
        if row is None:
            return None
        return AttachmentBatch.copy_original(self.attachments_dir, dict(row), destination)

    def verify_attachments(self):
        with transaction(self.paths, write=False) as db:
            rows = db.execute("SELECT * FROM attachments").fetchall()
        checked = 0
        errors = []
        for row in rows:
            meta = dict(row)
            sid, mid = meta.pop("session_id"), meta.pop("message_id")
            try:
                AttachmentBatch.restore(self.attachments_dir, [meta])
                checked += 1
            except (OSError, ValueError, DocumentError) as exc:
                errors.append(f"{sid}/{mid} ({meta['name']}): {exc}")
        return checked, errors

    def list(self, limit=20, with_tokens=True, *, archived=False, offset=0):
        with transaction(self.paths, write=False) as db:
            rows = []
            for row in db.execute(
                """SELECT id,started_at,updated_at,last_message_at,pinned_at,messages,summaries,title,tokens FROM sessions
                WHERE archived=? ORDER BY pinned_at DESC,last_message_at DESC,id ASC LIMIT ? OFFSET ?""",
                (archived, max(0, limit), max(0, offset)),
            ):
                item = dict(row)
                item["title"] = item["title"] or "Untitled session"
                if not with_tokens:
                    item["tokens"] = 0
                rows.append(item)
            return rows

    def pending_target(self, session_id: str, message_id: str | None = None) -> sqlite3.Row | None:
        """返回指定待沉淀消息，或最新一条待沉淀消息的位置与 ID。"""
        with transaction(self.paths, write=False) as db:
            match = " AND message_id=?" if message_id is not None else ""
            args = (session_id, message_id) if message_id is not None else (session_id,)
            return db.execute(
                f"""SELECT seq,message_id FROM session_events WHERE session_id=?
                AND {PENDING_USER} AND EXISTS(SELECT 1 FROM sessions WHERE id=session_id AND archived=0)"""
                + match
                + " ORDER BY seq DESC LIMIT 1",
                args,
            ).fetchone()

    def first_pending(self, session_id: str, through: str | None = None) -> dict | None:
        with transaction(self.paths, write=False) as db:
            bound = (
                " AND seq <= (SELECT seq FROM session_events WHERE session_id=? AND message_id=?)"
                if through is not None
                else ""
            )
            args = (session_id, session_id, through) if through is not None else (session_id,)
            row = db.execute(
                f"""SELECT message_id,content,at,payload FROM session_events
                WHERE session_id=? AND {PENDING_USER}
                AND EXISTS(SELECT 1 FROM sessions WHERE id=session_id AND archived=0)"""
                + bound
                + " ORDER BY seq LIMIT 1",
                args,
            ).fetchone()
            if row is not None:
                return {
                    **json.loads(row["payload"]),
                    "id": row["message_id"],
                    "content": row["content"],
                    "at": row["at"],
                }

    def has_pending_through(self, session_id: str, through: str) -> bool:
        with transaction(self.paths, write=False) as db:
            return (
                db.execute(
                    f"""SELECT 1 FROM session_events WHERE session_id=? AND {PENDING_USER}
                AND seq <= (SELECT seq FROM session_events WHERE session_id=? AND message_id=?) LIMIT 1""",
                    (session_id, session_id, through),
                ).fetchone()
                is not None
            )

    def pending_sessions(self) -> list[str]:
        with transaction(self.paths, write=False) as db:
            return [
                r[0]
                for r in db.execute("""SELECT id FROM sessions WHERE archived=0 AND undistilled>0
                ORDER BY updated_at DESC,id DESC""")
            ]

    def list_sessions(
        self,
        *,
        query: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 20,
        offset: int = 0,
        current_session_id: str | None = None,
        zone: tzinfo | None = None,
    ) -> dict:
        return list_sessions_page(
            self.paths,
            query=query,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
            current_session_id=current_session_id,
            zone=zone,
        )

    def search_chats(
        self,
        query: str,
        limit: int = 20,
        *,
        exclude_session: str = "",
        session_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        excerpt_before: int = 48,
        excerpt_after: int = 80,
        include_meta: bool = False,
        zone: tzinfo | None = None,
    ) -> dict:
        return search_chats_filtered(
            self.paths,
            query,
            limit,
            exclude_session=exclude_session,
            session_id=session_id,
            start_date=start_date,
            end_date=end_date,
            excerpt_before=excerpt_before,
            excerpt_after=excerpt_after,
            include_meta=include_meta,
            zone=zone,
        )

    def read_session(
        self,
        session_id: str,
        *,
        anchor_message_id: str | None = None,
        before_seq: int | None = None,
        after_seq: int | None = None,
        order: Literal["latest", "oldest"] = "latest",
        max_messages: int = SESSION_READ_DEFAULT_MESSAGES,
        max_chars: int = SESSION_READ_DEFAULT_CHARS,
        zone: tzinfo | None = None,
    ) -> dict:
        return read_session_slice(
            self.paths,
            session_id,
            anchor_message_id=anchor_message_id,
            before_seq=before_seq,
            after_seq=after_seq,
            order=order,
            max_messages=max_messages,
            max_chars=max_chars,
            zone=zone,
        )

    def search_message(
        self, session_id: str, message_id: str, *, include_archived: bool = False
    ) -> dict:
        self._validate_session_id(session_id)
        columns = "seq,message_id,coalesce(role,'assistant') AS role,content,at"
        visible = "session_id=? AND active=1 AND kind IN ('assistant','message') AND content<>''"
        with transaction(self.paths, write=False) as db:
            archived_filter = "" if include_archived else " AND archived=0"
            session = db.execute(
                "SELECT title, archived FROM sessions WHERE id=?" + archived_filter, (session_id,)
            ).fetchone()
            if session is None:
                raise KeyError(session_id)
            hit = db.execute(
                f"SELECT {columns} FROM session_events WHERE {visible} AND message_id=?",
                (session_id, message_id),
            ).fetchone()
            if hit is None:
                raise KeyError(message_id)
            neighbors = []
            for operator, order in (("<", "DESC"), (">", "ASC")):
                neighbors.append(
                    db.execute(
                        f"SELECT {columns} FROM session_events WHERE {visible} AND seq{operator}? ORDER BY seq {order} LIMIT 1",
                        (session_id, hit["seq"]),
                    ).fetchone()
                )
            return {
                "title": session["title"] or "Untitled session",
                "archived": bool(session["archived"]),
                "messages": [
                    {key: row[key] for key in ("message_id", "role", "content", "at")}
                    for row in (neighbors[0], hit, neighbors[1])
                    if row is not None
                ],
            }

    def _source(self, session_id, message_id, *, active_only, include_archived):
        self._validate_session_id(session_id)
        if not isinstance(message_id, str) or not SESSION_ID_RE.fullmatch(message_id):
            raise ValueError(ErrorMessage.INVALID_SOURCE_MESSAGE_ID)
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                """
                SELECT s.title,s.archived,e.kind,e.role,e.content,e.at,
                       json_extract(e.payload,'$.original_local_date') AS local_date
                FROM sessions s LEFT JOIN session_events e ON e.session_id=s.id
                  AND e.message_id=? AND (e.active=1 OR ?=0)
                WHERE s.id=? AND (s.archived=0 OR ?=1)
            """,
                (message_id, active_only, session_id, include_archived),
            ).fetchone()
        if row is None:
            raise KeyError(session_id)
        if row["kind"] != "message" or row["role"] != "user":
            raise ValueError(ErrorMessage.SOURCE_DOES_NOT_IDENTIFY_A_UNIQUE_USER_MESSAGE)
        result = {"content": row["content"], "at": row["at"]}
        if row["local_date"] is not None:
            result["original_local_date"] = row["local_date"]
        if include_archived:
            result.update(title=row["title"] or "Untitled session", archived=bool(row["archived"]))
        return result

    def user_message(self, session_id: str, message_id: str, *, active_only: bool = False) -> dict:
        return self._source(session_id, message_id, active_only=active_only, include_archived=False)

    def review_source(self, session_id: str, message_id: str) -> dict:
        return self._source(session_id, message_id, active_only=False, include_archived=True)
