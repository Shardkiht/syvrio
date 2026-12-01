"""会话记录、视图投影和归档读写，按需加载公开入口。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "SESSION_ID_RE": ".query",
    "HistoryRevision": ".store",
    "Session": ".model",
    "SessionQuery": ".query",
    "SessionSnapshot": ".store",
    "SessionStore": ".store",
    "new_message_id": ".model",
    "now_iso": ".model",
    "record_label": ".model",
    "transcript": ".model",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
