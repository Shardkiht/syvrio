"""Vault 模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "DEFAULT_PERSONA": ".files",
    "GitSyncService": ".sync",
    "SOUL_MAX_TOKENS": ".files",
    "STAGE_CHECK": ".sync",
    "STAGE_COMMIT": ".sync",
    "STAGE_PUSH": ".sync",
    "SUMMARY_PROMPT": ".commit_summary",
    "SyncResult": ".models",
    "VaultGitRepo": ".git",
    "fallback_summary": ".commit_summary",
    "initialize_vault": ".files",
    "load_persona": ".files",
    "open_vault": ".files",
    "read_soul_document": ".files",
    "register_vault_routes": ".api",
    "render": ".export",
    "save_soul_document": ".files",
    "summarize_diff": ".commit_summary",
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
