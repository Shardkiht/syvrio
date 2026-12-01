"""记忆业务包：记忆服务、后台任务与用例入口，按需加载公开入口。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {"MemoryUseCases": ".use_cases"}
__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
