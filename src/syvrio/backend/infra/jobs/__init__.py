"""通用后台任务底座：SQLite 任务表存储、周期调度器与更新/关机准入闸门。"""

from __future__ import annotations

from .activity import ResidentActivity
from .scheduler import PeriodicTask
from .store import (
    JobKey,
    JobKind,
    job_key,
    list_jobs,
    pending_job_targets,
    read_job,
    save_job,
)

__all__ = [
    "JobKey",
    "JobKind",
    "PeriodicTask",
    "ResidentActivity",
    "job_key",
    "list_jobs",
    "pending_job_targets",
    "read_job",
    "save_job",
]
