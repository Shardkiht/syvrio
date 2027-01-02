from __future__ import annotations

import hashlib
import json
from pathlib import Path

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.modules.memory.models import MemoryContext, PendingItem

from ....infra.persistence.database import encode, transaction
from ....infra.persistence.errors import SessionDeletionChanged
from .source_links import CANDIDATE_SOURCES
from .undo_store import image, track

# 已归档会话的待审候选不在收件箱出现；归档期间来源核验同样不可用。
_ACTIVE_SOURCE = (
    "NOT EXISTS (SELECT 1 FROM sessions AS src "
    "WHERE src.id = candidates.session_id AND src.archived = 1)"
)


class PendingQueue:
    def __init__(self, vault: Path | SyvrioPaths):
        self.paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)

    @staticmethod
    def _item(row, related_ids):
        return PendingItem(
            **{
                k: row[k]
                for k in (
                    "id",
                    "topic",
                    "text",
                    "question",
                    "created_at",
                    "session_id",
                    "message_id",
                )
            },
            context=json.loads(row["context"]) if row["context"] else None,
            related_ids=related_ids,
        )

    def _items(self, db, rows):
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        related = {key: [] for key in ids}
        for key, memory in db.execute(
            """SELECT candidate_id,memory_id FROM candidate_related
               WHERE candidate_id IN (SELECT value FROM json_each(?)) ORDER BY candidate_id,position""",
            (encode(ids),),
        ):
            related[key].append(memory)
        return [self._item(row, related[row["id"]]) for row in rows]

    def _single(self, db, row):
        related = db.execute(
            "SELECT memory_id FROM candidate_related WHERE candidate_id=? ORDER BY position",
            (row["id"],),
        )
        return self._item(row, [ref[0] for ref in related])

    def all(self):
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                f"SELECT * FROM candidates WHERE state='pending' AND {_ACTIVE_SOURCE} ORDER BY rowid"
            ).fetchall()
            return self._items(db, rows)

    def count(self) -> int:
        with transaction(self.paths, write=False) as db:
            return db.execute(
                f"SELECT count(*) FROM candidates WHERE state='pending' AND {_ACTIVE_SOURCE}"
            ).fetchone()[0]

    def browse_page(
        self, query: str = "", after: int = 0, limit: int = 30, topic: str = ""
    ) -> dict:
        """按稳定 rowid 游标分页读取待审事实，支持字面筛选与主题精确过滤。"""
        with transaction(self.paths, write=False) as db:
            base_filters = ["state='pending'", _ACTIVE_SOURCE]
            base_args: list = []
            needle = query.strip()
            if needle:
                base_filters.append(
                    "(instr(lower(text),lower(?))>0 OR instr(lower(topic),lower(?))>0 "
                    "OR instr(lower(id),lower(?))>0 OR instr(lower(question),lower(?))>0)"
                )
                base_args.extend([needle, needle, needle, needle])
            exact = topic.strip()
            if exact:
                base_filters.append("topic=?")
                base_args.append(exact)
            where_base = " AND ".join(base_filters)
            total = int(
                db.execute(
                    f"SELECT count(*) FROM candidates WHERE {where_base}", base_args
                ).fetchone()[0]
            )
            topics = [
                row[0]
                for row in db.execute(
                    f"SELECT DISTINCT topic FROM candidates WHERE state='pending' AND {_ACTIVE_SOURCE} "
                    "AND topic<>'' ORDER BY topic"
                )
            ]
            page_filters = [*base_filters, "rowid>?"]
            rows = db.execute(
                "SELECT rowid,id,topic,text,question,created_at FROM candidates WHERE "
                + " AND ".join(page_filters)
                + " ORDER BY rowid LIMIT ?",
                (*base_args, after, limit + 1),
            ).fetchall()
            page_rows = rows[:limit]
            return {
                "items": [
                    {
                        "id": row["id"],
                        "topic": row["topic"],
                        "text": row["text"],
                        "question": row["question"],
                        "created_at": row["created_at"],
                    }
                    for row in page_rows
                ],
                "total": total,
                "next": int(page_rows[-1]["rowid"]) if len(rows) > limit else None,
                "topics": topics,
            }

    def get(self, item_id, active_only: bool = False):
        with transaction(self.paths, write=False) as db:
            query = "SELECT * FROM candidates WHERE id=? AND state='pending'"
            if active_only:
                query += f" AND {_ACTIVE_SOURCE}"
            row = db.execute(query, (item_id,)).fetchone()
            return self._single(db, row) if row else None

    def add_unique(self, item: PendingItem) -> PendingItem:
        with transaction(self.paths) as db:
            rows = db.execute(
                """SELECT * FROM candidates WHERE state='pending' AND session_id IS ?
                   AND message_id IS ? AND topic=? AND text=? AND question=?
                   AND (SELECT count(*) FROM candidate_related WHERE candidate_id=candidates.id)=?
                   AND NOT EXISTS(
                       SELECT memory_id FROM candidate_related WHERE candidate_id=candidates.id
                       EXCEPT SELECT value FROM json_each(?)
                   ) ORDER BY rowid""",
                (
                    item.session_id,
                    item.message_id,
                    item.topic,
                    item.text,
                    item.question,
                    len(item.related_ids),
                    encode(item.related_ids),
                ),
            )
            for row in rows:
                context = (
                    MemoryContext.model_validate_json(row["context"]) if row["context"] else None
                )
                if context == item.context:
                    return self._single(db, row)
            self.add(item)
            return item

    def add(self, item):
        item = PendingItem.model_validate(item.model_dump())
        with transaction(self.paths) as db:
            if self.get(item.id, active_only=False) == item:
                return
            if db.execute("SELECT 1 FROM candidates WHERE id=?", (item.id,)).fetchone():
                raise ValueError("Duplicate pending id.")
            db.execute(
                """INSERT INTO candidates(id,topic,text,question,created_at,state,context,session_id,message_id)
                       VALUES(?,?,?,?,?,'pending',?,?,?)""",
                (
                    item.id,
                    item.topic,
                    item.text,
                    item.question,
                    item.created_at,
                    item.context.model_dump_json(exclude_none=True) if item.context else None,
                    item.session_id,
                    item.message_id,
                ),
            )
            CANDIDATE_SOURCES.add(db, item.id, item.related_ids)
            track(db, "candidates", item.id, before=None)

    def resolve(self, item_id, status):
        if status not in {"approved", "rejected"}:
            raise ValueError("Invalid pending resolution.")
        with transaction(self.paths) as db:
            item = self.get(item_id)
            if item:
                before = image(db, "candidates", item_id)
                if status == "approved":
                    db.execute("DELETE FROM candidate_related WHERE candidate_id=?", (item_id,))
                    db.execute("DELETE FROM candidates WHERE id=?", (item_id,))
                else:
                    db.execute(
                        "UPDATE candidates SET state='rejected',revision=revision+1 WHERE id=?",
                        (item_id,),
                    )
                track(db, "candidates", item_id, before=before)
            return item

    def deletion_preview(self, session_id):
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                "SELECT * FROM candidates WHERE state='pending' AND session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
            return self._items(db, rows), self._deletion_revision(rows)

    def for_session(self, session_id: str) -> list[PendingItem]:
        """按创建倒序返回属于指定会话的待审候选。"""
        with transaction(self.paths, write=False) as db:
            rows = db.execute(
                "SELECT * FROM candidates WHERE state='pending' AND session_id=? ORDER BY rowid DESC",
                (session_id,),
            ).fetchall()
            return self._items(db, rows)

    @staticmethod
    def _deletion_revision(rows):
        return (
            hashlib.sha256(encode([(r["id"], r["revision"]) for r in rows]).encode()).hexdigest()
            if rows
            else ""
        )

    def remove_for_session(self, session_id, revision):
        with transaction(self.paths) as db:
            rows = db.execute(
                "SELECT id,revision FROM candidates WHERE state='pending' AND session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
            if self._deletion_revision(rows) != revision:
                raise SessionDeletionChanged(
                    "The related pending items changed. Review the updated list."
                )
            db.execute(
                """DELETE FROM candidate_related WHERE candidate_id IN
                   (SELECT id FROM candidates WHERE state='pending' AND session_id=?)""",
                (session_id,),
            )
            db.execute(
                "DELETE FROM candidates WHERE state='pending' AND session_id=?", (session_id,)
            )
