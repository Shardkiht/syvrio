"""常驻服务 HTTP 客户端共享的请求、响应和事件结构。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from syvrio.backend.modules.contracts import ATTACHMENT_POLICY, AttachmentPolicy, ModelOption

if TYPE_CHECKING:
    from syvrio.backend.modules.chat import TurnEvent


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
    thinking_effort: str = ""
    thinking_options: list[str] = Field(default_factory=list)
    busy: bool = False
    active_turn_id: int | None = None
    static_ready: bool = False
    attachment_policy: AttachmentPolicy = ATTACHMENT_POLICY
    pending_count: int = 0
    dream_state: str = "idle"
    maintenance_state: str = "idle"
    distillation_state: str = "idle"
    backup_state: str = "idle"
    backup_error: str = ""


class ContextUsageResponse(BaseModel):
    session_id: str | None
    used: int
    limit: int
    compact_threshold: float
    compaction_trigger_tokens: int


class UsageTotals(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    requests: int = 0


class ProviderUsageItem(UsageTotals):
    provider: str


class ModelUsageItem(UsageTotals):
    provider: str
    model: str


class SourceUsageItem(UsageTotals):
    source: str


class LLMUsageResponse(BaseModel):
    range: Literal["today", "month", "all"]
    total: UsageTotals
    by_provider: list[ProviderUsageItem] = Field(default_factory=list)
    by_model: list[ModelUsageItem] = Field(default_factory=list)
    by_source: list[SourceUsageItem] = Field(default_factory=list)


class SessionInfo(BaseModel):
    id: str
    title: str
    title_pending: bool = False
    messages: int = 0
    started_at: str = ""
    updated_at: str = ""
    last_message_at: str = ""
    pinned_at: str = ""
    current: bool = False


class SessionListResponse(BaseModel):
    items: list[SessionInfo]
    has_more: bool = False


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
    default_endpoint: str = ""


class ProviderListResponse(BaseModel):
    items: list[ProviderInfo]


class ModelSearchResponse(BaseModel):
    items: list[ModelOption]
    unavailable_providers: list[str]


class ProviderActionRequest(BaseModel):
    action: Literal["set_key", "update_key", "set_endpoint", "reset_endpoint", "remove_key"]
    api_key: str = Field(default="", max_length=4096)
    endpoint: str = Field(default="", max_length=512)
    confirmed: bool = False


class ActionResponse(BaseModel):
    ok: bool
    message: str
    refresh_health: bool = False
    code: str = ""
    params: dict[str, str] = Field(default_factory=dict)


class ShortcutSettingsResponse(BaseModel):
    overrides: dict[str, str] = Field(default_factory=dict)


class ShortcutSettingsRequest(BaseModel):
    overrides: dict[str, str] = Field(default_factory=dict)


class NgrokCandidateInfo(BaseModel):
    key: Literal["ap", "jp", "au"]
    url: str


class NgrokCandidateScore(BaseModel):
    key: Literal["ap", "jp", "au"]
    url: str
    reachable: bool
    p50_ms: float | None = None
    p90_ms: float | None = None
    effective_ms: float | None = None
    failure_rate: float = 0.0
    stall_rate: float = 0.0
    penalized_until: str | None = None
    error: str = ""


class NgrokHealthSample(BaseModel):
    ok: bool
    probes: int
    failures: int
    p50_s: float
    p90_s: float
    checked_at: str


class NgrokRouteRuntime(BaseModel):
    state: Literal["idle", "probing", "pending_idle", "switching", "cooldown"]
    current_key: Literal["", "ap", "jp", "au"] = ""
    current_url: str = ""
    pending_target_key: Literal["", "ap", "jp", "au"] = ""
    pooling_supported: bool = True
    active_streams: int = 0
    in_flight: int = 0
    last_health: NgrokHealthSample | None = None
    last_scores_at: str | None = None
    last_switch_at: str | None = None
    cooldown_remaining_s: int = 0
    last_error: str = ""


class RemoteSettingsResponse(BaseModel):
    configured: bool
    domain: str
    ngrok_installed: bool = False
    ngrok_token_configured: bool = False
    share_active: bool = False
    auto_route: bool
    preferred_route: Literal["", "ap", "jp", "au"]
    candidates: list[NgrokCandidateInfo]
    scores: list[NgrokCandidateScore] = Field(default_factory=list)
    scores_at: str | None = None
    runtime: NgrokRouteRuntime | None = None


class RemoteSettingsUpdateRequest(BaseModel):
    auto_route: bool | None = None
    preferred_route: str | None = None


class RemoteProbeRequest(BaseModel):
    switch: bool = False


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
    code: str = ""
    turn_root: str = ""
    attempt_id: str = ""
    attempt_index: int | None = None
    attempt_active_index: int | None = None
    attempt_count: int | None = None
    attempt_ids: list[str] = Field(default_factory=list)


class TurnAttemptResponse(BaseModel):
    session_id: str
    turn_root: str
    attempt_id: str
    attempt_index: int
    attempt_active_index: int
    attempt_count: int
    attempt_ids: list[str]
    items: list[HistoryItem]
    history_version: str = ""
    queue_revision: int | None = None


class SelectAttemptRequest(BaseModel):
    attempt_id: str = Field(min_length=1, max_length=128)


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
    code: str = ""
    params: dict[str, str] = Field(default_factory=dict)


def sse_frame(event: TurnEvent) -> str:
    """序列化为 UTF-8 文本，由 Starlette 编码响应正文。"""
    payload = event.model_dump_json(exclude_none=True)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"


@dataclass(frozen=True)
class CachedHistory:
    revision: int
    version: str
    history: HistoryResponse
