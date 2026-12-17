"""Vault 初始化入口。"""

from __future__ import annotations

from collections.abc import Callable

from ...shared.paths import SyvrioPaths
from .repo.soul import (
    DEFAULT_PERSONA,
    SOUL_MAX_TOKENS,
    ensure_soul_initialized,
    is_vault_initialized,
    load_persona,
    read_soul_document,
    save_soul_document,
)

__all__ = [
    "DEFAULT_PERSONA",
    "SOUL_MAX_TOKENS",
    "initialize_vault",
    "is_vault_initialized",
    "load_persona",
    "open_vault",
    "read_soul_document",
    "save_soul_document",
]


def initialize_vault(paths: SyvrioPaths, initialize_memory: Callable[[], None]) -> dict:
    """初始化 Vault 主库与默认人设。"""
    initialize_memory()
    ensure_soul_initialized(paths, seed_default=True)
    return {"vault": str(paths.vault_dir)}


def open_vault(paths: SyvrioPaths, initialize_memory: Callable[[], None]) -> None:
    initialize_vault(paths, initialize_memory)
