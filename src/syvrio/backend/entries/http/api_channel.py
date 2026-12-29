"""常驻后端管理、多个客户端共享的会话通道。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeVar

from syvrio.backend.modules.contracts import (
    HISTORY_ITEM_LIMIT,
    APIError,
    AttachmentBatch,
    BackendLease,
    ConversationError,
    ErrorCode,
    ErrorMessage,
    ModelType,
    SessionDeletionChanged,
    SessionProtectedError,
    record_event,
)
from syvrio.backend.modules.sessions import SESSION_ID_RE, HistoryWindow

from .... import __version__

if TYPE_CHECKING:
    from syvrio.backend.modules.chat import ConversationTurn
from .models import (
    ActionResponse,
    CommandCatalogResponse,
    CommandInfo,
    CommandResponse,
    ContextUsageResponse,
    CreateSessionResponse,
    DeleteSessionResponse,
    DraftAttachment,
    HealthResponse,
    HistoryItem,
    HistoryResponse,
    MessageDraft,
    ModelSearchResponse,
    PendingDeletionItem,
    ProviderActionRequest,
    ProviderInfo,
    ProviderListResponse,
    ReasoningBlock,
    SessionDeletionPreview,
    SessionInfo,
    SessionListResponse,
    SwitchSessionResponse,
    ToolCallInfo,
)
from .turns import stream_frames

TOOL_CONTENT_LIMIT = 300
_T = TypeVar("_T")


class APIChannel:
    """将常驻对话及其共享服务接入统一 HTTP 协议（组合持有宿主通道）。"""

    def __init__(self, host: Any) -> None:
        self._host = host

    def startup(self, ownership: BackendLease | None = None) -> None:
        try:
            self._host.startup(ownership)
        except ConversationError as exc:
            raise APIError.from_conversation(exc) from exc

    def shutdown(self) -> None:
        self._host.shutdown()

    def warm_search_later(self) -> None:
        self._host.warm_search_later()

    def local_operations(self):
        return self._host.local_operations()

    # 宿主通道属性委托

    @property
    def backup(self):
        return self._host.backup

    @property
    def activity(self):
        return self._host.activity

    @property
    def scheduling(self):
        return self._host.scheduling

    @property
    def directory(self):
        return self._host.directory

    @property
    def conversation(self):
        return self._host.conversation

    @property
    def _service(self):
        return self._host._service

    @property
    def _app_service(self):
        return self._host._app_service

    @property
    def _background(self):
        return self._host._background

    @property
    def _sessions(self):
        return self._host._sessions

    @property
    def _runtime(self):
        return self._host._runtime

    @property
    def _conversation(self):
        return self._host._conversation

    @property
    def _commands(self):
        return self._host._commands

    @property
    def _client_lock(self):
        return self._host._client_lock

    # 模块 api 层的公共访问器：各模块路由经这些只读入口取得通道内部协作对象。

    @property
    def service(self):
        return self._host._service

    @property
    def app_service(self):
        return self._host._app_service

    @property
    def background(self):
        return self._host._background

    @property
    def sessions(self):
        return self._host._sessions

    def validate_session_id(self, session_id: str) -> None:
        self._validate_session_id(session_id)

    # 查询

    def health(self, static_ready: bool = False) -> HealthResponse:
        busy, turn_id = self.scheduling.activity()
        llm = self._service.config.llm
        settings = self.app_service.settings
        _, thinking_effort = settings.reasoning_selection()
        thinking_options = [value for value, _ in settings.reasoning_options()]
        try:
            pending_count = self.app_service.memory.pending_count()
        except Exception:
            # 探测接口在库尚未初始化或只读时降级为 0，不阻断健康检查。
            pending_count = 0
        try:
            dream_state = str(self._background.dream_status().get("state", "idle"))
        except Exception:
            # 后台状态读取失败时降级为空闲，避免影响前端顶栏。
            dream_state = "idle"
        try:
            maintenance_state = str(self._background.maintenance.status().get("state", "idle"))
        except Exception:
            # 维护状态读取失败时降级为空闲，避免影响前端顶栏。
            maintenance_state = "idle"
        try:
            distillation_state = str(self._background.distillation_status().get("state", "idle"))
        except Exception:
            # 沉淀状态读取失败时降级为空闲，避免影响前端顶栏。
            distillation_state = "idle"
        return HealthResponse(
            version=__version__,
            provider=llm.provider,
            model=llm.model,
            thinking_effort=thinking_effort,
            thinking_options=thinking_options,
            busy=busy,
            active_turn_id=turn_id,
            static_ready=static_ready,
            pending_count=pending_count,
            dream_state=dream_state,
            maintenance_state=maintenance_state,
            distillation_state=distillation_state,
        )

    def context_usage(self, session_id: str | None) -> ContextUsageResponse:
        used = 0
        if session_id is not None:
            self._validate_session_id(session_id)
            current = self._runtime.session
            if (
                current is not None
                and current.id == session_id
                and self._conversation.ask_in_flight == session_id
            ):
                # 从快照估算，因为活动回合可能同时追加记录。
                session = replace(current, records=list(current.records))
                used = self._conversation.estimate_usage(session)
            else:
                try:
                    used = self._conversation.estimate_saved_usage(session_id)
                except KeyError as exc:
                    raise APIError(
                        ErrorCode.NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404
                    ) from exc
        limits = self._conversation.context_limits(session_id)
        return ContextUsageResponse(
            session_id=session_id,
            used=used,
            limit=limits.window,
            compact_threshold=limits.compact_threshold,
            compaction_trigger_tokens=limits.trigger_tokens,
        )

    # 斜杠命令

    def command_catalog(self) -> CommandCatalogResponse:
        return CommandCatalogResponse(
            items=[
                CommandInfo(
                    name=row.name,
                    usage=row.usage,
                    description=row.description,
                    support=row.support,
                    intent=row.intent,
                    confirm=row.confirm,
                    note=row.note,
                    shortcut=row.shortcut,
                    subcommands=[
                        {"name": name, "description": description}
                        for name, description in row.subcommands
                    ],
                )
                for row in self._commands.catalog()
            ]
        )

    def execute_command(
        self,
        line: str,
        session_id: str | None,
        confirmed: bool,
        expected_message_id: str | None = None,
    ) -> CommandResponse:
        if session_id is not None:
            self._validate_session_id(session_id)
        result = self.scheduling.execute_command(
            self._commands, line, session_id, confirmed, expected_message_id
        )
        current = result.session_id or self._conversation.current_id
        return CommandResponse(
            status=result.status,
            command=result.command,
            intent=result.intent,
            message=result.message,
            data=result.data,
            session_id=current,
            refresh_sessions=result.refresh_sessions,
            refresh_history=result.refresh_history,
        )

    def edit_draft(self, session_id: str, message_id: str) -> MessageDraft:
        self._validate_session_id(session_id)
        self.scheduling.check_session(session_id, exact=True)
        inputs = self._sessions.latest_turn_inputs(session_id)
        if not inputs or inputs[-1]["id"] != message_id:
            raise APIError(
                ErrorCode.STALE_MESSAGE,
                ErrorMessage.ONLY_THE_LATEST_USER_MESSAGE_CAN_BE_EDITED,
                409,
            )
        return MessageDraft(
            text="\n\n".join(item["content"] for item in inputs),
            attachments=[
                DraftAttachment(message_id=item["id"], **file)
                for item in inputs
                for file in item.get("attachments", [])
            ],
        )

    def list_sessions(
        self, limit: int = 100, *, archived: bool = False, offset: int = 0
    ) -> SessionListResponse:
        with self._service.work.read():
            rows = self._sessions.list(
                max(1, min(limit, 500)), with_tokens=False, archived=archived, offset=offset
            )
            pending = (
                set() if archived else self._background.pending_titles([row["id"] for row in rows])
            )
        current = self._conversation.current_id
        return SessionListResponse(
            items=[
                SessionInfo(
                    id=str(row["id"]),
                    title=str(row["title"]),
                    title_pending=row["id"] in pending,
                    messages=int(row["messages"]),
                    started_at=str(row["started_at"]),
                    updated_at=str(row["updated_at"]),
                    last_message_at=str(row.get("last_message_at") or ""),
                    pinned_at=str(row.get("pinned_at") or ""),
                    current=str(row["id"]) == current,
                )
                for row in rows
            ]
        )

    def history(
        self,
        session_id: str,
        limit: int = HISTORY_ITEM_LIMIT,
        *,
        archived: bool = False,
        before_seq: int | None = None,
    ) -> HistoryResponse:
        self._validate_session_id(session_id)
        try:
            page = self._sessions.history_window(
                session_id,
                max(1, min(limit, HISTORY_ITEM_LIMIT)),
                archived=archived,
                before_seq=before_seq,
                tool_preview=TOOL_CONTENT_LIMIT,
            )
        except KeyError as exc:
            raise APIError(
                ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404
            ) from exc
        except (ValueError, OSError) as exc:
            record_event("web.history_unreadable", exc)
            raise APIError(
                ErrorCode.SESSION_UNREADABLE, ErrorMessage.SESSION_HISTORY_COULD_NOT_BE_READ, 500
            ) from exc
        return self.project_history(page, current=self._conversation.current_id == session_id)

    def tool_result(self, session_id: str, record_id: str, *, archived: bool = False) -> str:
        self._validate_session_id(session_id)
        try:
            content = self._sessions.tool_content(session_id, record_id, archived=archived)
        except KeyError as exc:
            raise APIError(
                ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404
            ) from exc
        if content is None:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_TOOL_RESULT_IS_NO_LONGER_AVAILABLE, 404
            )
        return content

    @staticmethod
    def project_history(session: HistoryWindow, *, current: bool) -> HistoryResponse:
        visible = session.records
        items: list[HistoryItem] = []
        for record in visible:
            role = record.get("type")
            base = {
                "id": str(record.get("id") or ""),
                "at": str(record.get("at") or ""),
            }
            if role == "message" and record.get("role") == "user":
                items.append(
                    HistoryItem(
                        role="user",
                        content=str(record.get("content") or ""),
                        attachments=record.get("attachments", []),
                        **base,
                    )
                )
            elif role == "assistant":
                reasoning = record.get("reasoning")
                block = None
                if isinstance(reasoning, dict) and reasoning.get("text"):
                    seconds = reasoning.get("seconds")
                    block = ReasoningBlock(
                        text=str(reasoning["text"]),
                        seconds=float(seconds) if isinstance(seconds, (int, float)) else None,
                    )
                calls = [
                    ToolCallInfo(id=str(call.get("id") or ""), name=str(call.get("name") or ""))
                    for call in (record.get("tool_calls") or [])
                    if isinstance(call, dict)
                ]
                items.append(
                    HistoryItem(
                        role="assistant",
                        content=str(record.get("content") or ""),
                        reasoning=block,
                        tool_calls=calls,
                        interrupted=bool(record.get("interrupted")),
                        **base,
                    )
                )
            elif role == "tool":
                content = str(record.get("content") or "")
                # 无稳定 ID 的旧记录无法单独取回全文，直接随历史返回。
                length = record.get("tool_content_length", len(content))
                truncated = bool(base["id"]) and length > TOOL_CONTENT_LIMIT
                items.append(
                    HistoryItem(
                        role="tool",
                        content=content[:TOOL_CONTENT_LIMIT] if truncated else content,
                        tool_content_length=length,
                        tool_content_truncated=truncated,
                        tool_call_id=record.get("tool_call_id"),
                        tool_name=str(record.get("name") or ""),
                        tool_ok=bool(record.get("ok")),
                        **base,
                    )
                )
            elif role == "turn_failed":
                items.append(
                    HistoryItem(
                        role="error",
                        content=str(record.get("content") or "Request failed."),
                        **base,
                    )
                )
            elif role == "summary":
                items.append(
                    HistoryItem(role="summary", content=str(record.get("content") or ""), **base)
                )
        return HistoryResponse(
            session_id=session.id,
            title=session.title,
            items=items,
            summary=session.summary or None,
            has_earlier=session.earlier_cursor is not None,
            earlier_cursor=session.earlier_cursor,
            current=current,
        )

    # 会话生命周期

    def create_session(self) -> CreateSessionResponse:
        self.conversation.navigate(None)
        return CreateSessionResponse()

    def switch_session(self, session_id: str) -> SwitchSessionResponse:
        self._validate_session_id(session_id)
        self.conversation.browse(session_id)
        return SwitchSessionResponse(
            session_id=session_id, title=self._sessions.session_title(session_id)
        )

    def deletion_preview(self, session_id: str) -> SessionDeletionPreview:
        self._validate_session_id(session_id)
        try:
            items, revision = self._conversation.deletion_preview(session_id, archived=True)
        except KeyError as exc:
            raise APIError(
                ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404
            ) from exc
        except SessionProtectedError as exc:
            raise APIError(ErrorCode.SESSION_PROTECTED, str(exc), 409) from exc
        except (ValueError, OSError) as exc:
            record_event("session.delete_failed", exc)
            raise APIError(
                ErrorCode.DELETE_FAILED,
                ErrorMessage.THE_RELATED_PENDING_ITEMS_COULD_NOT_BE_READ,
                500,
            ) from exc
        return SessionDeletionPreview(
            pending=[PendingDeletionItem(id=item.id, text=item.text) for item in items],
            revision=revision,
        )

    def delete_session(
        self, session_id: str, confirmed: bool, pending_revision: str = ""
    ) -> DeleteSessionResponse:
        """在用户明确确认后永久删除已归档的对话记录。"""
        self._validate_session_id(session_id)
        try:
            if not self._conversation.delete_session(
                session_id, pending_revision, confirmed=confirmed
            ):
                raise APIError(ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404)
        except SessionProtectedError as exc:
            raise APIError(ErrorCode.SESSION_PROTECTED, str(exc), 409) from exc
        except SessionDeletionChanged as exc:
            raise APIError(ErrorCode.PENDING_CHANGED, str(exc), 409) from exc
        except (OSError, ValueError) as exc:
            record_event("session.delete_failed", exc)
            raise APIError(
                ErrorCode.DELETE_FAILED,
                ErrorMessage.SESSION_COULD_NOT_BE_DELETED_THE_FILE_WAS_KEPT,
                500,
            ) from exc
        return DeleteSessionResponse(session_id=session_id)

    # 设置与供应商，对应 TUI 的 Ctrl+P

    def search_models(
        self,
        query: str,
        refresh: bool = False,
        include_all: bool = False,
        model_type: ModelType | None = None,
    ) -> ModelSearchResponse:
        items, unavailable = self._app_service.settings.search_models(
            query, refresh=refresh, include_all=include_all, model_type=model_type
        )
        return ModelSearchResponse(items=items, unavailable_providers=unavailable)

    def providers(self) -> ProviderListResponse:
        settings = self._app_service.settings
        return ProviderListResponse(
            items=[
                ProviderInfo(
                    key=option.key,
                    label=option.label,
                    configured=option.configured,
                    can_remove_key=option.can_remove_key,
                    current=option.current,
                    endpoint=settings.provider_endpoint(option.key),
                    default_endpoint=settings.provider_default_endpoint(option.key),
                )
                for option in settings.provider_options()
            ]
        )

    def provider_action(self, provider: str, body: ProviderActionRequest) -> ActionResponse:
        """供应商凭据只保存在服务器端，接口仅返回是否已配置。"""
        settings = self._app_service.settings
        if not settings.supports_provider(provider):
            raise APIError(ErrorCode.UNKNOWN_PROVIDER, ErrorMessage.UNKNOWN_PROVIDER, 404)
        with (
            self.scheduling.operation(
                "provider", require_idle=body.action not in {"set_endpoint", "reset_endpoint"}
            ),
            self.scheduling.settings_lock,
        ):
            if body.action == "remove_key":
                if not body.confirmed:
                    raise APIError(
                        ErrorCode.CONFIRM_REQUIRED,
                        ErrorMessage.CONFIRM_DELETION_OF_THE_SAVED_API_KEY,
                        409,
                    )
                result = settings.remove_provider_key(provider)
            elif body.action == "set_endpoint":
                result = settings.set_provider_endpoint(provider, body.endpoint)
            elif body.action == "reset_endpoint":
                result = settings.reset_provider_endpoint(provider)
            elif body.action == "set_key":
                result = settings.set_provider_key(provider, body.api_key)
            elif body.action == "update_key":
                result = settings.update_provider_key(provider, body.api_key)
            else:
                raise APIError(ErrorCode.INVALID_ACTION, ErrorMessage.UNKNOWN_PROVIDER_ACTION, 422)
        return ActionResponse(
            ok=result.ok,
            message=result.message,
            refresh_health=result.ok and result.config_changed,
        )

    def search_settings_operation(self, function: Callable[..., _T], *args) -> _T:
        """联网搜索设置写入与其他命令串行。

        不要求回合空闲：进行中的回合沿用开始时的路由快照，新回合读到最新路由。
        """
        with (
            self.scheduling.operation("search_settings", require_idle=False),
            self.scheduling.settings_lock,
        ):
            return function(*args)

    # 聊天流式传输

    def start_turn(
        self,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
    ) -> ConversationTurn:
        try:
            return self.scheduling.submit(message, session_id, attachments)
        except ConversationError as exc:
            raise APIError.from_conversation(exc) from exc

    def stream(self, turn: ConversationTurn, after: int = 0):
        return stream_frames(turn, after)

    def active_turn_id(self) -> int | None:
        return self._conversation.active_turn_id

    def cancel(self, turn_id: int) -> bool:
        return self.scheduling.cancel(turn_id)

    @staticmethod
    def _validate_session_id(session_id: str) -> None:
        if not SESSION_ID_RE.fullmatch(session_id):
            raise APIError(ErrorCode.INVALID_SESSION_ID, ErrorMessage.INVALID_SESSION_ID, 422)
