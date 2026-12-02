"""受管更新模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "PYPI": ".installer",
    "ProgressCallback": ".contracts",
    "ResidentActivity": ".activity",
    "STARTUP_SECONDS": ".installer",
    "STOP_TIMEOUT": ".installer",
    "UNIT": ".service",
    "UpdateCheckResponse": ".api",
    "UpdateError": ".installer",
    "UpdateJobResponse": ".api",
    "UpdateProgress": ".contracts",
    "UpdateRequest": ".api",
    "VERSION": ".installer",
    "check": ".service",
    "check_release": ".installer",
    "config_options": ".installer",
    "prepare_restart": ".worker",
    "register_update_routes": ".api",
    "run_worker": ".worker",
    "select_release": ".installer",
    "start": ".service",
    "status": ".service",
    "update": ".installer",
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
