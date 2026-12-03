"""应用层跨层数据类：会话快照、排队与命令交互契约（纯 dataclass，无传输层依赖）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "CommandResult",
    "ContextLimits",
    "MessageEdit",
    "QueueSnapshot",
    "QueuedItem",
    "SessionSnapshot",
    "Submission",
]


@dataclass(frozen=True)
class SessionSnapshot:
    id: str
    title: str
    messages: int
    updated_at: str
    started_at: str
    current: bool


@dataclass(frozen=True)
class ContextLimits:
    window: int
    compact_threshold: float
    trigger_tokens: int


@dataclass(frozen=True)
class MessageEdit:
    owner: str
    message_id: str
    text: str
    files: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class QueuedItem:
    session_id: str
    line: str
    index: int = 0


@dataclass(frozen=True)
class QueueSnapshot:
    items: tuple[QueuedItem, ...] = ()
    paused: bool = False

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass(frozen=True)
class Submission:
    """忙碌期提交的路由结果；界面据此决定排入队列、直接执行或取消。"""

    kind: str  # 输入处理方式可取 queued、command、undo、undo_busy 或 message。
    session_id: str | None = None
    item: QueuedItem | None = None
    message: str | None = None


@dataclass(frozen=True)
class CommandResult:
    """返回值结构固定，由客户端决定如何展示。"""

    status: str  # 结果状态可取 ok、client、unsupported、unknown、busy、confirm_required 或 error。
    command: str
    intent: str = ""
    message: str = ""
    data: dict[str, Any] | None = None
    session_id: str | None = None
    refresh_sessions: bool = False
    refresh_history: bool = False

    @classmethod
    def invalid(cls, name: str) -> CommandResult:
        return cls("unknown", name, message="Invalid command.")
