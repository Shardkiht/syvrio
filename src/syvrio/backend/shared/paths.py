"""会话库与 Runtime 的目录布局值对象：只描述位置，不做磁盘校验、不落盘。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "SyvrioPaths",
]


@dataclass(frozen=True, slots=True)
class SyvrioPaths:
    vault_dir: Path
    runtime_dir: Path
    config_file: Path | None = None

    def __post_init__(self) -> None:
        # 配置中的 Vault 根目录可能是别名，检查其子路径时使用物理根目录。
        object.__setattr__(self, "vault_dir", self.vault_dir.expanduser().resolve())

    @property
    def attachments_dir(self) -> Path:
        return self.vault_dir.resolve() / "attachments"

    @property
    def cache_dir(self) -> Path:
        return self.runtime_dir.resolve() / "cache"

    @property
    def state_dir(self) -> Path:
        return self.runtime_dir / "state"

    @property
    def lock_dir(self) -> Path:
        return self.runtime_dir / "locks"

    @property
    def log_dir(self) -> Path:
        return self.runtime_dir / "logs"
