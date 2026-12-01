"""常驻服务 HTTP 客户端共享的请求、响应和事件结构。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, StrictBool

from syvrio.backend.domain.model.app import TurnEvent
from syvrio.backend.domain.model.settings import ModelOption

from ...infra.persistence.attachment_policy import ATTACHMENT_POLICY, AttachmentPolicy
from ...updates.installer import UpdateProgress


class ErrorDetail(BaseModel):
    code: str
    message: str


class ApiErrorResponse(BaseModel):
    error: ErrorDetail


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str
    provider: str
    model: str
    busy: bool = False
    active_turn_id: int | None = None
    # 所有客户端共享常驻实例及其按会话维护的队列。
    single_client: bool = False
    static_ready: bool = False
    attachment_policy: AttachmentPolicy = ATTACHMENT_POLICY


class UpdateJobResponse(BaseModel):
    state: Literal["idle", "running", "failed", "completed"]
    message: str
    progress: UpdateProgress | None = None


class UpdateCheckResponse(UpdateJobResponse):
    current: str
    latest: str
    available: bool
    managed: bool


class UpdateRequest(BaseModel):
    version: str
    confirmed: StrictBool


class ManualMemoryRequest(BaseModel):
    text: str = Field(min_length=1)
    confirmed: StrictBool


class AddMemoryRequest(ManualMemoryRequest):
    topic: str = Field(min_length=1)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class EditMemoryRequest(ManualMemoryRequest):
    expected_revision: int = Field(ge=1)


class ContextUsageResponse(BaseModel):
    session_id: str | None
    used: int
    limit: int
    compact_threshold: float
    compaction_trigger_tokens: int


class SessionInfo(BaseModel):
    id: str
    title: str
    title_pending: bool = False
    messages: int = 0
    started_at: str = ""
    updated_at: str = ""
    last_message_at: str = ""
    current: bool = False


class SessionListResponse(BaseModel):
    items: list[SessionInfo]


class CreateSessionResponse(BaseModel):
    """新对话在发送第一条消息前，session_id 始终为空。"""

    session_id: str | None = None
    title: str = ""
    draft: bool = True


class SwitchSessionResponse(BaseModel):
    session_id: str
    title: str


class DeleteSessionResponse(BaseModel):
    session_id: str
    deleted: bool = True


class PendingDeletionItem(BaseModel):
    id: str
    text: str


class SessionDeletionPreview(BaseModel):
    pending: list[PendingDeletionItem]
    revision: str


class ProviderInfo(BaseModel):
    key: str
    label: str
    configured: bool
    current: bool
    can_remove_key: bool
    endpoint: str = ""


class ProviderListResponse(BaseModel):
    items: list[ProviderInfo]


class ModelSearchResponse(BaseModel):
    items: list[ModelOption]
    unavailable_providers: list[str]


class ProviderActionRequest(BaseModel):
    action: Literal["set_key", "update_key", "set_endpoint", "remove_key"]
    api_key: str = Field(default="", max_length=4096)
    endpoint: str = Field(default="", max_length=512)
    confirmed: bool = False


class ActionResponse(BaseModel):
    ok: bool
    message: str
    refresh_health: bool = False


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    submission_id: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")


class InsertRequest(ChatRequest):
    turn_id: int


class CancelRequest(BaseModel):
    turn_id: int


class CancelResponse(BaseModel):
    cancelled: bool
    turn_id: int
    active_turn_id: int | None = None


class ToolCallInfo(BaseModel):
    id: str = ""
    name: str
    arguments: dict | None = None


class ReasoningBlock(BaseModel):
    text: str = ""
    seconds: float | None = None


class HistoryItem(BaseModel):
    id: str = ""
    role: Literal["user", "assistant", "tool", "summary", "error"]
    content: str = ""
    attachments: list[dict[str, str | int]] = Field(default_factory=list)
    at: str = ""
    reasoning: ReasoningBlock | None = None
    tool_calls: list[ToolCallInfo] = Field(default_factory=list)
    tool_name: str | None = None
    tool_call_id: str | None = None
    tool_content_length: int | None = None
    tool_content_truncated: bool = False
    tool_ok: bool | None = None
    interrupted: bool = False


class DraftAttachment(BaseModel):
    message_id: str
    id: str
    name: str
    media_type: str


class MessageDraft(BaseModel):
    text: str
    attachments: list[DraftAttachment]


class HistoryResponse(BaseModel):
    session_id: str
    title: str
    items: list[HistoryItem]
    summary: str | None = None
    has_earlier: bool = False
    earlier_cursor: int | None = None
    current: bool = False


class SwitchSessionHistoryResponse(SwitchSessionResponse):
    history_version: str
    history: HistoryResponse | None


class CommandInfo(BaseModel):
    """TUI 与网页端共享的命令目录条目。"""

    name: str
    usage: str
    description: str
    support: str  # 命令支持方式可取 server、client 或 unsupported。
    intent: str = ""
    confirm: bool = False
    note: str = ""
    shortcut: str = ""
    subcommands: list[dict[str, str]] = Field(default_factory=list)


class CommandCatalogResponse(BaseModel):
    items: list[CommandInfo]


class CommandRequest(BaseModel):
    line: str = Field(min_length=1, max_length=2000)
    expected_message_id: str | None = Field(None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")
    pending_text: str | None = Field(default=None, min_length=1, max_length=100_000)
    inference_text: str | None = Field(default=None, min_length=1, max_length=100_000)
    session_id: str | None = None
    confirmed: bool = False


class CommandResponse(BaseModel):
    status: str  # 结果状态可取 ok、client、unsupported、unknown、busy、confirm_required 或 error。
    command: str
    intent: str = ""
    message: str = ""
    data: dict | None = None
    session_id: str | None = None
    refresh_sessions: bool = False
    refresh_history: bool = False


def sse_frame(event: TurnEvent) -> str:
    """序列化为 UTF-8 文本，由 Starlette 编码响应正文。"""
    payload = event.model_dump_json(exclude_none=True)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"


@dataclass(frozen=True)
class CachedHistory:
    revision: int
    version: str
    history: HistoryResponse
