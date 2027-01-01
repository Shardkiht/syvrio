"""对话智能体相关的领域数据类：回合结果、上下文计划、证据决策、工具契约与工具参数。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from syvrio.backend.infra.llm.models import Usage
from syvrio.backend.modules.memory import MemoryCorrection, MemoryDraft
from syvrio.backend.modules.sessions import Session

__all__ = [
    "AgentReply",
    "Arguments",
    "ChatSearch",
    "CommandResult",
    "CompactionPhase",
    "ContextLimits",
    "ContextPlan",
    "Correction",
    "EventType",
    "ExtraTurnInput",
    "InsertionRequest",
    "MessageAttachment",
    "MessageEdit",
    "Pending",
    "QueueSnapshot",
    "QueuedItem",
    "RecallQuery",
    "ReviewedEvidence",
    "SessionList",
    "SessionRead",
    "SessionSnapshot",
    "Source",
    "Submission",
    "SwitchResult",
    "Target",
    "ThinkingUpdate",
    "ToolOutcome",
    "ToolSpec",
    "Topic",
    "Transition",
    "TurnCallbacks",
    "TurnEvent",
    "TurnResult",
    "UndoOutcome",
]


CompactionPhase = Literal["running", "done", "failed"]


@dataclass
class ContextPlan:
    messages: list[dict]
    compacted: bool = False
    evicted_records: int = 0
    summary: str = ""
    estimated_tokens: int = 0
    events: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ThinkingUpdate:
    text: str
    record_id: str | None = None
    seconds: float | None = None


@dataclass
class AgentReply:
    content: str
    events: list[str] = field(default_factory=list)
    steps: int = 0
    compacted: bool = False
    usage: Usage = field(default_factory=Usage)
    estimated_tokens: int = 0


@dataclass(frozen=True)
class ReviewedEvidence:
    operation: str
    target_id: str | None
    payload_hash: str
    version: tuple
    generation: int
    model_round: int
    reviewed_ids: frozenset[str] = frozenset()
    include_pending: bool = False


@dataclass
class ExtraTurnInput:
    text: str
    attachments: Any = None
    delivery: tuple[str, int] | None = None
    on_saved: Callable[[str], None] | None = None


@dataclass
class InsertionRequest:
    text: str
    finished: Event = field(default_factory=Event)
    applied: bool = False
    requeued: bool = False
    queued_turn_id: int | None = None


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Topic(Arguments):
    topic: str = Field(min_length=1, description="主题标识或唯一标题（来自 list_topics/recall）")


class Source(Arguments):
    memory_id: str = Field(min_length=1, description="目标事实 ID（recall/read_topic 返回的 id）")
    commit_id: int | None = Field(
        default=None, ge=1, description="需要核对历史来源时提供该版本的提交号。"
    )


class SessionList(Arguments):
    query: str | None = Field(
        default=None, max_length=160, description="可选，按会话标题关键词筛选"
    )
    start_date: str | None = Field(
        default=None, description="可选，起始本地日期（YYYY、YYYY-MM 或 YYYY-MM-DD，闭区间）"
    )
    end_date: str | None = Field(
        default=None, description="可选，结束本地日期（YYYY、YYYY-MM 或 YYYY-MM-DD，闭区间）"
    )
    limit: int = Field(default=20, ge=1, le=50, description="每页最多返回会话数")
    offset: int = Field(default=0, ge=0, description="分页偏移量")


class ChatSearch(Arguments):
    query: str = Field(min_length=1, max_length=160, description="关键词或连续原文片段")
    limit: int = Field(default=10, ge=1, le=50, description="最多返回条数")
    session_id: str | None = Field(
        default=None, min_length=1, description="可选，仅在指定未归档会话内搜索"
    )
    start_date: str | None = Field(
        default=None, description="可选，起始本地日期（YYYY、YYYY-MM 或 YYYY-MM-DD，闭区间）"
    )
    end_date: str | None = Field(
        default=None, description="可选，结束本地日期（YYYY、YYYY-MM 或 YYYY-MM-DD，闭区间）"
    )


class SessionRead(Arguments):
    session_id: str = Field(
        min_length=1, description="目标未归档会话 ID（来自 list_sessions 或 search_chats）"
    )
    anchor_message_id: str | None = Field(
        default=None, min_length=1, description="可选，围绕某条命中消息 ID 读取前后上下文"
    )
    before_seq: int | None = Field(
        default=None,
        ge=1,
        description="可选，向前翻页读取早于该 seq 的消息（与 after_seq/anchor_message_id 互斥）",
    )
    after_seq: int | None = Field(
        default=None,
        ge=1,
        description="可选，向后翻页读取晚于该 seq 的消息（与 before_seq/anchor_message_id 互斥）",
    )
    order: Literal["latest", "oldest"] = Field(
        default="latest", description="未指定游标时读取最新一段（latest）还是最早一段（oldest）"
    )
    max_messages: int = Field(
        default=12, ge=1, le=20, description="单次最多返回消息条数（上限 20）"
    )
    max_chars: int = Field(
        default=6000, ge=200, le=8000, description="单次返回正文的字符预算上限（硬顶 8000）"
    )


class Target(Arguments):
    memory_id: str = Field(min_length=1, description="目标事实 ID（recall/read_topic 返回的 id）")


class Correction(MemoryCorrection):
    memory_id: str = Field(
        min_length=1, description="要修改的事实 ID（recall/read_topic 返回的 id）"
    )


class Transition(MemoryDraft):
    memory_id: str = Field(
        min_length=1, description="发生变化的旧事实 ID（recall/read_topic 返回的 id）"
    )
    previous_valid_to: str | None = Field(
        default=None, description="旧事实结束日(YYYY/YYYY-MM/YYYY-MM-DD)"
    )


class Pending(MemoryDraft):
    question: str = Field(min_length=1, description="待用户确认的歧义问题")
    related_ids: list[str] = Field(default_factory=list, description="相关已有事实 ID 列表")


@dataclass(slots=True)
class RecallQuery:
    text: str
    cue: bool = False
    rewritten: bool = False
    original: str = ""
    rewrite_timed_out: bool = False


@dataclass
class ToolOutcome:
    ok: bool
    content: str
    display: str
    duration_ms: int = 0
    data: dict | None = None


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Callable[[dict], ToolOutcome]
    timeout: float = 60.0
    executor: str = "default"
    mutating: bool = False
    mutating_when: Callable[[dict], bool] | None = None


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
    submission_id: str | None = None
    attachments: list[MessageAttachment] | None = None
    text: str = ""
    content: str | None = None
    name: str | None = None
    seconds: float | None = None
    phase: int | None = None
    steps: int | None = None
    estimated_tokens: int | None = None
    message: str | None = None
    code: str | None = None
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
    code: str = ""
    params: dict[str, Any] = field(default_factory=dict)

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
    on_tool: Callable[[bool, str | None], None] | None = None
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
    error_code: str = ""
    exception: Exception | None = None
    undo: UndoOutcome | None = None


@dataclass
class SwitchResult:
    session: Session | None
    label: str | None
    stats: dict = field(default_factory=dict)
