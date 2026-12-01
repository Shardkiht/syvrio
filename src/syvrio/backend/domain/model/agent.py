"""对话智能体相关的领域数据类：回合结果、上下文计划、证据决策、工具契约与工具参数。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from syvrio.backend.domain.model.llm import Usage
from syvrio.backend.domain.model.memory import MemoryCorrection, MemoryDraft

__all__ = [
    "AgentReply",
    "Arguments",
    "ChatProposal",
    "ChatSearch",
    "CompactionPhase",
    "ContextPlan",
    "Correction",
    "InsertionRequest",
    "Pending",
    "ProposalDecision",
    "RecallQuery",
    "ResolveProposals",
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


class ProposalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    proposal_id: str = Field(min_length=1)
    decision: Literal["memory", "pending", "skip"]
    question: str | None = Field(default=None, min_length=1)


@dataclass
class ChatProposal:
    id: str
    operation: str
    draft: dict
    target_id: str | None
    include_pending: bool
    read: Callable[[], tuple[tuple, dict]]
    write: Callable[[ProposalDecision], dict]
    version: tuple = ()
    shown_round: int = -1
    evidence: dict | None = None
    receipt: dict | None = None


@dataclass
class InsertionRequest:
    text: str
    finished: Event = field(default_factory=Event)
    applied: bool = False


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class ResolveProposals(Arguments):
    decisions: list[ProposalDecision] = Field(min_length=1)


class Topic(Arguments):
    topic: str = Field(min_length=1)


class Source(Arguments):
    memory_id: str = Field(min_length=1)
    commit_id: int | None = Field(
        default=None, ge=1, description="需要核对历史来源时提供该版本的提交号。"
    )


class ChatSearch(Arguments):
    query: str = Field(min_length=1, max_length=160)
    limit: int = Field(default=10, ge=1, le=50)


class Target(Arguments):
    entry_id: str = Field(min_length=1)


class Correction(MemoryCorrection):
    entry_id: str = Field(min_length=1)


class Transition(MemoryDraft):
    entry_id: str = Field(min_length=1)
    previous_valid_to: str | None = None


class Pending(MemoryDraft):
    question: str = Field(min_length=1)
    related_ids: list[str] = Field(default_factory=list)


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
