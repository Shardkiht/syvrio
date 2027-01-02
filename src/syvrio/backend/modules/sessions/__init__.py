"""会话模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "CreateSessionResponse": ".api",
    "DeleteSessionResponse": ".api",
    "DraftAttachment": ".api",
    "HistoryItem": ".api",
    "HistoryResponse": ".api",
    "HistoryWindow": ".models",
    "MessageDraft": ".api",
    "PendingDeletionItem": ".api",
    "ReasoningBlock": ".api",
    "SESSION_ID_RE": ".models",
    "SelectAttemptRequest": ".api",
    "Session": ".models",
    "SessionDeletionPreview": ".api",
    "SessionGateway": ".protocols",
    "SessionInfo": ".api",
    "SessionListResponse": ".api",
    "SwitchSessionHistoryResponse": ".api",
    "SwitchSessionResponse": ".api",
    "ToolCallInfo": ".api",
    "TurnAttemptResponse": ".api",
    "format_session_markdown": ".export",
    "markdown_download_headers": ".export",
    "open_session_query": ".service",
    "register_sessions_routes": ".api",
    "safe_markdown_filename": ".export",
}
__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
