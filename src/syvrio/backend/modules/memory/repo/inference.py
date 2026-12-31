from __future__ import annotations

from pathlib import Path

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.modules.memory.models import Entry, Inference

from ....infra.persistence.database import transaction
from . import evidence_versions
from .undo_store import image, track


def source_version(entry: Entry) -> str:
    return str(entry.revision)


class InferenceStore:
    def __init__(self, vault: Path | SyvrioPaths):
        self.paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)

    def all(self, *, at: int | None = None):
        with transaction(self.paths, write=False) as db:
            links = {}
            versions = {}
            for source, key, version in db.execute(
                "SELECT inference_id,memory_id,memory_version FROM inference_sources ORDER BY inference_id,position"
            ):
                links.setdefault(source, []).append(key)
                if version is not None:
                    versions.setdefault(source, {})[key] = version
            if at is None:
                rows = db.execute(
                    "SELECT id,kind,status,text,created_at,updated_at FROM inferences ORDER BY kind,id"
                )
            else:
                rows = db.execute(
                    """SELECT v.inference_id AS id, v.kind, v.status, v.text,
                    v.created_at, v.updated_at FROM inference_versions v
                    WHERE v.commit_id=(SELECT max(h.commit_id) FROM inference_versions h
                    WHERE h.inference_id=v.inference_id AND h.commit_id<=?)
                    ORDER BY v.kind,v.inference_id""",
                    (at,),
                )
            return [
                Inference(
                    **dict(row),
                    source_ids=links.get(row["id"], []),
                    source_versions=versions.get(row["id"], {}),
                )
                for row in rows
            ]

    @staticmethod
    def _references(db, item_id):
        return [
            (row[0], row[1])
            for row in db.execute(
                """SELECT memory_id,memory_version FROM inference_sources
                   WHERE inference_id=? ORDER BY position""",
                (item_id,),
            )
        ]

    def get(self, item_id: str) -> Inference | None:
        with transaction(self.paths, write=False) as db:
            row = db.execute(
                "SELECT id,kind,status,text,created_at,updated_at FROM inferences WHERE id=?",
                (item_id,),
            ).fetchone()
            if row is None:
                return None
            refs = self._references(db, item_id)
            return Inference(
                **dict(row),
                source_ids=[key for key, _ in refs],
                source_versions={key: version for key, version in refs if version is not None},
            )

    def count(self, status: str = "") -> int:
        with transaction(self.paths, write=False) as db:
            if status:
                row = db.execute(
                    "SELECT count(*) FROM inferences WHERE status=?", (status,)
                ).fetchone()
            else:
                row = db.execute("SELECT count(*) FROM inferences").fetchone()
            return int(row[0]) if row else 0

    def browse_page(
        self,
        status: str = "",
        query: str = "",
        after: str = "",
        limit: int = 30,
        topic: str = "",
    ) -> dict:
        """按 (kind, id) 稳定游标分页读取推断，支持主题精确过滤；来源原文由 /sources 按需加载。"""
        with transaction(self.paths, write=False) as db:
            base_filters: list[str] = []
            base_args: list = []
            if status:
                base_filters.append("status=?")
                base_args.append(status)
            needle = query.strip()
            if needle:
                base_filters.append(
                    "(instr(lower(text),lower(?))>0 OR instr(lower(kind),lower(?))>0 "
                    "OR instr(lower(id),lower(?))>0)"
                )
                base_args.extend([needle, needle, needle])
            exact = topic.strip()
            if exact:
                base_filters.append("kind=?")
                base_args.append(exact)
            where_base = (" WHERE " + " AND ".join(base_filters)) if base_filters else ""
            total = int(
                db.execute(f"SELECT count(*) FROM inferences{where_base}", base_args).fetchone()[0]
            )
            kind_where = " WHERE status=? AND kind<>''" if status else " WHERE kind<>''"
            kind_args = (status,) if status else ()
            topics = [
                row[0]
                for row in db.execute(
                    f"SELECT DISTINCT kind FROM inferences{kind_where} ORDER BY kind", kind_args
                )
            ]
            page_filters = list(base_filters)
            page_args = list(base_args)
            if after and "\n" in after:
                after_kind, after_id = after.split("\n", 1)
                page_filters.append("(kind>? OR (kind=? AND id>?))")
                page_args.extend([after_kind, after_kind, after_id])
            where_page = (" WHERE " + " AND ".join(page_filters)) if page_filters else ""
            rows = db.execute(
                f"SELECT id,kind,status,text,created_at,updated_at FROM inferences{where_page}"
                " ORDER BY kind,id LIMIT ?",
                (*page_args, limit + 1),
            ).fetchall()
            page_rows = rows[:limit]
            return {
                "items": [
                    {
                        "id": row["id"],
                        "topic": row["kind"],
                        "text": row["text"],
                        "status": row["status"],
                        "created_at": row["created_at"],
                        "updated_at": row["updated_at"],
                    }
                    for row in page_rows
                ],
                "total": total,
                "next": (
                    f"{page_rows[-1]['kind']}\n{page_rows[-1]['id']}" if len(rows) > limit else None
                ),
                "topics": topics,
            }

    def candidates_for_source(self, kind: str, key: str, version: int) -> list[tuple[str, str]]:
        with transaction(self.paths, write=False) as db:
            return [
                (row[0], row[1])
                for row in db.execute(
                    """SELECT i.id, i.text FROM inference_sources s JOIN inferences i ON i.id=s.inference_id
                   WHERE s.memory_id=? AND s.memory_version=? AND i.kind=? ORDER BY i.id""",
                    (key, version, kind),
                )
            ]

    def source_references(self, item_id: str) -> list[tuple[str, int | None]]:
        with transaction(self.paths, write=False) as db:
            if not db.execute("SELECT 1 FROM inferences WHERE id=?", (item_id,)).fetchone():
                raise KeyError(item_id)
            return self._references(db, item_id)

    def add(self, item):
        with transaction(self.paths):
            old = self.get(item.id)
            if old is not None and old != item:
                raise ValueError("Duplicate inference id.")
            self.record(item)
            return item

    def record(self, *items):
        with transaction(self.paths) as db:
            evidence_versions.group_changes(db)
            seen = set()
            for item in items:
                item = Inference.model_validate(item.model_dump())
                if item.id in seen:
                    raise ValueError("Duplicate inference id in one revision.")
                seen.add(item.id)
                before = image(db, "inferences", item.id)
                if before:
                    if (
                        before["kind"],
                        before["text"],
                        before["created_at"],
                        sorted(x["memory_id"] for x in before["_links"]),
                        {
                            x["memory_id"]: x["memory_version"]
                            for x in before["_links"]
                            if x["memory_version"] is not None
                        },
                    ) != (
                        item.kind,
                        item.text,
                        item.created_at,
                        item.source_ids,
                        item.source_versions,
                    ):
                        raise ValueError("Editing an inference's content requires a new id.")
                    if (item.status, item.updated_at) == (before["status"], before["updated_at"]):
                        continue
                    db.execute(
                        "UPDATE inferences SET status=?,updated_at=?,revision=revision+1 WHERE id=?",
                        (item.status, item.updated_at, item.id),
                    )
                else:
                    if any(
                        not db.execute("SELECT 1 FROM memories WHERE id=?", (key,)).fetchone()
                        for key in item.source_ids
                    ):
                        raise ValueError("Unknown source memory.")
                    db.execute(
                        "INSERT INTO inferences(id,kind,text,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                        (
                            item.id,
                            item.kind,
                            item.text,
                            item.status,
                            item.created_at,
                            item.updated_at,
                        ),
                    )
                    db.executemany(
                        """INSERT INTO inference_sources
                        (inference_id,position,memory_id,memory_version) VALUES(?,?,?,?)""",
                        [
                            (item.id, i, key, item.source_versions.get(key))
                            for i, key in enumerate(item.source_ids)
                        ],
                    )
                track(db, "inferences", item.id, before=before)
