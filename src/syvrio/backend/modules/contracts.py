"""业务层向入口层（entries）暴露的公共错误、契约与端点连接门面。

保持 entries 只依赖相邻下层 modules，不再直接跨越到 infra。
"""

from __future__ import annotations

from syvrio.backend.infra.base.errors import (
    ErrorCode,
    ErrorMessage,
    SyvrioError,
    UnknownOperationError,
)
from syvrio.backend.infra.base.http_contracts import (
    HISTORY_ITEM_LIMIT,
    APIError,
    view_key,
)
from syvrio.backend.infra.base.time import format_local_timestamp
from syvrio.backend.infra.config import (
    MIN_CONTEXT_WINDOW,
    ConfigError,
    ConfigWriteError,
    WebShareConfig,
    credential_revision,
)
from syvrio.backend.infra.jobs import ResidentActivity
from syvrio.backend.infra.llm import ChatModelError
from syvrio.backend.infra.llm.models import ModelOption, ModelType
from syvrio.backend.infra.observability.diagnostics import record_event
from syvrio.backend.infra.persistence.attachment_policy import ATTACHMENT_POLICY, AttachmentPolicy
from syvrio.backend.infra.persistence.attachments import AttachmentBatch
from syvrio.backend.infra.persistence.documents import MAX_DOCUMENT_BYTES, SUPPORTED_SUFFIXES
from syvrio.backend.infra.persistence.errors import (
    ConversationError,
    SessionDeletionChanged,
    SessionProtectedError,
)
from syvrio.backend.infra.persistence.llm_usage import summarize_llm_usage
from syvrio.backend.infra.security.secrets import redact_secrets
from syvrio.backend.infra.system.endpoint import client_paths, connect
from syvrio.backend.infra.system.lease import BackendLease, discover

__all__ = [
    "APIError",
    "ATTACHMENT_POLICY",
    "AttachmentBatch",
    "AttachmentPolicy",
    "BackendLease",
    "ChatModelError",
    "ConfigError",
    "ConfigWriteError",
    "ConversationError",
    "ErrorCode",
    "ErrorMessage",
    "HISTORY_ITEM_LIMIT",
    "MAX_DOCUMENT_BYTES",
    "MIN_CONTEXT_WINDOW",
    "ModelOption",
    "ModelType",
    "ResidentActivity",
    "SUPPORTED_SUFFIXES",
    "SessionDeletionChanged",
    "SessionProtectedError",
    "SyvrioError",
    "UnknownOperationError",
    "WebShareConfig",
    "client_paths",
    "connect",
    "credential_revision",
    "discover",
    "format_local_timestamp",
    "record_event",
    "redact_secrets",
    "summarize_llm_usage",
    "view_key",
]
