"""Vault 归档相关的领域数据类：同步阶段与结果、导出快照。"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "ExportSnapshot",
    "SyncResult",
    "SyncStage",
]


@dataclass
class SyncStage:
    name: str
    state: str = "waiting"  # 同步状态可取 waiting、running、done、skipped 或 failed。


@dataclass
class SyncResult:
    status: str  # 同步结果可取 success、partial 或 failed。
    trigger: str = "manual"
    committed: bool = False
    commit_hash: str | None = None
    pushed: bool = False
    push_skipped: bool = False
    error: str | None = None
    error_kind: str | None = None
    stages: list[SyncStage] = field(default_factory=list)
    snapshot: dict | None = None

    @property
    def ok(self) -> bool:
        return self.status == "success"


@dataclass(frozen=True)
class ExportSnapshot:
    revision: int
    soul: str | None
    tree: tuple
