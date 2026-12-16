"""Vault 模块领域模型。"""

from __future__ import annotations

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
