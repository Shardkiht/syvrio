"""本地客户端和 MCP 共用的序列化模型，领域校验只有一份定义。"""

from __future__ import annotations

from syvrio.backend.modules.memory import (
    Entry,
    Inference,
    MemoryContext,
    MemoryCorrection,
    MemoryDraft,
    PendingItem,
    RecallEntry,
)
from syvrio.backend.modules.updates import ProgressCallback, UpdateProgress
from syvrio.backend.modules.vault import SyncResult
from syvrio.backend.shared.command_catalog import (
    SLASH_COMMANDS,
    SLASH_SUBCOMMANDS,
    parse_command,
    slash_matches,
)

from ...infra.config import WebShareConfig as WebShareConfig
from ...infra.persistence.attachment_policy import AttachmentPolicy
from ...infra.persistence.documents import SUPPORTED_SUFFIXES
from ...infra.persistence.paths import SESSION_ID_RE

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
