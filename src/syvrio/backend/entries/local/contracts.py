"""本地客户端和 MCP 共用的序列化模型，领域校验只有一份定义。"""

from __future__ import annotations

from pydantic import Base64Bytes, BaseModel, ConfigDict

from syvrio.backend.entries.commands.catalog import (
    SLASH_COMMANDS,
    SLASH_SUBCOMMANDS,
    parse_command,
    slash_matches,
)
from syvrio.backend.modules.contracts import (
    SUPPORTED_SUFFIXES,
    AttachmentPolicy,
    ErrorMessage,
    SyvrioError,
    WebShareConfig,
    record_event,
)
from syvrio.backend.modules.memory import (
    Entry,
    Inference,
    MemoryContext,
    MemoryCorrection,
    MemoryDraft,
    PendingItem,
    RecallEntry,
)
from syvrio.backend.modules.sessions import SESSION_ID_RE
from syvrio.backend.modules.system import (
    DEFAULT_NGROK_ROUTE,
    DEFAULT_NGROK_ROUTE_KEY,
    NGROK_ROUTE_CANDIDATES,
    NGROK_ROUTE_URLS,
    NGROK_TUNNEL_CATALOG_URL,
    ProgressCallback,
    UpdateProgress,
    current_route_candidates,
    current_route_urls,
    effective_ms,
    normalize_route_key,
    probe_candidates,
    probe_public_health,
    refresh_route_candidates,
    route_key_for_url,
    route_url_for_key,
    score_candidate,
    update_web_share_route,
)


class UploadedImportDocument(BaseModel):
    """本地导入接口的单条上传记录（NDJSON 行）。"""

    model_config = ConfigDict(extra="forbid")
    name: str
    content: Base64Bytes = b""
    read_error: str = ""


__all__ = [
    "SLASH_COMMANDS",
    "SLASH_SUBCOMMANDS",
    "parse_command",
    "slash_matches",
    "SUPPORTED_SUFFIXES",
    "AttachmentPolicy",
    "SESSION_ID_RE",
    "DEFAULT_NGROK_ROUTE",
    "DEFAULT_NGROK_ROUTE_KEY",
    "NGROK_ROUTE_CANDIDATES",
    "NGROK_ROUTE_URLS",
    "NGROK_TUNNEL_CATALOG_URL",
    "ProgressCallback",
    "UpdateProgress",
    "UploadedImportDocument",
    "Entry",
    "ErrorMessage",
    "Inference",
    "MemoryContext",
    "MemoryCorrection",
    "MemoryDraft",
    "PendingItem",
    "RecallEntry",
    "SyvrioError",
    "WebShareConfig",
    "current_route_candidates",
    "current_route_urls",
    "effective_ms",
    "normalize_route_key",
    "probe_candidates",
    "probe_public_health",
    "record_event",
    "refresh_route_candidates",
    "route_key_for_url",
    "route_url_for_key",
    "score_candidate",
    "update_web_share_route",
]
