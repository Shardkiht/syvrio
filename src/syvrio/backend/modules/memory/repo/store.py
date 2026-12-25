from __future__ import annotations

import json
import re
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path
from threading import Lock

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.time import local_timestamp, serialize_timestamp, utc_now
from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.modules.memory.models import (
    Entry,
    MemoryContext,
    MemoryDraft,
    MemoryUpdate,
    TopicInfo,
)
from syvrio.backend.modules.memory.models import RecallRecord as RecallRecord

from ....infra.persistence.database import DatabaseError, encode, transaction, transaction_mode
from ....infra.persistence.files import safe_component
from . import audit, evidence_versions
from .snapshot import MemorySnapshot
from .undo_store import track

SLUG_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")
STATUS_ACTIVE = "active"
STATUS_DEPRECATED = "deprecated"


def slugify(value: str) -> str:
    slug = SLUG_RE.sub("-", value.strip().lower()).replace("_", "-")
    return re.sub(r"-{2,}", "-", slug).strip("-") or "uncategorized"


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", "", text).strip().lower()


class MemoryStore:
    def __init__(self, vault: Path | SyvrioPaths):
        self.paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)
        self._snapshot_lock = Lock()
        self._snapshot: MemorySnapshot | None = None

    def ensure(self) -> None:
        with transaction(self.paths):
            pass

    def revisions(self, *domains: str) -> tuple[int, ...]:
        with transaction(self.paths, write=False) as db:
            return tuple(
                db.execute("SELECT version FROM revisions WHERE domain=?", (domain,)).fetchone()[0]
                for domain in domains
            )

    def read_topic(self, topic: str) -> tuple[str, list[Entry]]:
        with transaction(self.paths, write=False) as db:
            logical = self.topic_name(topic)
            if not db.execute(
                "SELECT 1 FROM topics WHERE archived=0 AND name=?", (logical,)
            ).fetchone():
                raise KeyError(topic)
            return logical, self.entries(logical)

    def topic_metadata(self, topic: str) -> dict[str, str]:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                "SELECT title, description FROM topics WHERE archived=0 AND name=?",
                (topic,),
            ).fetchone()
            if row is None:
                raise KeyError(topic)
            return {"title": row["title"], "description": row["description"]}

    def first_source_reference(self, session_id: str) -> str | None:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                "SELECT memory_id FROM memory_versions WHERE session_id=? ORDER BY memory_id LIMIT 1",
                (session_id,),
            ).fetchone()
            return row[0] if row else None

    def counts(self) -> dict[str, int]:
        with transaction(self.paths, write=False) as db:
            return dict(
                db.execute("""
                SELECT (SELECT count(*) FROM topics WHERE archived=0) AS topics,
                       (SELECT count(*) FROM memories m JOIN topics t ON t.name=m.topic
                        WHERE m.status='active' AND t.archived=0) AS entries,
                       (SELECT count(*) FROM candidates WHERE state='pending') AS pending
            """).fetchone()
            )

    def topic_name(self, topic: str) -> str:
        parts = topic.strip().split("/")
        if not all(safe_component(part) for part in parts):
            raise ValueError("Invalid memory topic.")
        if len(parts) == 1:
            raw = parts[0].strip()
            leaf = slugify(raw)
            with transaction(self.paths, write=False) as db:
                exact = db.execute(
                    "SELECT name FROM topics WHERE archived=0 AND name=?", (leaf,)
                ).fetchone()
                if exact is not None:
                    return exact[0]
                by_title = [
                    r[0]
                    for r in db.execute(
                        "SELECT name FROM topics WHERE archived=0 AND lower(title)=lower(?)",
                        (raw,),
                    )
                ]
                if len(by_title) == 1:
                    return by_title[0]
                names = [
                    r[0]
                    for r in db.execute(
                        "SELECT name FROM topics WHERE archived=0 AND substr(name,-length(?))=?",
                        ("/" + leaf, "/" + leaf),
                    )
                ]
            if len(names) > 1:
                raise ValueError("Ambiguous topic; supply its category.")
            return names[0] if names else "general/" + leaf
        return "/".join(map(slugify, parts))

    def revision(self) -> int:
        with transaction(self.paths, write=False) as db:
            return db.execute("SELECT version FROM revisions WHERE domain='memories'").fetchone()[0]

    def snapshot(self) -> MemorySnapshot:
        with transaction(self.paths, write=False) as db, self._snapshot_lock:
            version = db.execute(
                "SELECT version FROM revisions WHERE domain='memories'"
            ).fetchone()[0]
            cached = self._snapshot
            if cached is not None and cached.revision == version:
                return cached
            # 写事务的版本在回滚后可被另一份数据复用，不能发布到任一检索索引。
            revision = None if transaction_mode() == "write" else version
            audit_seq = audit.latest_sequence(db)
            snapshot = None
            if cached is not None and revision is not None:
                ids = audit.changed_memory_ids(
                    db,
                    from_revision=cached.revision,
                    to_revision=revision,
                    after_seq=cached.audit_seq,
                    through_seq=audit_seq,
                    previous_ids=cached.by_id.keys(),
                )
                if ids is not None:
                    snapshot = cached.refresh(db, revision, audit_seq, ids)
            if snapshot is None:
                snapshot = MemorySnapshot.read(db, revision, audit_seq)
            if revision is not None and (cached is None or cached.revision < revision):
                self._snapshot = snapshot
            return snapshot

    @staticmethod
    def new_entry_id(stamp: datetime | None = None) -> str:
        stamp = stamp or utc_now()
        return f"mem-{stamp:%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"

    @staticmethod
    def _change(db, entry_id, action, change, revision, **origin):
        details = {"memory_id": entry_id, "revision": revision, **origin}
        seq = audit.append_audit(db, action, details, memory_change=change)
        track(db, "audit", seq, before=None)

    def append(
        self,
        topic: str,
        text: str,
        *,
        when: datetime | None = None,
        title: str | None = None,
        extra: dict[str, str] | None = None,
        entry_id: str | None = None,
        context: MemoryContext | None = None,
        supersedes: str | None = None,
    ) -> Entry:
        with transaction(self.paths) as db:
            evidence_versions.group_changes(db)
            stamp = when or utc_now()
            key = entry_id or self.new_entry_id(stamp)
            topic = self.topic_name(topic)
            at = serialize_timestamp(stamp)
            while self.find(key):
                if entry_id is not None:
                    raise ValueError("Duplicate memory id.")
                key = self.new_entry_id(stamp)
            if supersedes and not self.find(supersedes):
                raise ValueError("Unknown superseded memory id.")
            fields = dict(extra or {})
            sid, mid = fields.pop("session_id", None), fields.pop("message_id", None)
            stored_topic = db.execute(
                "SELECT archived FROM topics WHERE name=?", (topic,)
            ).fetchone()
            if stored_topic and stored_topic[0]:
                raise ValueError("Topic is archived.")
            new_topic = stored_topic is None
            db.execute(
                """INSERT INTO topics(name,title,updated_at) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET updated_at=excluded.updated_at""",
                (topic, title or topic.split("/")[-1], at),
            )
            if new_topic:
                track(db, "topics", topic, before=None)
            revision = self.revision() + 1
            db.execute(
                """INSERT INTO memories(id,topic,status,text,recorded_at,context,supersedes,session_id,message_id,extensions,revision)
                VALUES(?,?,'active',?,?,?,?,?,?,?,?)""",
                (
                    key,
                    topic,
                    text,
                    at,
                    context.model_dump_json(exclude_none=True)
                    if context and context.model_dump(exclude_none=True)
                    else None,
                    supersedes,
                    sid,
                    mid,
                    encode(fields),
                    revision,
                ),
            )
            track(db, "memories", key, before=None)
            origin = {"session_id": sid, "message_id": mid} if sid is not None else {}
            self._change(db, key, "add", "created", revision, **origin)
            return self.find(key)

    def _entry(self, row):
        metadata = json.loads(row["extensions"])
        if row["session_id"]:
            metadata.update(session_id=row["session_id"], message_id=row["message_id"])
        return Entry(
            id=row["id"],
            topic=row["topic"],
            text=row["text"],
            timestamp=row["recorded_at"],
            status=row["status"],
            context=MemoryContext.model_validate_json(row["context"]) if row["context"] else None,
            metadata=metadata,
            supersedes=row["supersedes"],
            revision=row["revision"],
            topic_title=row["title"],
        )

    def entries(self, topic: str | None = None, include_inactive: bool = False) -> list[Entry]:
        with transaction(self.paths, write=False) as db:
            sql = "SELECT m.*,t.title FROM memories m JOIN topics t ON t.name=m.topic WHERE t.archived=0"
            args = []
            if topic:
                sql += " AND m.topic=?"
                args.append(self.topic_name(topic))
            if not include_inactive:
                sql += " AND m.status='active'"
            return [self._entry(r) for r in db.execute(sql + " ORDER BY m.topic,m.rowid", args)]

    def session_entries(self, session_id: str) -> list[Entry]:
        """按记录顺序返回指定会话产生的有效记忆，供同会话内直接原地补充与修正。"""
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                """SELECT m.*,t.title FROM memories m JOIN topics t ON t.name=m.topic
                   WHERE t.archived=0 AND m.status='active' AND m.session_id=?
                   ORDER BY m.rowid""",
                (session_id,),
            ).fetchall()
            return [self._entry(r) for r in rows]

    def browse_page(self, topic: str, query: str, after: str, limit: int) -> dict:
        """按稳定 ID 翻页；正文搜索按字面匹配，通配符也是普通字符。"""
        with transaction(self.paths, write=False) as db:
            filters = ["m.status='active'", "t.archived=0", "m.id>?"]
            args = [after]
            if topic:
                filters.append("m.topic=?")
                args.append(self.topic_name(topic))
            if query.strip():
                filters.append("instr(lower(m.text),lower(?))>0")
                args.append(query.strip())
            rows = db.execute(
                "SELECT m.id,m.topic,m.text,m.revision,m.recorded_at,m.context,"
                "m.supersedes,m.session_id,m.message_id FROM memories m "
                "JOIN topics t ON t.name=m.topic WHERE "
                + " AND ".join(filters)
                + " ORDER BY m.id LIMIT ?",
                (*args, limit + 1),
            ).fetchall()
            entries = []
            for row in rows[:limit]:
                context = json.loads(row["context"]) if row["context"] else None
                source = (
                    {"session_id": row["session_id"], "message_id": row["message_id"]}
                    if row["session_id"] and row["message_id"]
                    else None
                )
                entries.append(
                    {
                        "id": row["id"],
                        "topic": row["topic"],
                        "text": row["text"],
                        "revision": row["revision"],
                        "timestamp": row["recorded_at"],
                        "context": context,
                        "supersedes": row["supersedes"],
                        "source": source,
                    }
                )
            return {
                "entries": entries,
                "next": rows[limit - 1]["id"] if len(rows) > limit else None,
            }

    def memory_history(self, entry_id: str) -> list[dict]:
        """按提交倒序返回单条记忆的完整版本历史快照。"""
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                """SELECT commit_id, revision, topic, status, text, recorded_at,
                          context, supersedes, changed_at
                   FROM memory_versions
                   WHERE memory_id=?
                   ORDER BY commit_id DESC""",
                (entry_id,),
            ).fetchall()
            return [
                {
                    "commit_id": row["commit_id"],
                    "revision": row["revision"],
                    "topic": row["topic"],
                    "status": row["status"],
                    "text": row["text"],
                    "timestamp": row["recorded_at"],
                    "context": json.loads(row["context"]) if row["context"] else None,
                    "supersedes": row["supersedes"],
                    "changed_at": row["changed_at"],
                }
                for row in rows
            ]

    def evolution_chain(self, entry_id: str, *, max_depth: int = 50) -> list[dict]:
        """沿 supersedes 双向追溯状态演进链（旧 -> 新），带环路保护。"""
        with transaction(self.paths, write=False) as db:

            def fetch(mid: str) -> sqlite3.Row | None:
                return db.execute(
                    """SELECT m.id, m.topic, m.status, m.text, m.revision,
                              m.recorded_at, m.supersedes
                       FROM memories m JOIN topics t ON t.name=m.topic
                       WHERE t.archived=0 AND m.id=?""",
                    (mid,),
                ).fetchone()

            current = fetch(entry_id)
            if current is None:
                return []

            predecessors: list[sqlite3.Row] = []
            visited = {entry_id}
            cursor = current["supersedes"]
            while cursor and cursor not in visited and len(predecessors) < max_depth:
                row = fetch(cursor)
                if row is None:
                    break
                visited.add(row["id"])
                predecessors.append(row)
                cursor = row["supersedes"]
            predecessors.reverse()

            successors: list[sqlite3.Row] = []
            frontier = [entry_id]
            while frontier and len(successors) < max_depth:
                parent_id = frontier.pop(0)
                children = db.execute(
                    """SELECT m.id, m.topic, m.status, m.text, m.revision,
                              m.recorded_at, m.supersedes
                       FROM memories m JOIN topics t ON t.name=m.topic
                       WHERE t.archived=0 AND m.supersedes=?
                       ORDER BY m.recorded_at, m.id""",
                    (parent_id,),
                ).fetchall()
                for child in children:
                    if child["id"] in visited:
                        continue
                    visited.add(child["id"])
                    successors.append(child)
                    frontier.append(child["id"])
                    if len(successors) >= max_depth:
                        break

            chain = [*predecessors, current, *successors]
            return [
                {
                    "id": row["id"],
                    "topic": row["topic"],
                    "status": row["status"],
                    "text": row["text"],
                    "revision": row["revision"],
                    "timestamp": row["recorded_at"],
                    "supersedes": row["supersedes"],
                    "current": row["id"] == entry_id,
                }
                for row in chain
            ]

    def entries_from_message(self, session_id: str, message_id: str) -> list[Entry]:
        with transaction(self.paths, write=False) as db:
            return [
                self._entry(row)
                for row in db.execute(
                    """SELECT m.*, t.title FROM memories m JOIN topics t ON t.name=m.topic
                       WHERE m.session_id=? AND m.message_id=? AND m.status='active'
                       AND t.archived=0 ORDER BY m.topic,m.rowid""",
                    (session_id, message_id),
                )
            ]

    def source_texts(self, ids: set[str]) -> dict[str, str]:
        if not ids:
            return {}
        with transaction(self.paths, write=False) as db:
            return dict(
                db.execute(
                    """SELECT m.id, m.text FROM json_each(?) ids
                   JOIN memories m ON m.id=ids.value JOIN topics t ON t.name=m.topic
                   WHERE t.archived=0""",
                    (encode(sorted(ids)),),
                )
            )

    def entry_links(self, ids: set[str]) -> dict[str, dict]:
        """批量读取记忆的 supersedes 与对话来源元数据，供检索结果补齐展示。"""
        if not ids:
            return {}
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                """SELECT m.id, m.supersedes, m.session_id, m.message_id
                   FROM json_each(?) ids
                   JOIN memories m ON m.id=ids.value JOIN topics t ON t.name=m.topic
                   WHERE t.archived=0""",
                (encode(sorted(ids)),),
            ).fetchall()
            return {
                row["id"]: {
                    "supersedes": row["supersedes"],
                    "source": (
                        {"session_id": row["session_id"], "message_id": row["message_id"]}
                        if row["session_id"] and row["message_id"]
                        else None
                    ),
                }
                for row in rows
            }

    def find(self, entry_id: str) -> Entry | None:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                "SELECT m.*,t.title FROM memories m JOIN topics t ON t.name=m.topic WHERE t.archived=0 AND m.id=?",
                (entry_id,),
            ).fetchone()
            return self._entry(row) if row else None

    def save_revision(
        self,
        entry_id: str,
        change: MemoryDraft | MemoryUpdate,
        *,
        source: dict[str, str] | None = None,
        supersedes: str | None = None,
        keep_history: bool = True,
        preserve_source: bool = False,
    ) -> Entry:
        """在同一事务保存新版本、当前事实、审计和撤销依据。"""
        with transaction(self.paths) as db:
            row = db.execute(
                """SELECT m.*, t.title FROM memories m JOIN topics t ON t.name=m.topic
                   WHERE t.archived=0 AND m.id=?""",
                (entry_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Memory not found: {entry_id}")
            old = self._entry(row)
            if supersedes is not None and not isinstance(change, MemoryUpdate):
                raise ValueError("Only a supplemental update can link two existing facts.")
            if isinstance(change, MemoryUpdate):
                if change.id != entry_id or source is not None:
                    raise ValueError(
                        "A supplemental update must match its target and preserve its source."
                    )
                context, additions = change.merge_context(old.context)
                status = change.status or old.status
                detail = {"context": additions} if additions else {}
                if status != old.status:
                    detail["status"] = status
                if supersedes is not None and supersedes != old.supersedes:
                    if old.supersedes is not None:
                        raise ValueError("This fact already has a different predecessor.")
                    cyclic = db.execute(
                        """WITH RECURSIVE chain(id) AS (
                            VALUES(?) UNION SELECT m.supersedes FROM memories m
                            JOIN chain c ON m.id=c.id WHERE m.supersedes IS NOT NULL)
                            SELECT 1 FROM chain WHERE id=?""",
                        (supersedes, entry_id),
                    ).fetchone()
                    if cyclic:
                        raise ValueError("The transition would create a cycle.")
                    detail["supersedes"] = supersedes
                if not detail:
                    return old
                text, topic = old.text, old.topic
                sid, mid = row["session_id"], row["message_id"]
                action = "update"
            else:
                text, topic, context = change.text, self.topic_name(change.topic), change.context
                current = old.context.model_dump(exclude_none=True) if old.context else {}
                incoming = context.model_dump(exclude_none=True) if context else {}
                if (text, topic, incoming) == (old.text, old.topic, current):
                    return old
                status, action, detail = old.status, "correct", "corrected"
                origin = source or {}
                if preserve_source:
                    sid, mid = row["session_id"], row["message_id"]
                else:
                    sid, mid = origin.get("session_id"), origin.get("message_id")

            evidence_versions.group_changes(db)
            now = serialize_timestamp(utc_now())
            if topic != old.topic:
                target = db.execute("SELECT archived FROM topics WHERE name=?", (topic,)).fetchone()
                if target and target["archived"]:
                    raise ValueError("Topic is archived.")
                if target is None:
                    db.execute(
                        "INSERT INTO topics(name,title,updated_at) VALUES(?,?,?)",
                        (topic, topic.split("/")[-1], now),
                    )
                    track(db, "topics", topic, before=None)
            revision = self.revision() + 1
            stored_context = context.model_dump(exclude_none=True) if context else {}
            before = dict(row)
            del before["title"]
            db.execute(
                """UPDATE memories SET text=?,topic=?,context=?,status=?,session_id=?,message_id=?,
                   revision=?,supersedes=coalesce(?,supersedes) WHERE id=?""",
                (
                    text,
                    topic,
                    encode(stored_context) if stored_context else None,
                    status,
                    sid,
                    mid,
                    revision,
                    supersedes,
                    entry_id,
                ),
            )
            db.execute(
                "UPDATE topics SET updated_at=? WHERE name IN (?,?)", (now, old.topic, topic)
            )
            if not keep_history:
                evidence_versions.prune_unreferenced_drafts(db, entry_id)
            track(db, "memories", entry_id, before=before)
            self._change(db, entry_id, action, detail, revision, **(source or {}))
            return self.find(entry_id)

    def evidence_commit(self) -> int:
        with transaction(self.paths, write=False) as db:
            return evidence_versions.current(db)

    def active_entries_at(self, commit: int) -> list[Entry]:
        with transaction(self.paths, write=False) as db:
            return [self._entry(row) for row in evidence_versions.active_versions(db, commit)]

    def facts_at(self, commit: int) -> list[dict]:
        with transaction(self.paths, write=False) as db:
            rows = evidence_versions.visible_facts(db, commit)
            result = []
            for row in rows:
                fact = dict(row)
                raw = fact.pop("context")
                if raw:
                    fact["context"] = json.loads(raw)
                result.append(fact)
            return result

    def compare_versions(self, references: list[tuple[str, int | None]]) -> list[dict]:
        """批量读取指定历史版本与当前事实，保留调用方给出的顺序和缺失项。"""
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                """WITH refs AS (SELECT key AS position,json_extract(value,'$[0]') AS id,
                       json_extract(value,'$[1]') AS cited FROM json_each(?))
                   SELECT r.id,r.cited,v.commit_id,v.text,v.topic,v.status,v.context,
                          (SELECT max(h.commit_id) FROM memory_versions h WHERE h.memory_id=m.id),
                          m.text,m.topic,m.status,m.context
                   FROM refs r LEFT JOIN memory_versions v ON v.memory_id=r.id AND v.commit_id=r.cited
                   LEFT JOIN memories m ON m.id=r.id ORDER BY r.position""",
                (encode(references),),
            )

            def version(commit, text, topic, status, context):
                if text is None:
                    return None
                return {
                    "commit": commit,
                    "text": text,
                    "topic": topic,
                    "status": status,
                    "context": json.loads(context) if context else None,
                }

            return [
                {
                    "id": row[0],
                    "cited_commit": row[1],
                    "cited": version(*row[2:7]),
                    "current": version(*row[7:12]),
                }
                for row in rows
            ]

    def version_texts(self, versions: set[tuple[str, int]]) -> dict[str, str]:
        if not versions:
            return {}
        with transaction(self.paths, write=False) as db:
            return dict(
                db.execute(
                    """SELECT v.memory_id || '@' || v.commit_id,v.text
                FROM json_each(?) wanted JOIN memory_versions v
                ON v.memory_id=json_extract(wanted.value,'$[0]')
                AND v.commit_id=json_extract(wanted.value,'$[1]')""",
                    (encode(sorted(versions)),),
                )
            )

    def evidence_sources(self, ids: list[str], commit: int) -> dict[str, int]:
        with transaction(self.paths, write=False) as db:
            return dict(
                db.execute(
                    """SELECT memory_id,max(commit_id) FROM memory_versions
                WHERE memory_id IN (SELECT value FROM json_each(?)) AND commit_id<=?
                GROUP BY memory_id""",
                    (encode(ids), commit),
                )
            )

    def version_origin(self, entry_id: str, commit: int):
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                """SELECT session_id,message_id FROM memory_versions
                WHERE memory_id=? AND commit_id=?""",
                (entry_id, commit),
            ).fetchone()
            if row is None:
                raise KeyError("Memory version not found.")
            return tuple(row)

    def version_history(self, entry_id: str) -> list[dict]:
        with transaction(self.paths, write=False) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM memory_versions WHERE memory_id=? ORDER BY commit_id",
                    (entry_id,),
                )
            ]

    def set_status(self, entry_id, status):
        with transaction(self.paths):
            if not self.find(entry_id):
                return False
            self.save_revision(entry_id, MemoryUpdate(id=entry_id, status=status))
            return True

    def fill_context(self, entry_id, context):
        return self.save_revision(entry_id, MemoryUpdate(id=entry_id, context=context))

    def topics(self) -> list[TopicInfo]:
        with transaction(self.paths, write=False) as db:
            return [
                TopicInfo(
                    topic=r[0],
                    title=r[1],
                    description=r[2],
                    updated=local_timestamp(r[3])[:10],
                    entries=r[4],
                )
                for r in db.execute("""SELECT t.name,t.title,t.description,t.updated_at,count(m.id)
                FROM topics t LEFT JOIN memories m ON m.topic=t.name AND m.status='active'
                WHERE t.archived=0 GROUP BY t.name ORDER BY t.name""")
            ]

    def _resolve_active_topic(self, db, topic: str) -> str:
        raw = topic.strip()
        if not raw:
            raise KeyError(topic)
        row = db.execute("SELECT name FROM topics WHERE archived=0 AND name=?", (raw,)).fetchone()
        if row is not None:
            return row[0]
        logical = self.topic_name(raw)
        row = db.execute(
            "SELECT name FROM topics WHERE archived=0 AND name=?", (logical,)
        ).fetchone()
        if row is None:
            raise KeyError(topic)
        return row[0]

    def _move_topic_candidates(self, db, old_name: str, new_name: str) -> None:
        leaf = old_name.rsplit("/", 1)[-1]
        other_same_leaf = db.execute(
            "SELECT 1 FROM topics WHERE archived=0 AND name<>? AND (name=? OR substr(name,-length(?))=?) LIMIT 1",
            (old_name, leaf, "/" + leaf, "/" + leaf),
        ).fetchone()
        for row in db.execute("SELECT id, topic FROM candidates").fetchall():
            stored = row["topic"]
            if stored == old_name or (
                "/" not in stored and slugify(stored) == leaf and other_same_leaf is None
            ):
                db.execute("UPDATE candidates SET topic=? WHERE id=?", (new_name, row["id"]))

    def update_topic(
        self,
        topic: str,
        *,
        title: str,
        description: str = "",
        category: str | None = None,
    ) -> TopicInfo:
        """修改主题标题、描述，以及可选的外层分类（允许置空以取消分类前缀）。"""
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Topic title cannot be empty.")
        clean_desc = description.strip()
        with transaction(self.paths) as db:
            old_name = self._resolve_active_topic(db, topic)
            leaf = old_name.rsplit("/", 1)[-1]
            if category is None:
                new_name = old_name
            else:
                raw_cat = category.strip().strip("/")
                if not raw_cat:
                    new_name = leaf
                else:
                    parts = raw_cat.split("/")
                    if not all(safe_component(part) for part in parts):
                        raise ValueError("Invalid memory topic.")
                    new_name = "/".join(map(slugify, parts)) + "/" + leaf
            now = serialize_timestamp(utc_now())
            if new_name == old_name:
                db.execute(
                    "UPDATE topics SET title=?, description=?, updated_at=? WHERE name=?",
                    (clean_title, clean_desc, now, old_name),
                )
                db.execute("UPDATE revisions SET version=version+1 WHERE domain='memories'")
            else:
                if db.execute("SELECT 1 FROM topics WHERE name=?", (new_name,)).fetchone():
                    raise ValueError("A topic with that path already exists.")
                evidence_versions.group_changes(db)
                db.execute(
                    "INSERT INTO topics(name,title,description,updated_at) VALUES(?,?,?,?)",
                    (new_name, clean_title, clean_desc, now),
                )
                new_rev = self.revision() + 1
                db.execute(
                    "UPDATE memories SET topic=?, revision=? WHERE topic=?",
                    (new_name, new_rev, old_name),
                )
                self._move_topic_candidates(db, old_name, new_name)
                db.execute("DELETE FROM topics WHERE name=?", (old_name,))
                db.execute("UPDATE revisions SET version=version+1 WHERE domain='memories'")
                audit.append_audit(
                    db, "topic_rename", {"from": old_name, "to": new_name, "title": clean_title}
                )
            row = db.execute(
                """SELECT t.name,t.title,t.description,t.updated_at,count(m.id)
                FROM topics t LEFT JOIN memories m ON m.topic=t.name AND m.status='active'
                WHERE t.name=? GROUP BY t.name""",
                (new_name,),
            ).fetchone()
            return TopicInfo(
                topic=row[0],
                title=row[1],
                description=row[2],
                updated=local_timestamp(row[3])[:10],
                entries=row[4],
            )

    def merge_topic(self, source_topic: str, target_topic: str) -> dict:
        """将源主题的全部记忆与待审候选合并到目标主题，并移除源主题行。"""
        with transaction(self.paths) as db:
            source = self._resolve_active_topic(db, source_topic)
            target = self._resolve_active_topic(db, target_topic)
            if source == target:
                raise ValueError("Source and target topics must differ.")
            evidence_versions.group_changes(db)
            now = serialize_timestamp(utc_now())
            moved = db.execute(
                "SELECT count(*) FROM memories WHERE topic=? AND status='active'", (source,)
            ).fetchone()[0]
            new_rev = self.revision() + 1
            db.execute(
                "UPDATE memories SET topic=?, revision=? WHERE topic=?", (target, new_rev, source)
            )
            self._move_topic_candidates(db, source, target)
            db.execute("UPDATE topics SET updated_at=? WHERE name=?", (now, target))
            db.execute("DELETE FROM topics WHERE name=?", (source,))
            db.execute("UPDATE revisions SET version=version+1 WHERE domain='memories'")
            audit.append_audit(
                db, "topic_merge", {"source": source, "target": target, "moved": moved}
            )
            return {"source": source, "target": target, "moved": moved}

    def topic_directory(self):
        return [r.model_dump() for r in self.topics()]

    def has_text(self, text):
        return any(normalize_text(row.text) == normalize_text(text) for row in self.entries())

    def recent_context(self, limit=60):
        recent = sorted(self.entries(), key=lambda e: e.timestamp, reverse=True)[:limit]
        return "\n".join(f"[{e.topic}] {e.timestamp} {e.text}" for e in reversed(recent))


class AuditLog:
    def __init__(self, vault: Path | SyvrioPaths):
        self.paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)

    def write(self, action: str, **fields) -> None:
        with transaction(self.paths) as db:
            audit.append_audit(db, action, fields)


class ProfileReader:
    """最新已发布的画像视图；仅由 Dream 发布新版本。"""

    def __init__(self, paths):
        self.paths = paths

    def _published(self):
        try:
            with transaction(self.paths, write=False) as db:
                row = db.execute("SELECT body,metadata FROM profile WHERE singleton=1").fetchone()
                return (row[0], json.loads(row[1])) if row else ("", {})
        except sqlite3.DatabaseError as exc:
            raise DatabaseError("Could not read the published profile.") from exc

    def read_text(self):
        return self._published()[0]

    def metadata(self):
        return self._published()[1]

    def publish(self, body, metadata):
        with transaction(self.paths) as db:
            db.execute(
                "INSERT INTO profile VALUES(1,?,?) ON CONFLICT(singleton) DO UPDATE SET body=excluded.body, metadata=excluded.metadata",
                (body, encode(metadata)),
            )

    def profile_summary(self):
        from syvrio.backend.modules.memory.models import ProfileSummaryView

        body, meta = self._published()
        return (
            ProfileSummaryView(
                body,
                meta.get("generated_at", ""),
                meta.get("fact_count", 0),
                meta.get("unique_count", 0),
            )
            if body
            else None
        )
