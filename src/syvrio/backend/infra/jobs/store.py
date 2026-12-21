"""通用轻量任务表（SQLite jobs 表）：按任务类型和目标保存调度状态与检查点。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Literal

from syvrio.backend.infra.base.paths import SyvrioPaths

from ..persistence.database import encode, transaction

JobKind = Literal["context", "distillation", "dream", "title", "maintenance"]

_SHARED_FIELDS = ("state", "retry_at", "evidence_commit")


@dataclass(frozen=True)
class JobKey:
    paths: SyvrioPaths
    kind: JobKind
    target: str


def job_key(paths: SyvrioPaths, kind: JobKind, target: str) -> JobKey:
    return JobKey(paths, kind, target)


def list_jobs(paths: SyvrioPaths, kind: JobKind) -> list[JobKey]:
    with transaction(paths, write=False) as db:
        return [
            JobKey(paths, kind, row[0])
            for row in db.execute("SELECT target FROM jobs WHERE kind=? ORDER BY target", (kind,))
        ]


def pending_job_targets(paths: SyvrioPaths, kind: JobKind, targets: list[str]) -> set[str]:
    if not targets:
        return set()
    with transaction(paths, write=False) as db:
        return {
            row[0]
            for row in db.execute(
                """SELECT target FROM jobs WHERE kind=?
                AND target IN (SELECT value FROM json_each(?))""",
                (kind, encode(targets)),
            )
        }


def read_job(key: JobKey) -> dict | None:
    with transaction(key.paths, write=False) as db:
        row = db.execute(
            "SELECT state,retry_at,evidence_commit,checkpoint FROM jobs WHERE kind=? AND target=?",
            (key.kind, key.target),
        ).fetchone()
        if row is None:
            return None
        state = json.loads(row["checkpoint"])
        state.update({name: row[name] for name in _SHARED_FIELDS if row[name] is not None})
        return state


def save_job(key: JobKey, state: dict | None) -> None:
    with transaction(key.paths) as db:
        if state is None:
            db.execute("DELETE FROM jobs WHERE kind=? AND target=?", (key.kind, key.target))
            return
        checkpoint = {name: value for name, value in state.items() if name not in _SHARED_FIELDS}
        db.execute(
            """INSERT INTO jobs(kind,target,state,retry_at,evidence_commit,checkpoint)
               VALUES(?,?,?,?,?,?) ON CONFLICT(kind,target) DO UPDATE SET
               state=excluded.state,retry_at=excluded.retry_at,
               evidence_commit=excluded.evidence_commit,checkpoint=excluded.checkpoint""",
            (
                key.kind,
                key.target,
                *(state.get(name) for name in _SHARED_FIELDS),
                encode(checkpoint),
            ),
        )


def delete_jobs(db: sqlite3.Connection, target: str, kinds: tuple[JobKind, ...]) -> None:
    """在调用方事务内删除某目标的若干类型任务行（会话归档、删除时清理）。"""
    db.execute(
        "DELETE FROM jobs WHERE kind IN (SELECT value FROM json_each(?)) AND target=?",
        (encode(list(kinds)), target),
    )


def active_evidence_commits(db: sqlite3.Connection) -> list[int]:
    """未结束任务固定的证据提交号；供事务内判断固定读视图使用。"""
    return [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT evidence_commit FROM jobs "
            "WHERE evidence_commit IS NOT NULL AND state IS NOT 'completed'"
        )
    ]
