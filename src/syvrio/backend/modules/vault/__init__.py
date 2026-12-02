"""Vault 模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "ACTIVE_VAULT_PATHS": ".git",
    "DEFAULT_PERSONA": ".files",
    "ExportSnapshot": ".models",
    "GitSyncService": ".sync",
    "RETRYABLE": ".sync",
    "SENSITIVE_PATTERNS": ".git",
    "SOUL_FILENAME": ".files",
    "STAGE_CHECK": ".sync",
    "STAGE_COMMIT": ".sync",
    "STAGE_PUSH": ".sync",
    "STAGE_REFRESH": ".sync",
    "STAGES": ".sync",
    "SUMMARY_PROMPT": ".commit_summary",
    "SyncResult": ".models",
    "SyncStage": ".models",
    "VAULT_GITIGNORE": ".git",
    "VaultGitRepo": ".git",
    "ensure_vault_gitignore": ".git",
    "fallback_summary": ".commit_summary",
    "initialize_vault": ".files",
    "load_persona": ".files",
    "open_vault": ".files",
    "publish_export": ".export",
    "render": ".export",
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
