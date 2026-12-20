"""图外装配根：只负责进程启动、顶层对象创建、依赖注入与生命周期启停。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "ApplicationService": ".service",
    "ResidentChannel": ".assembly",
    "create_api_channel": ".entry",
}
__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
