"""对话智能体相关的领域数据类：回合结果、上下文计划、证据决策、工具契约与工具参数。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from syvrio.backend.infra.llm.models import Usage
from syvrio.backend.modules.memory import MemoryCorrection, MemoryDraft

__all__ = [
    "AgentReply",
    "Arguments",
    "ChatSearch",
    "CompactionPhase",
    "ContextPlan",
    "Correction",
    "InsertionRequest",
    "Pending",
    "RecallQuery",
    "ReviewedEvidence",
    "Source",
    "Target",
    "ThinkingUpdate",
    "ToolOutcome",
    "ToolSpec",
    "Topic",
    "Transition",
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
class InsertionRequest:
    text: str
    finished: Event = field(default_factory=Event)
    applied: bool = False


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Topic(Arguments):
    topic: str = Field(min_length=1, description="主题标识或唯一标题（来自 list_topics/recall）")


class Source(Arguments):
    memory_id: str = Field(min_length=1, description="目标事实 ID（recall/read_topic 返回的 id）")
    commit_id: int | None = Field(
        default=None, ge=1, description="需要核对历史来源时提供该版本的提交号。"
    )


class ChatSearch(Arguments):
    query: str = Field(min_length=1, max_length=160, description="关键词或连续原文片段")
    limit: int = Field(default=10, ge=1, le=50, description="最多返回条数")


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
