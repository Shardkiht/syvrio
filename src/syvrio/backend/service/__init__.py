"""与前端无关的应用用例，按需加载公开入口。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

# 仅公开应用编排入口；数据契约和无状态工具由各自模块提供。
_EXPORTS = {
    "ApplicationService": ".composition",
    "ConversationUseCases": ".conversation",
    "MemoryUseCases": ".memory",
    "QueuedLine": ".conversation",
    "SAFE_COMMANDS": ".conversation",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
