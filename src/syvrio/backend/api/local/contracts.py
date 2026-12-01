"""本地客户端和 MCP 共用的序列化模型，领域校验只有一份定义。"""

from __future__ import annotations

from ...domain.memory.models import (
    Entry,
    Inference,
    MemoryContext,
    MemoryCorrection,
    MemoryDraft,
    PendingItem,
    RecallEntry,
)
from ...infrastructure.config import WebShareConfig as WebShareConfig
from ...infrastructure.persistence.attachment_policy import AttachmentPolicy
from ...infrastructure.persistence.documents import SUPPORTED_SUFFIXES
from ...infrastructure.persistence.paths import SESSION_ID_RE
from ...infrastructure.vault.sync import SyncResult
from ...updates.contracts import ProgressCallback, UpdateProgress
from ...utils.command_catalog import (
    SLASH_COMMANDS,
    SLASH_SUBCOMMANDS,
    parse_command,
    slash_matches,
)

__all__ = [
    "SLASH_COMMANDS",
    "SLASH_SUBCOMMANDS",
    "parse_command",
    "slash_matches",
    "SUPPORTED_SUFFIXES",
    "AttachmentPolicy",
    "SESSION_ID_RE",
    "ProgressCallback",
    "UpdateProgress",
    "Entry",
    "Inference",
    "MemoryContext",
    "MemoryCorrection",
    "MemoryDraft",
    "PendingItem",
    "RecallEntry",
    "SyncResult",
]
