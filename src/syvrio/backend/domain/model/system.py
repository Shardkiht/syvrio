"""系统操作相关的领域数据类：hosts 映射结果。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "HostsResult",
]


@dataclass(frozen=True)
class HostsResult:
    domain: str
    ip: str
    path: Path
    changed: bool
    backup: Path | None = None
    message: str = ""
