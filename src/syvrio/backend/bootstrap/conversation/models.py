"""会话编排的回调与结果 DTO：回合回调、撤销结果、回合结果与切换结果，仅供会话编排层使用。"""

from collections.abc import Callable
from dataclasses import dataclass, field

from syvrio.backend.modules.agent import AgentReply, CompactionPhase, ThinkingUpdate
from syvrio.backend.modules.sessions import Session

__all__ = ["TurnCallbacks", "UndoOutcome", "TurnResult", "SwitchResult"]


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
