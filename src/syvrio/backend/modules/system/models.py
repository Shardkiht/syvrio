"""系统运维模块领域模型：快照备份结果与受管更新进度契约。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BackupResult:
    """单次快照备份的执行结果。"""

    status: str  # ok | skipped | failed
    trigger: str  # manual | scheduled
    filename: str | None = None
    size: int = 0
    pruned: int = 0
    created_at: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class UpdateProgress:
    stage: str
    message: str
    downloaded: int | None = None
    total: int | None = None


ProgressCallback = Callable[[UpdateProgress], None]
