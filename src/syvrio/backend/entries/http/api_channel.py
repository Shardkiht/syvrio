"""常驻后端管理、多个客户端共享的会话通道。"""

from __future__ import annotations

import json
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
    TurnAttemptResponse,
)
from .turns import stream_frames

TOOL_CONTENT_LIMIT = 300
MEMORY_WRITE_INLINE_LIMIT = 16384
MEMORY_WRITE_TOOLS = frozenset({"memorize", "correct", "transition", "deprecate", "create_pending"})
MEMORY_DIFF_TOOLS = frozenset({"correct", "transition", "deprecate"})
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

    def shutdown(self, *, persist_queue: bool = True) -> None:
        if persist_queue:
            self._host.shutdown()
        else:
            self._host.shutdown(persist_queue=False)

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
        try:
            backup = self.backup.status()
            backup_state = str(backup.get("last_status") or "idle")
            backup_error = str(backup.get("last_error") or "")
        except Exception:
            # 备份状态读取失败时降级为空闲，避免阻断健康检查。
            backup_state, backup_error = "idle", ""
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
            backup_state=backup_state,
            backup_error=backup_error,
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
            code=result.code,
            params=result.params,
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
        page_size = max(1, min(limit, 500))
        with self._service.work.read():
            raw_rows = self._sessions.list(
                page_size + 1, with_tokens=False, archived=archived, offset=offset
            )
            has_more = len(raw_rows) > page_size
            rows = raw_rows[:page_size]
            pending = (
                set() if archived else self._background.pending_titles([row["id"] for row in rows])
            )
        current = self._conversation.current_id
        return SessionListResponse(
            has_more=has_more,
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
            ],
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
        return self.project_history(
            page, current=self._conversation.current_id == session_id, archived=archived
        )

    def tool_result(self, session_id: str, record_id: str, *, archived: bool = False) -> str:
        self._validate_session_id(session_id)
        try:
            record = self._sessions.tool_record(session_id, record_id, archived=archived)
        except KeyError as exc:
            raise APIError(
                ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404
            ) from exc
        if record is None:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_TOOL_RESULT_IS_NO_LONGER_AVAILABLE, 404
            )
        tool_name, ok, content = record
        if ok and tool_name in MEMORY_WRITE_TOOLS:
            enriched, _ = self._enrich_memory_write(
                session_id=session_id,
                record_id=record_id,
                tool_name=tool_name,
                content=content,
                archived=archived,
            )
            return enriched
        return content

    def _resolve_previous_memory(
        self,
        *,
        session_id: str,
        record_id: str,
        tool_name: str,
        memory: dict,
        archived: bool,
    ) -> dict | None:
        mid = memory.get("id")
        if isinstance(mid, str) and mid:
            rev = memory.get("revision")
            before_revision = rev if isinstance(rev, int) else None
            # 优先级：1-2. 本条目修订历史/撤销日志 → 3. 同会话更早工具输出 → 4. supersedes 前身 → 5. deprecate 兜底
            prev = self._service.previous_revision_snapshot(
                mid,
                before_revision=before_revision,
                session_id=session_id,
                current=memory,
                include_topic_moves=tool_name == "correct",
            )
            if prev is not None:
                return prev
            if record_id:
                prev = self._sessions.earlier_memory_snapshot(
                    session_id, record_id, mid, archived=archived, current=memory
                )
                if prev is not None:
                    return prev
            prev = self._service.superseded_snapshot(mid)
            if prev is not None:
                return prev
        if tool_name == "deprecate":
            return {**memory, "status": "active"}
        return None

    def _enrich_memory_write(
        self,
        *,
        session_id: str,
        record_id: str,
        tool_name: str,
        content: str,
        archived: bool,
    ) -> tuple[str, bool]:
        """为已落盘的记忆写入工具补齐旧历史记录的 previous 快照，并返回是否属于可直出提交。"""
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            return content, False
        if not isinstance(data, dict):
            return content, False
        if data.get("status") == "review_required" or isinstance(data.get("error"), str):
            return content, False
        committed = isinstance(data.get("memory"), dict) or isinstance(data.get("pending"), dict)
        if not committed:
            return content, False
        if (
            tool_name in MEMORY_DIFF_TOOLS
            and "previous" not in data
            and isinstance(data.get("memory"), dict)
        ):
            prev = self._resolve_previous_memory(
                session_id=session_id,
                record_id=record_id,
                tool_name=tool_name,
                memory=data["memory"],
                archived=archived,
            )
            if prev is not None:
                data = {**data, "previous": prev}
                return json.dumps(data, ensure_ascii=False), True
        return content, True

    def _format_history_items(
        self,
        session_id: str,
        records: list[dict],
        *,
        archived: bool = False,
        attempts_map: dict[str, dict] | None = None,
        include_inactive_tools: bool = False,
    ) -> list[HistoryItem]:
        needed_ids = [
            str(record.get("id") or "")
            for record in records
            if record.get("type") == "tool"
            and bool(record.get("ok"))
            and str(record.get("name") or "") in MEMORY_WRITE_TOOLS
            and record.get("id")
            and isinstance(record.get("tool_content_length"), int)
            and record["tool_content_length"] > len(str(record.get("content") or ""))
            and record["tool_content_length"] <= MEMORY_WRITE_INLINE_LIMIT
        ]
        if needed_ids:
            if include_inactive_tools:
                full_contents = self._sessions.tool_contents(
                    session_id, needed_ids, archived=archived, include_inactive=True
                )
            else:
                full_contents = self._sessions.tool_contents(
                    session_id, needed_ids, archived=archived
                )
        else:
            full_contents = {}

        def _attempt_fields(record: dict) -> dict[str, Any]:
            root = str(record.get("turn_root") or "")
            aid = str(record.get("attempt_id") or "")
            fields: dict[str, Any] = {}
            if root:
                fields["turn_root"] = root
            if aid:
                fields["attempt_id"] = aid
            info = attempts_map.get(root) if attempts_map and root else None
            if info:
                ids = list(info["ids"])
                active_id = info["active_id"]
                fields["attempt_ids"] = ids
                fields["attempt_count"] = len(ids)
                if aid in ids:
                    fields["attempt_index"] = ids.index(aid) + 1
                if active_id in ids:
                    fields["attempt_active_index"] = ids.index(active_id) + 1
            return fields

        items: list[HistoryItem] = []
        for record in records:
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
                        **_attempt_fields(record),
                    )
                )
            elif role == "tool":
                tool_name = str(record.get("name") or "")
                tool_ok = bool(record.get("ok"))
                content = full_contents.get(base["id"], str(record.get("content") or ""))
                length = (
                    len(content)
                    if base["id"] in full_contents
                    else record.get("tool_content_length", len(content))
                )
                inline_commit = False
                if (
                    tool_ok
                    and tool_name in MEMORY_WRITE_TOOLS
                    and length <= MEMORY_WRITE_INLINE_LIMIT
                ):
                    content, inline_commit = self._enrich_memory_write(
                        session_id=session_id,
                        record_id=base["id"],
                        tool_name=tool_name,
                        content=content,
                        archived=archived,
                    )
                    length = len(content)
                limit = MEMORY_WRITE_INLINE_LIMIT if inline_commit else TOOL_CONTENT_LIMIT
                # 无稳定 ID 的旧记录无法单独取回全文，直接随历史返回。
                truncated = bool(base["id"]) and length > limit
                items.append(
                    HistoryItem(
                        role="tool",
                        content=content[:limit] if truncated else content,
                        tool_content_length=length,
                        tool_content_truncated=truncated,
                        tool_call_id=record.get("tool_call_id"),
                        tool_name=tool_name,
                        tool_ok=tool_ok,
                        **base,
                        **_attempt_fields(record),
                    )
                )
            elif role == "turn_failed":
                items.append(
                    HistoryItem(
                        role="error",
                        content=str(record.get("content") or "Request failed."),
                        code=str(record.get("code") or "request_failed"),
                        **base,
                        **_attempt_fields(record),
                    )
                )
            elif role == "summary":
                items.append(
                    HistoryItem(role="summary", content=str(record.get("content") or ""), **base)
                )
        return items

    def project_history(
        self, session: HistoryWindow, *, current: bool, archived: bool = False
    ) -> HistoryResponse:
        items = self._format_history_items(
            session.id,
            session.records,
            archived=archived,
            attempts_map=session.attempts,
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

    def read_turn_attempt(
        self,
        session_id: str,
        turn_root: str,
        attempt_id: str,
        *,
        archived: bool = False,
    ) -> TurnAttemptResponse:
        self._validate_session_id(session_id)
        try:
            records, meta = self._sessions.read_attempt(
                session_id,
                turn_root,
                attempt_id,
                archived=archived,
                tool_preview=TOOL_CONTENT_LIMIT,
            )
        except KeyError as exc:
            raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.NOT_FOUND, 404) from exc
        attempts_map = {turn_root: {"ids": meta["ids"], "active_id": meta["active_id"]}}
        items = self._format_history_items(
            session_id,
            records,
            archived=archived,
            attempts_map=attempts_map,
            include_inactive_tools=True,
        )
        return TurnAttemptResponse(
            session_id=session_id,
            turn_root=turn_root,
            attempt_id=attempt_id,
            attempt_index=meta["index"],
            attempt_active_index=meta["active_index"],
            attempt_count=meta["total"],
            attempt_ids=list(meta["ids"]),
            items=items,
        )

    def select_turn_attempt(
        self, session_id: str, turn_root: str, attempt_id: str
    ) -> TurnAttemptResponse:
        self._validate_session_id(session_id)
        try:
            with self.directory.session_operation(
                session_id, "select_attempt", require_idle=True
            ) as bound:
                runtime = bound.conversation.runtime if bound is not None else self._runtime
                live = runtime.session
                target: Any = live if live is not None and live.id == session_id else session_id
                try:
                    meta = self._sessions.select_attempt(target, turn_root, attempt_id)
                except KeyError as exc:
                    raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.NOT_FOUND, 404) from exc
                except ConversationError as exc:
                    raise APIError.from_conversation(exc) from exc
                if live is not None and live.id == session_id:
                    runtime.last_plan = None
                    runtime.last_plan_session = None
                queue_revision: int | None = None
                if bound is not None:
                    target_scheduling = bound.conversation.scheduling
                    target_scheduling.history_changed()
                    queue_revision = target_scheduling.queue_state()["revision"]
                response = self.read_turn_attempt(session_id, turn_root, attempt_id, archived=False)
                return response.model_copy(
                    update={
                        "history_version": str(meta["history_revision"]),
                        "queue_revision": queue_revision,
                    }
                )
        except ConversationError as exc:
            raise APIError.from_conversation(exc) from exc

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
        self.directory.clear_pending_queue(session_id)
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
            code=result.code,
            params=result.params,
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
