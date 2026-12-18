"""组装层：进程生命周期、依赖装配与应用编排（原 bootstrap + service 合并）。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "ApplicationService": ".application.composition",
    "ConversationUseCases": ".conversation.conversation",
    "QueuedLine": ".conversation.conversation",
    "SAFE_COMMANDS": ".conversation.conversation",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
