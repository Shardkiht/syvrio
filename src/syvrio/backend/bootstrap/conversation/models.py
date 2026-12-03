"""会话编排、交互契约与流式事件数据类：回合结果、队列、命令结果与 SSE 事件。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from syvrio.backend.modules.agent import AgentReply, CompactionPhase, ThinkingUpdate
from syvrio.backend.modules.sessions import Session

__all__ = [
    "CommandResult",
    "ContextLimits",
    "EventType",
    "MessageAttachment",
    "MessageEdit",
    "QueueSnapshot",
    "QueuedItem",
    "SessionSnapshot",
    "Submission",
    "SwitchResult",
    "TurnCallbacks",
    "TurnEvent",
    "TurnResult",
    "UndoOutcome",
]


EventType = Literal[
    "start",
    "message_saved",
    "message_inserted",
    "reasoning_delta",
    "reasoning_end",
    "content_delta",
    "tool_start",
    "tool_end",
    "event",
    "progress",
    "compaction",
    "done",
    "cancelled",
    "failed",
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


class MessageAttachment(BaseModel):
    id: str
    name: str
    media_type: str
    size: int


class TurnEvent(BaseModel):
    """与供应商无关的对话事件，序号在各回合内独立递增。"""

    seq: int
    type: EventType
    turn_id: int | None = None
    session_id: str | None = None
    message_id: str | None = None
    attachments: list[MessageAttachment] | None = None
    # 短暂保留的正文和思考增量、工具展示信息及错误消息。
    text: str = ""
    name: str | None = None
    seconds: float | None = None
    # 每个模型请求独占一个阶段，避免混入其他工具轮次的思考内容。
    phase: int | None = None
    steps: int | None = None
    estimated_tokens: int | None = None
    message: str | None = None
    # tool_end 携带的结果中，False 表示失败，None 表示未知。
    ok: bool | None = None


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


@dataclass
class TurnCallbacks:
    on_event: Callable[[str], None] | None = None
    on_delta: Callable[[str], None] | None = None
    on_progress: Callable[[str], None] | None = None
    on_session: Callable[[Session], None] | None = None
    on_user_message: Callable[[str], None] | None = None
    on_inserted: Callable[[str, str], None] | None = None
    on_thinking: Callable[[ThinkingUpdate], None] | None = None
    # on_event 随后会发送此工具调用的展示文本。网页事件流利用结果标记失败，
    # 无需重载历史。
    on_tool: Callable[[bool], None] | None = None
    on_compaction: Callable[[CompactionPhase], None] | None = None


@dataclass
class UndoOutcome:
    restored: str | None = None
    target_session_id: str | None = None
    failed: bool = False
    error: str | None = None
    queued_count: int = 0
    paused: bool = False
    public_error: str | None = None


@dataclass
class TurnResult:
    status: str  # 回合结果可取 ok、cancelled、failed 或 undo。
    session_id: str | None = None
    user_message_id: str | None = None
    turn_id: int | None = None
    reply: AgentReply | None = None
    content: str = ""
    error: str | None = None
    exception: Exception | None = None
    undo: UndoOutcome | None = None


@dataclass
class SwitchResult:
    session: Session | None
    label: str | None
    stats: dict = field(default_factory=dict)
