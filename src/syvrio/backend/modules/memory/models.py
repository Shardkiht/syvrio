"""记忆业务相关的领域数据类：记忆条目、草稿、推断、反思与后台任务的结果对象。"""

from __future__ import annotations

import calendar
import re
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.base.time import parse_timestamp, serialize_timestamp, utc_timestamp
from syvrio.backend.infra.jobs import JobKey, JobKind

InferenceKind = str


__all__ = [
    "JobKey",
    "MAX_CANDIDATES",
    "Assessment",
    "InferenceKind",
    "Candidate",
    "CorrectionPreview",
    "Entry",
    "ExtractionResult",
    "ImportChunkProgress",
    "ImportDocument",
    "ImportResult",
    "Inference",
    "InferenceStatus",
    "InferenceReview",
    "JobKind",
    "MemorizeResult",
    "MemoryContext",
    "ProfileSnapshot",
    "pending_view",
    "MemoryContextPatch",
    "MemoryCorrection",
    "MemoryDraft",
    "MemoryEmotion",
    "MemoryStatus",
    "MemoryUpdate",
    "PairSuggestion",
    "PendingItem",
    "PendingSnapshot",
    "ProfileSummaryResponse",
    "ProfileSummaryView",
    "RecallEntry",
    "RecallRecord",
    "ReflectionProposal",
    "ReflectionResponse",
    "Result",
    "Review",
    "ReviewDecision",
    "SearchHit",
    "Shortlist",
    "TimeRange",
    "Title",
    "TopicInfo",
    "UndoEffect",
]


class MemoryEmotion(BaseModel):
    """按感受发生的时点分别保留用户原话。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)

    event: str | None = Field(default=None, description="当时感受原话")
    recollection: str | None = Field(default=None, description="后来回想感受原话")
    unspecified: str | None = Field(default=None, description="未指明时点的感受原话")


class MemoryContext(BaseModel):
    """可选的事实上下文；日期字符串自身保留年、月、日精度。"""

    model_config = ConfigDict(extra="forbid")

    event_time: str | None = Field(default=None, description="事件日期(YYYY/YYYY-MM/YYYY-MM-DD)")
    valid_from: str | None = Field(default=None, description="生效起始日(YYYY/YYYY-MM/YYYY-MM-DD)")
    valid_to: str | None = Field(default=None, description="生效结束日(YYYY/YYYY-MM/YYYY-MM-DD)")
    location: str | None = Field(default=None, description="明确地点")
    emotion: MemoryEmotion | None = Field(default=None, description="用户原话感受对象，非字符串")

    @property
    def emotion_texts(self) -> tuple[str, ...]:
        if self.emotion is None:
            return ()
        return tuple(self.emotion.model_dump(exclude_none=True).values())

    def index_text(self, text: str) -> str:
        return "\n".join(value for value in (text, self.location, *self.emotion_texts) if value)

    @field_validator("event_time", "valid_from", "valid_to")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value):
            raise ValueError(ErrorMessage.FACT_DATES_MUST_BE_YYYY_YYYY_MM_OR_YYYY_MM)
        parts = [int(part) for part in value.split("-")]
        try:
            date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
        except ValueError as exc:
            raise ValueError(ErrorMessage.THE_FACT_DATE_DOES_NOT_EXIST) from exc
        return value

    @field_validator("location")
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError(ErrorMessage.CONTEXT_TEXT_CANNOT_BE_EMPTY)
        return value

    @model_validator(mode="after")
    def validate_context(self) -> MemoryContext:
        if self.emotion is not None and not self.emotion_texts:
            self.emotion = None
        if self.valid_from and self.valid_to:
            start = date.fromisoformat(
                self.valid_from + "-01" * (3 - len(self.valid_from.split("-")))
            )
            end_parts = [int(part) for part in self.valid_to.split("-")]
            year = end_parts[0]
            month = end_parts[1] if len(end_parts) > 1 else 12
            day = end_parts[2] if len(end_parts) > 2 else calendar.monthrange(year, month)[1]
            if start > date(year, month, day):
                raise ValueError(ErrorMessage.THE_FACT_END_DATE_CANNOT_BE_EARLIER_THAN_ITS_START)
        return self


class MemoryContextPatch(MemoryContext):
    @model_validator(mode="after")
    def validate_context(self) -> MemoryContextPatch:
        # 局部清除情绪阶段时保留显式的空值，合并后再校验完整上下文。
        return self


class TimeRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str | None = Field(
        default=None, description="闭区间起日(YYYY/YYYY-MM/YYYY-MM-DD)，起止至少填一"
    )
    end: str | None = Field(
        default=None, description="闭区间止日(YYYY/YYYY-MM/YYYY-MM-DD)，起止至少填一"
    )

    @model_validator(mode="after")
    def validate_bounds(self) -> TimeRange:
        if self.start is None and self.end is None:
            raise ValueError(ErrorMessage.PROVIDE_A_START_OR_AN_END_FOR_A_TIME_RANGE)
        MemoryContext(valid_from=self.start, valid_to=self.end)
        return self


MemoryStatus = Literal["active", "deprecated"]


class MemoryDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, description="独立完整的单条事实短句")
    topic: str = Field(
        min_length=1,
        description="优先复用已有 topic；新建用简短宽口径名",
    )
    context: MemoryContext | None = Field(default=None, description="可选时间/地点/情绪原话")

    @field_validator("topic")
    @classmethod
    def topic_name(cls, value: str) -> str:
        if (
            "\\" in value
            or ":" in value
            or any(not part or part.startswith(".") for part in value.split("/"))
        ):
            raise ValueError(ErrorMessage.USE_A_TOPIC_NAME_OR_A_RELATIVE_TOPIC_SUCH_AS)
        return value


class MemoryCorrection(BaseModel):
    """未提交的字段保留原值，显式为空的上下文字段才清除。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str | None = Field(default=None, min_length=1, description="更新后的完整正文；不改省略")
    topic: str | None = Field(
        default=None,
        min_length=1,
        description="调整归属主题时填已有 topic；不改省略",
    )
    context: MemoryContextPatch | None = Field(
        default=None, description="局部改上下文；显式传 null 才清除"
    )
    expected_revision: int | None = Field(default=None, ge=1, description="可选乐观锁 revision")

    def apply_to(self, entry: Entry) -> MemoryDraft:
        changes = self.model_dump(exclude_unset=True, exclude={"expected_revision"})
        context = entry.context.model_dump(exclude_none=True) if entry.context else {}
        if "context" in changes:
            patch = changes.pop("context")
            if patch is None:
                context.clear()
            else:
                for key, value in patch.items():
                    if key == "emotion" and isinstance(value, dict):
                        value = {**(context.get(key) or {}), **value}
                    context[key] = value
        return MemoryDraft.model_validate(
            {"text": entry.text, "topic": entry.topic, "context": context or None, **changes}
        )


class RecallEntry(MemoryDraft):
    revision: int | None = None
    id: str = Field(min_length=1)
    status: MemoryStatus = "active"


class Candidate(MemoryDraft):
    """从文档提取的草稿，可能需要进一步澄清。"""

    question: str | None = Field(default=None, min_length=1)
    related_ids: list[str] = Field(default_factory=list)


class MemoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    context: MemoryContext | None = None
    status: MemoryStatus | None = None

    @model_validator(mode="after")
    def has_change(self) -> MemoryUpdate:
        if self.status is None and not (
            self.context and self.context.model_dump(exclude_none=True)
        ):
            raise ValueError(ErrorMessage.A_MEMORY_UPDATE_NEEDS_CONTEXT_OR_STATUS)
        return self

    def merge_context(
        self, current_context: MemoryContext | None
    ) -> tuple[MemoryContext | None, dict]:
        """只补充缺少的上下文，保留审计需要的新增字段。"""
        fields = current_context.model_dump(exclude_none=True) if current_context else {}
        incoming = self.context.model_dump(exclude_none=True) if self.context else {}
        changes = {}
        for key, value in incoming.items():
            if key == "emotion":
                current = fields.setdefault(key, {})
                for k, v in value.items():
                    if k in current and current[k] != v:
                        raise ValueError(
                            ErrorMessage.CONTEXT_FIELD_ALREADY_HAS_A_VALUE.format(f"{key}.{k}")
                        )
                    if k not in current:
                        changes.setdefault(key, {})[k] = v
                        current[k] = v
            elif key in fields and fields[key] != value:
                raise ValueError(ErrorMessage.CONTEXT_FIELD_ALREADY_HAS_A_VALUE.format(key))
            elif key not in fields:
                changes[key] = fields[key] = value
        if not changes:
            return current_context, {}
        return MemoryContext.model_validate(fields), changes


class ExtractionResult(BaseModel):
    memories: list[Candidate] = Field(default_factory=list)


InferenceStatus = Literal["hypothesis", "confirmed", "deprecated"]


class Inference(BaseModel):
    """独立假设记录；不属于事实条目，也不能作为另一推断的事实证据。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    text: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    source_ids: list[str] = Field(min_length=1)
    source_versions: dict[str, int] = Field(default_factory=dict)
    created_at: str
    updated_at: str
    status: InferenceStatus = "hypothesis"

    @field_validator("created_at", "updated_at")
    @classmethod
    def validate_timestamp(cls, value: str) -> str:
        return serialize_timestamp(parse_timestamp(value))

    @field_validator("source_ids")
    @classmethod
    def unique_sources(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError(ErrorMessage.INFERENCE_SOURCE_IDS_CANNOT_BE_EMPTY)
        return sorted({value.strip() for value in values})


class ReflectionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=600)
    source_ids: list[str] = Field(min_length=1, max_length=12)

    @field_validator("text")
    @classmethod
    def nonempty_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError(ErrorMessage.RECALL_CANDIDATES_CANNOT_BE_EMPTY)
        return value.strip()

    @field_validator("source_ids")
    @classmethod
    def unique_sources(cls, values: list[str]) -> list[str]:
        return Inference.unique_sources(values)


class ReflectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposals: list[ReflectionProposal] = Field(max_length=12)


class ProfileSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1)

    @field_validator("summary")
    @classmethod
    def nonempty_summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError(ErrorMessage.THE_PROFILE_SUMMARY_CANNOT_BE_EMPTY)
        return value.strip()


class Entry(BaseModel):
    id: str
    topic: str
    text: str
    timestamp: str
    status: str = "active"
    supersedes: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)

    revision: int = 0
    context: MemoryContext | None = None
    topic_title: str = ""

    @property
    def source_session_id(self) -> str | None:
        return self.metadata.get("session_id")

    @property
    def source_message_id(self) -> str | None:
        return self.metadata.get("message_id")

    def as_recall(self) -> RecallEntry:
        return RecallEntry(
            id=self.id,
            status=self.status,
            topic=self.topic,
            text=self.text,
            context=self.context,
            revision=self.revision,
        )

    @property
    def index_text(self) -> str:
        return self.context.index_text(self.text) if self.context else self.text

    @property
    def embedding_text(self) -> str:
        return self.text


class TopicInfo(BaseModel):
    topic: str
    title: str
    description: str = ""
    entries: int
    updated: str


class PendingItem(MemoryDraft):
    id: str = Field(default_factory=lambda: f"p-{secrets.token_hex(12)}", min_length=1)
    created_at: str = Field(default_factory=utc_timestamp)
    question: str = Field(min_length=1)
    related_ids: list[str] = Field(default_factory=list)
    session_id: str | None = None
    message_id: str | None = None

    @field_validator("created_at")
    @classmethod
    def validate_timestamp(cls, stamp: str) -> str:
        return serialize_timestamp(parse_timestamp(stamp))

    @field_validator("related_ids")
    @classmethod
    def unique_ids(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError(ErrorMessage.A_RELATED_MEMORY_ID_CANNOT_BE_EMPTY)
        return list(dict.fromkeys(values))

    @model_validator(mode="after")
    def source_pair(self) -> PendingItem:
        if (self.session_id is None) != (self.message_id is None):
            raise ValueError(ErrorMessage.A_SESSION_SOURCE_NEEDS_BOTH_A_SESSION_AND_A_MESSAGE)
        return self


@dataclass
class InferenceReview:
    items: list[Inference]
    sources: dict[str, str]
    action: str | None = None
    updated_id: str | None = None
    feedback: str | None = None


@dataclass
class PendingSnapshot:
    items: list[PendingItem]


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    memories: list[MemoryDraft]


class Review(BaseModel):
    exclude: bool


class PairSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    candidate_id: str
    kind: Literal["duplicate", "conflict"]
    reason: str = Field(min_length=1, max_length=1000)


@dataclass
class Shortlist:
    records: list[Entry]
    revision: None = None


class Title(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: StrictBool
    action: Literal["ignore", "deprecate", "transition"]
    selected_id: str | None = None  # 保留的事实，或状态变化后的事实
    previous_end: str | None = None
    current_start: str | None = None


@dataclass(frozen=True)
class ProfileSummaryView:
    text: str
    generated_at: str
    fact_count: int
    unique_count: int


@dataclass(frozen=True, slots=True)
class CorrectionPreview:
    draft: MemoryDraft
    recall_query: str


@dataclass(frozen=True, slots=True)
class RecallRecord:
    id: str
    topic: str
    text: str
    timestamp: str
    index_text: str
    context_json: str | None
    revision: int = 0
    rowid: int = field(default=0, compare=False, repr=False)

    @property
    def order(self) -> tuple[str, int]:
        return self.topic, self.rowid

    @classmethod
    def from_row(cls, row: Sequence[object]) -> RecallRecord:
        key, topic, text, stamp, raw, revision, rowid = row
        context = MemoryContext.model_validate_json(raw) if raw else None
        return cls(
            key,
            topic,
            text,
            stamp,
            context.index_text(text) if context else text,
            raw,
            revision,
            rowid,
        )

    @property
    def embedding_text(self) -> str:
        return self.text

    @property
    def context(self) -> MemoryContext | None:
        # 每个调用方获得自己的上下文对象，无法改动共享快照。
        return MemoryContext.model_validate_json(self.context_json) if self.context_json else None

    def as_recall(self, context: MemoryContext | None) -> RecallEntry:
        return RecallEntry(
            id=self.id, topic=self.topic, text=self.text, context=context, revision=self.revision
        )


@dataclass(frozen=True)
class UndoEffect:
    seq: int
    entity: str
    key: str
    before: dict | None
    after: dict | None
    conflicted: bool
    prior_references: set[str]


MAX_CANDIDATES = 4


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suggestions: list[PairSuggestion] = Field(max_length=MAX_CANDIDATES)


@dataclass
class ProfileSnapshot:
    body: str
    status: str
    stale: bool = False
    generated_at: str | None = None
    fact_count: int | None = None
    unique_count: int | None = None
    available: bool = True


@dataclass(frozen=True)
class ImportDocument:
    name: str
    content: bytes = b""
    read_error: str = ""


@dataclass
class ImportResult:
    files: int = 0
    failed_files: int = 0
    failed_chunks: int = 0
    file_chunks: list[tuple[str, int]] = field(default_factory=list)
    chunks: int = 0
    saved: int = 0
    queued: int = 0
    duplicates: int = 0
    blocked: int = 0
    errors: list[str] = field(default_factory=list)
    apply: bool = False


@dataclass
class ImportChunkProgress:
    file: str
    chunk: int
    total_chunks: int
    file_index: int
    total_files: int
    apply: bool
    saved: int = 0
    queued: int = 0
    duplicates: int = 0
    blocked: int = 0
    admitted: list[tuple[str, str]] = field(default_factory=list)
    pending: list[tuple[str, str]] = field(default_factory=list)
    error: str | None = None


def pending_view(item: PendingItem) -> dict:
    return item.model_dump(exclude={"created_at", "session_id", "message_id"}, exclude_none=True)


if TYPE_CHECKING:
    from .protocols import SearchRecord


class SearchHit(BaseModel):
    id: str = ""
    index_text: str = ""
    text: str
    topic: str
    timestamp: str = ""
    score: float = 0.0
    status: str = "active"
    context: dict[str, str | dict[str, str]] | None = None
    matched_field: str = Field(default="", exclude=True)

    @classmethod
    def from_record(cls, record: SearchRecord, score: float, matched_field: str = "") -> SearchHit:
        return cls(
            id=record.id,
            index_text=record.index_text,
            text=record.text,
            topic=record.topic,
            timestamp=record.timestamp,
            score=round(score, 4),
            matched_field=matched_field,
        )


@dataclass(slots=True)
class MemorizeResult:
    admitted: list[Entry]
    queued: list[PendingItem]
    duplicates: list[str]
    blocked: list[str]

    def to_dict(self) -> dict:
        return {
            "admitted": [
                entry.as_recall().model_dump(exclude_none=True) for entry in self.admitted
            ],
            "queued": [pending_view(item) for item in self.queued],
            "duplicates": self.duplicates,
            "blocked": self.blocked,
        }
