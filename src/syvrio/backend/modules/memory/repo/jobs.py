"""记忆后台任务表的领域便捷操作：底层读写复用 infra.jobs.store。"""

from __future__ import annotations

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.jobs import (
    JobKey,
    job_key,
    list_jobs,
    pending_job_targets,
    read_job,
    save_job,
)

from ....infra.persistence.database import transaction

__all__ = [
    "JobKey",
    "defer_maintenance",
    "enqueue_context_fill",
    "finish_maintenance_recheck",
    "job_key",
    "list_jobs",
    "next_maintenance_recheck",
    "pending_title_ids",
    "read_job",
    "save_job",
]


def pending_title_ids(paths: SyvrioPaths, session_ids: list[str]) -> set[str]:
    return pending_job_targets(paths, "title", session_ids)


def enqueue_context_fill(paths: SyvrioPaths, memory_id: str, version: str) -> None:
    key = JobKey(paths, "context", memory_id)
    with transaction(paths):
        if (read_job(key) or {}).get("version") != version:
            save_job(key, {"id": memory_id, "version": version})


def defer_maintenance(db, memory_id: str, commit: int) -> None:
    db.execute(
        """INSERT INTO maintenance_rechecks VALUES(?,?) ON CONFLICT(memory_id)
                  DO UPDATE SET after_commit=max(after_commit,excluded.after_commit)""",
        (memory_id, commit),
    )


def next_maintenance_recheck(db, commit: int):
    row = db.execute(
        "SELECT memory_id FROM maintenance_rechecks WHERE after_commit<? LIMIT 1", (commit,)
    ).fetchone()
    return row[0] if row else None


def finish_maintenance_recheck(db, memory_id: str, commit: int) -> None:
    db.execute(
        "DELETE FROM maintenance_rechecks WHERE memory_id=? AND after_commit<?", (memory_id, commit)
    )
