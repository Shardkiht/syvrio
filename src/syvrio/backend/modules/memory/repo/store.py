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
from .queue import _ACTIVE_SOURCE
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
                db.execute(f"""
                SELECT (SELECT count(*) FROM topics WHERE archived=0) AS topics,
                       (SELECT count(*) FROM memories m JOIN topics t ON t.name=m.topic
                        WHERE m.status='active' AND t.archived=0) AS entries,
                       (SELECT count(*) FROM candidates WHERE state='pending'
                        AND {_ACTIVE_SOURCE}) AS pending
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
            version, topic_revision = db.execute(
                """SELECT (SELECT version FROM revisions WHERE domain='memories'),
                          (SELECT version FROM revisions WHERE domain='topics')"""
            ).fetchone()
            cached = self._snapshot
            if (
                cached is not None
                and cached.revision == version
                and cached.topic_revision == topic_revision
            ):
                return cached
            # 写事务的版本在回滚后可被另一份数据复用，不能发布到任一检索索引。
            revision = None if transaction_mode() == "write" else version
            audit_seq = audit.latest_sequence(db)
            snapshot = None
            if (
                cached is not None
                and revision is not None
                and cached.revision < revision
                and cached.topic_revision == topic_revision
            ):
                ids = audit.changed_memory_ids(
                    db,
                    from_revision=cached.revision,
                    to_revision=revision,
                    after_seq=cached.audit_seq,
                    through_seq=audit_seq,
                    previous_ids=cached.by_id.keys(),
                )
                if ids is not None:
                    snapshot = cached.refresh(
                        db, revision, audit_seq, ids, topic_revision=topic_revision
                    )
            if snapshot is None:
                snapshot = MemorySnapshot.read(
                    db, revision, audit_seq, topic_revision=topic_revision
                )
            if revision is not None and (
                cached is None
                or cached.revision < revision
                or (cached.revision == revision and cached.topic_revision != topic_revision)
            ):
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
            revision = evidence_versions.bump_memory_revision(db)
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
            evidence_versions.record_memory_version(db, key)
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

    def session_memory_changes(self, session_id: str) -> list[dict]:
        """按最新变更倒序返回指定会话涉及的全部正式记忆（新增/修订/演进/弃用），并附带改前快照。"""
        with transaction(self.paths, write=False) as db:
            audit_rows = db.execute(
                """SELECT a.seq, a.at, a.action, a.details
                   FROM audit a
                   WHERE json_extract(a.details, '$.session_id') = ?
                     AND a.memory_change IS NOT NULL
                     AND NOT EXISTS (
                         SELECT 1 FROM audit u
                         WHERE u.action = 'undo_memory_change' AND u.reverts = a.seq
                     )
                   ORDER BY a.seq DESC""",
                (session_id,),
            ).fetchall()

            # 汇总每条记忆在本会话里的最新审计序号、时间与动作集合。
            by_id: dict[str, dict] = {}
            for row in audit_rows:
                try:
                    details = json.loads(row["details"]) if row["details"] else {}
                except json.JSONDecodeError:
                    continue
                mid = details.get("memory_id")
                if not isinstance(mid, str) or not mid:
                    continue
                info = by_id.get(mid)
                if info is None:
                    by_id[mid] = {
                        "seq": int(row["seq"]),
                        "at": str(row["at"] or ""),
                        "actions": {str(row["action"] or "")},
                    }
                else:
                    info["actions"].add(str(row["action"] or ""))

            # 兜底补充归属本会话但无 session_id 审计行的记忆（例如历史导入或直接写入）。
            direct_rows = db.execute(
                """SELECT m.id, m.recorded_at FROM memories m
                   JOIN topics t ON t.name=m.topic
                   WHERE t.archived=0 AND m.session_id=?
                   ORDER BY m.rowid DESC""",
                (session_id,),
            ).fetchall()
            for row in direct_rows:
                mid = str(row["id"])
                if mid not in by_id:
                    by_id[mid] = {
                        "seq": 0,
                        "at": str(row["recorded_at"] or ""),
                        "actions": {"add"},
                    }

            if not by_id:
                return []

            entry_rows = db.execute(
                """SELECT m.*, t.title FROM memories m
                   JOIN topics t ON t.name=m.topic
                   WHERE t.archived=0 AND m.id IN (SELECT value FROM json_each(?))""",
                (json.dumps(list(by_id)),),
            ).fetchall()
            entries = {str(row["id"]): self._entry(row) for row in entry_rows}

            # 本会话通过跨会话 correct / transition 新建替代条目时，旧条目会作为新条目的 previous 呈现，
            # 避免在同一列表里同时重复显示「已弃用旧条 + 已更新新条」。
            folded_old: set[str] = set()
            for entry in entries.values():
                if (
                    entry.supersedes
                    and entry.supersedes in entries
                    and entry.status == STATUS_ACTIVE
                ):
                    old_entry = entries[entry.supersedes]
                    old_info = by_id.get(entry.supersedes)
                    new_info = by_id.get(entry.id)
                    if old_entry.status == STATUS_DEPRECATED or (
                        old_info and new_info and old_info["seq"] <= new_info["seq"] + 1
                    ):
                        folded_old.add(entry.supersedes)

            ordered = sorted(
                (entry for mid, entry in entries.items() if mid not in folded_old),
                key=lambda item: (by_id[item.id]["seq"], item.timestamp, item.id),
                reverse=True,
            )

        items: list[dict] = []
        for entry in ordered:
            info = by_id[entry.id]
            actions = info["actions"]
            current_snap = entry.as_recall().model_dump(exclude_none=True)
            previous: dict | None = None
            if entry.status == STATUS_DEPRECATED:
                change_kind = "deprecated"
                previous = self.previous_revision_snapshot(
                    entry.id,
                    before_revision=entry.revision,
                    session_id=session_id,
                    current=current_snap,
                ) or {**current_snap, "status": STATUS_ACTIVE}
            elif entry.supersedes:
                superseded = self.superseded_snapshot(entry.id)
                old_entry = entries.get(entry.supersedes) or self.find(entry.supersedes)
                change_kind = (
                    "updated"
                    if old_entry is not None and old_entry.status == STATUS_DEPRECATED
                    else "transitioned"
                )
                previous = superseded
            elif "correct" in actions or "update" in actions:
                change_kind = "updated"
                previous = self.previous_revision_snapshot(
                    entry.id,
                    before_revision=entry.revision,
                    session_id=session_id,
                    current=current_snap,
                )
            else:
                change_kind = "added"
                # 若本会话新增后又经历了人工编辑，仍可从修订历史带出改前快照。
                if entry.revision > 1:
                    prev = self.previous_revision_snapshot(
                        entry.id,
                        before_revision=entry.revision,
                        session_id=session_id,
                        current=current_snap,
                    )
                    if prev is not None:
                        change_kind = "updated"
                        previous = prev

            items.append(
                {
                    "id": entry.id,
                    "topic": entry.topic,
                    "topic_title": entry.topic_title,
                    "text": entry.text,
                    "status": entry.status,
                    "revision": entry.revision,
                    "timestamp": entry.timestamp,
                    "changed_at": info["at"] or entry.timestamp,
                    "change_kind": change_kind,
                    "context": entry.context.model_dump(exclude_none=True)
                    if entry.context
                    else None,
                    "supersedes": entry.supersedes,
                    "previous": previous,
                }
            )
        return items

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
        """按提交倒序返回单条记忆的版本历史快照；同一 revision 只保留最新主题快照。"""
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                """SELECT v.commit_id, v.revision, v.topic, v.status, v.text, v.recorded_at,
                          v.context, v.supersedes, v.changed_at
                   FROM memory_versions v
                   WHERE v.memory_id=?
                     AND v.commit_id=(
                         SELECT max(h.commit_id) FROM memory_versions h
                         WHERE h.memory_id=v.memory_id AND h.revision=v.revision
                     )
                   ORDER BY v.commit_id DESC""",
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
                if text == old.text and incoming == current:
                    before = dict(row)
                    del before["title"]
                    self._ensure_topic(db, topic)
                    self._move_topic_assignments(
                        db,
                        source_topic=old.topic,
                        target_topic=topic,
                        memory_id=entry_id,
                    )
                    track(db, "memories", entry_id, before=before)
                    audit.append_audit(
                        db,
                        "topic_move",
                        {
                            "memory_id": entry_id,
                            "from": old.topic,
                            "to": topic,
                            **(source or {}),
                        },
                    )
                    return self.find(entry_id)
                status, action, detail = old.status, "correct", "corrected"
                origin = source or {}
                if preserve_source:
                    sid, mid = row["session_id"], row["message_id"]
                else:
                    sid, mid = origin.get("session_id"), origin.get("message_id")

            evidence_versions.group_changes(db)
            now = serialize_timestamp(utc_now())
            if topic != old.topic:
                self._ensure_topic(db, topic)
            revision = evidence_versions.bump_memory_revision(db)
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
            evidence_versions.record_memory_version(db, entry_id)
            db.execute(
                "UPDATE topics SET updated_at=? WHERE name IN (?,?)", (now, old.topic, topic)
            )
            if not keep_history:
                evidence_versions.prune_unreferenced_drafts(db, entry_id)
            track(db, "memories", entry_id, before=before)
            self._change(db, entry_id, action, detail, revision, **(source or {}))
            return self.find(entry_id)

    def _ensure_topic(
        self,
        db,
        topic: str,
        *,
        title: str | None = None,
        description: str = "",
    ) -> None:
        row = db.execute("SELECT archived FROM topics WHERE name=?", (topic,)).fetchone()
        if row is not None:
            if row["archived"]:
                raise ValueError("Topic is archived.")
            return
        now = serialize_timestamp(utc_now())
        db.execute(
            "INSERT INTO topics(name,title,description,updated_at) VALUES(?,?,?,?)",
            (topic, title or topic.split("/")[-1], description, now),
        )
        track(db, "topics", topic, before=None)

    def _move_topic_assignments(
        self,
        db,
        *,
        source_topic: str,
        target_topic: str,
        memory_id: str | None = None,
    ) -> int:
        """统一变更记忆的归属主题：不递增 memories.revision，不写 memory_change。"""
        if memory_id is None:
            moved = db.execute(
                "UPDATE memories SET topic=? WHERE topic=?", (target_topic, source_topic)
            ).rowcount
            db.execute(
                "UPDATE memory_versions SET topic=? WHERE topic=?",
                (target_topic, source_topic),
            )
            self._move_topic_candidates(db, source_topic, target_topic)
        else:
            moved = db.execute(
                "UPDATE memories SET topic=? WHERE id=? AND topic=?",
                (target_topic, memory_id, source_topic),
            ).rowcount
            db.execute(
                "UPDATE memory_versions SET topic=? WHERE memory_id=?",
                (target_topic, memory_id),
            )
        now = serialize_timestamp(utc_now())
        db.execute(
            "UPDATE topics SET updated_at=? WHERE name IN (?,?)", (now, source_topic, target_topic)
        )
        evidence_versions.bump_topic_revision(db)
        # 主题属于目录元数据，不推进记忆内容版本；仅让进程内检索快照重新读取主题名。
        self._snapshot = None
        return moved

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

    @staticmethod
    def _parse_stored_context(raw: object) -> dict | None:
        if isinstance(raw, dict):
            return raw or None
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return None
            return parsed if isinstance(parsed, dict) and parsed else None
        return None

    @classmethod
    def _recall_snapshot(
        cls,
        entry_id: str,
        topic: object,
        status: object,
        text: object,
        raw_context: object,
        revision: object,
    ) -> dict:
        snapshot: dict = {
            "id": str(entry_id),
            "status": str(status or STATUS_ACTIVE),
            "topic": str(topic or ""),
            "text": str(text or ""),
        }
        ctx = cls._parse_stored_context(raw_context)
        if ctx:
            snapshot["context"] = ctx
        if isinstance(revision, int):
            snapshot["revision"] = revision
        return snapshot

    @staticmethod
    def _same_snapshot(left: dict, right: dict, *, include_topic: bool = True) -> bool:
        return (
            (not include_topic or left.get("topic") == right.get("topic"))
            and left.get("status") == right.get("status")
            and left.get("text") == right.get("text")
            and (left.get("context") or None) == (right.get("context") or None)
        )

    def previous_revision_snapshot(
        self,
        entry_id: str,
        *,
        before_revision: int | None = None,
        session_id: str | None = None,
        current: dict | None = None,
        include_topic_moves: bool = False,
    ) -> dict | None:
        """追溯同一条记忆在原地修订前的快照（memory_versions 优先，其次 undo_effects）。"""
        with transaction(self.paths, write=False) as db:
            if before_revision is not None:
                rows = db.execute(
                    f"""SELECT topic, status, text, context, revision
                       FROM memory_versions
                       WHERE memory_id=? AND revision{"<=" if current is not None else "<"}?
                       ORDER BY revision DESC, commit_id DESC""",
                    (entry_id, before_revision),
                )
                for row in rows:
                    cand = self._recall_snapshot(
                        entry_id,
                        row["topic"],
                        row["status"],
                        row["text"],
                        row["context"],
                        row["revision"],
                    )
                    if current is None or not self._same_snapshot(
                        cand, current, include_topic=include_topic_moves
                    ):
                        return cand
            elif current is not None:
                for row in db.execute(
                    """SELECT topic, status, text, context, revision
                       FROM memory_versions
                       WHERE memory_id=?
                       ORDER BY commit_id DESC""",
                    (entry_id,),
                ):
                    cand = self._recall_snapshot(
                        entry_id,
                        row["topic"],
                        row["status"],
                        row["text"],
                        row["context"],
                        row["revision"],
                    )
                    if not self._same_snapshot(cand, current, include_topic=include_topic_moves):
                        return cand

            params: tuple = (entry_id, session_id) if session_id else (entry_id,)
            session_clause = " AND session_id=?" if session_id else ""
            for row in db.execute(
                f"""SELECT before_row, after_row FROM undo_effects
                    WHERE entity='memories' AND entity_id=? AND before_row IS NOT NULL{session_clause}
                    ORDER BY seq DESC""",
                params,
            ):
                try:
                    before_data = json.loads(row["before_row"])
                    after_data = json.loads(row["after_row"]) if row["after_row"] else None
                except json.JSONDecodeError:
                    continue
                if not isinstance(before_data, dict):
                    continue
                if before_revision is not None:
                    if not (
                        isinstance(after_data, dict)
                        and after_data.get("revision") == before_revision
                    ):
                        continue
                elif current is not None:
                    if not (
                        isinstance(after_data, dict)
                        and after_data.get("text") == current.get("text")
                        and after_data.get("topic") == current.get("topic")
                    ):
                        continue
                cand = self._recall_snapshot(
                    entry_id,
                    before_data.get("topic"),
                    before_data.get("status"),
                    before_data.get("text"),
                    before_data.get("context"),
                    before_data.get("revision"),
                )
                if current is not None:
                    if not self._same_snapshot(cand, current, include_topic=include_topic_moves):
                        return cand
                elif not include_topic_moves and isinstance(after_data, dict):
                    after_snap = self._recall_snapshot(
                        entry_id,
                        after_data.get("topic"),
                        after_data.get("status"),
                        after_data.get("text"),
                        after_data.get("context"),
                        after_data.get("revision"),
                    )
                    if not self._same_snapshot(cand, after_snap, include_topic=False):
                        return cand
                else:
                    return cand
            if (
                include_topic_moves
                and current is not None
                and (before_revision is None or before_revision == current.get("revision"))
            ):
                for row in db.execute(
                    """SELECT json_extract(details,'$.from') AS topic
                       FROM audit
                       WHERE action='topic_move'
                         AND json_extract(details,'$.memory_id')=?
                         AND json_extract(details,'$.to')=?
                       ORDER BY seq DESC""",
                    (entry_id, current.get("topic")),
                ):
                    topic = row["topic"]
                    if not isinstance(topic, str) or not topic:
                        continue
                    cand = self._recall_snapshot(
                        entry_id,
                        topic,
                        current.get("status"),
                        current.get("text"),
                        current.get("context"),
                        current.get("revision"),
                    )
                    if not self._same_snapshot(cand, current):
                        return cand
        return None

    def superseded_snapshot(self, entry_id: str) -> dict | None:
        """若目标记忆通过跨会话替换或状态演进创建，读取其 supersedes 指向的旧记忆快照。"""
        with transaction(self.paths, write=False) as db:
            row = db.execute("SELECT supersedes FROM memories WHERE id=?", (entry_id,)).fetchone()
            if row is None or not row["supersedes"]:
                return None
            prev_id = str(row["supersedes"])
            prev = db.execute(
                "SELECT id, topic, status, text, context, revision FROM memories WHERE id=?",
                (prev_id,),
            ).fetchone()
            if prev is None:
                return None
            if prev["status"] == STATUS_DEPRECATED:
                active = db.execute(
                    """SELECT topic, status, text, context, revision
                       FROM memory_versions
                       WHERE memory_id=? AND status!=?
                       ORDER BY commit_id DESC LIMIT 1""",
                    (prev_id, STATUS_DEPRECATED),
                ).fetchone()
                if active is not None:
                    return self._recall_snapshot(
                        prev_id,
                        active["topic"],
                        active["status"],
                        active["text"],
                        active["context"],
                        active["revision"],
                    )
            return self._recall_snapshot(
                prev["id"],
                prev["topic"],
                prev["status"],
                prev["text"],
                prev["context"],
                prev["revision"],
            )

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
            "SELECT 1 FROM topics WHERE archived=0 AND name NOT IN (?, ?) "
            "AND (name=? OR substr(name,-length(?))=?) LIMIT 1",
            (old_name, new_name, leaf, "/" + leaf, "/" + leaf),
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
                evidence_versions.bump_topic_revision(db)
                self._snapshot = None
            else:
                if db.execute("SELECT 1 FROM topics WHERE name=?", (new_name,)).fetchone():
                    raise ValueError("A topic with that path already exists.")
                self._ensure_topic(db, new_name, title=clean_title, description=clean_desc)
                self._move_topic_assignments(db, source_topic=old_name, target_topic=new_name)
                db.execute("DELETE FROM topics WHERE name=?", (old_name,))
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
            moved = db.execute(
                "SELECT count(*) FROM memories WHERE topic=? AND status='active'", (source,)
            ).fetchone()[0]
            self._move_topic_assignments(db, source_topic=source, target_topic=target)
            db.execute("DELETE FROM topics WHERE name=?", (source,))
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
