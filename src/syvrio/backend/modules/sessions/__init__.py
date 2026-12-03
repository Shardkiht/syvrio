"""会话模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "SESSION_ID_RE": ".repo.query",
    "CreateSessionResponse": ".api",
    "DeliveryReceipt": ".models",
    "DeleteSessionResponse": ".api",
    "DraftAttachment": ".api",
    "HistoryItem": ".api",
    "HistoryResponse": ".api",
    "HistoryRevision": ".models",
    "HistoryWindow": ".models",
    "MessageDraft": ".api",
    "PendingDeletionItem": ".api",
    "ReasoningBlock": ".api",
    "ReceiptStore": ".repo.receipts",
    "Session": ".models",
    "SessionDeletionPreview": ".api",
    "SessionGateway": ".repo.protocols",
    "SessionInfo": ".api",
    "SessionListResponse": ".api",
    "SessionQuery": ".repo.query",
    "SessionState": ".models",
    "SessionStore": ".repo.store",
    "SwitchSessionHistoryResponse": ".api",
    "SwitchSessionResponse": ".api",
    "ToolCallInfo": ".api",
    "first_title_exchange": ".models",
    "register_sessions_routes": ".api",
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
