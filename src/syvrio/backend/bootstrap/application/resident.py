"""常驻后端的本地操作用例：编排实现居于此处，api.local 只做协议适配。

仅供本地 CLI 和 MCP 显式调用的操作，公开的网页 API 无权访问。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict
from threading import RLock

from pydantic import Base64Bytes, BaseModel, ConfigDict, TypeAdapter

from syvrio.backend.bootstrap.commands.reflection import DreamCommandHandler
from syvrio.backend.modules.memory import (
    ImportDocument,
    MemoryCorrection,
    MemoryDraft,
    MemoryUseCases,
)
from syvrio.backend.modules.search import (
    SEARCH_CONTEXT_DESCRIPTION,
    SEARCH_DESCRIPTION,
    SEARCH_ENGINE_DESCRIPTION,
    SEARCH_PROVIDERS_DESCRIPTION,
    SEARCH_QUOTA_GUIDANCE,
    SEARCH_STRATEGY_DESCRIPTION,
    SearchQuery,
    build_search_router,
    provider_selection_guidance,
    run_tool_search,
)
from syvrio.backend.modules.sessions import SessionGateway
from syvrio.backend.modules.vault import BackupService

from ...infra.config import WebShareConfig, credential_revision, update_config
from ...infra.system.hosts import normalize_domain
from ...shared.errors import ErrorMessage, UnknownOperationError


class UploadedImportDocument(BaseModel):
    """本地导入接口的单条上传记录（NDJSON 行）。"""

    model_config = ConfigDict(extra="forbid")
    name: str
    content: Base64Bytes = b""
    read_error: str = ""


class ResidentOperations:
    def __init__(
        self,
        *,
        memory: MemoryUseCases,
        memory_history: Callable[[str], list[dict]],
        read_profile: Callable[[], str],
        sessions: SessionGateway,
        reflection: DreamCommandHandler,
        settings_lock: RLock,
        backup: BackupService | None = None,
    ) -> None:
        self.service = memory.service
        self.memory = memory
        self.memory_history = memory_history
        self.read_profile = read_profile
        self.sessions = sessions
        self.reflection = reflection
        self.backup = backup or BackupService(memory.service.config, memory.service.paths)
        self.settings_lock = settings_lock
        self.search_router = None
        self._router_signature = None
        self._router_lock = RLock()

    def dispatch(self, name: str, data: dict):
        service = self.service
        if name == "correct":
            data = {**data, "draft": MemoryCorrection.model_validate(data.get("draft"))}
        elif name in {"memorize", "transition"}:
            data = {**data, "draft": MemoryDraft.model_validate(data.get("draft"))}
        operations = {
            "web_share": self.web_share,
            "memorize": service.memorize,
            "verify_attachments": self.sessions.verify_attachments,
            "mcp_capabilities": self.mcp_capabilities,
            "recall": service.recall,
            "read_topic": service.read_topic,
            "deprecate": service.deprecate,
            "correct": service.correct,
            "memory_history": self.memory_history,
            "read_memory_source": service.read_memory_source,
            "transition": service.transition,
            "topics": service.topics,
            "pending": service.pending,
            "approve": service.approve,
            "mcp_approve": lambda item_id: (
                service.approve(item_id).as_recall().model_dump(exclude_none=True)
            ),
            "reject": service.reject,
            "status": service.status,
            "inferences": service.list_inferences,
            "review_inference": service.review_inference,
            "profile": self.read_profile,
            "sessions": self.sessions.list,
            "inference_review": self.memory.load_inference_review,
            "dream": lambda action="run": self.reflection.command(action),
            "backup": lambda: asdict(self.backup.run("manual")),
            "backup_status": self.backup.status,
            "search": self.search,
            "tool_search": self.tool_search,
        }
        if name not in operations:
            raise UnknownOperationError(ErrorMessage.UNKNOWN_BACKEND_OPERATION)
        return operations[name](**data)

    def web_share(self, domain: str, github_id: str | None, save: bool = False) -> dict:
        with self.settings_lock:
            cfg = self.service.config
            try:
                host = normalize_domain(domain or cfg.web_share.domain)
            except ValueError as exc:
                raise ValueError(
                    ErrorMessage.USE_DOMAIN_TO_PROVIDE_THE_FULL_NGROK_HOSTNAME_FOR_EXAMPLE
                ) from exc
            account = cfg.web_share.github_user_id if github_id is None else github_id
            if not re.fullmatch(r"[1-9][0-9]{0,19}", account):
                raise ValueError(
                    ErrorMessage.USE_GITHUB_ID_TO_PROVIDE_THE_NUMERIC_GITHUB_ACCOUNT_ALLOWED
                )
            share = WebShareConfig(domain=host, github_user_id=account)
            if save and cfg.web_share != share:
                update_config(self.service.config_path, cfg, web_share=share)
            return asdict(share)

    def import_documents(self, upload, apply: bool):
        def documents():
            upload.seek(0)
            for line in upload:
                data = UploadedImportDocument.model_validate_json(line)
                yield ImportDocument(data.name, data.content, data.read_error)

        # 在开始任何写入前验证上传的每条记录；遍历二次以免一次性载入整个目录。
        count = sum(1 for _ in documents())
        return self.memory.import_documents(documents(), apply, total_files=count)

    def mcp_capabilities(self) -> dict:
        enabled = self.service.config.search.enabled
        providers = []
        if enabled:
            router = self._router()
            providers = [name for name in router.order if name in router.registry]
        return {
            "search": enabled,
            "max_results": self.service.config.search.max_results,
            "search_providers": providers,
            "search_description": "\n".join(
                (
                    SEARCH_DESCRIPTION + SEARCH_QUOTA_GUIDANCE,
                    f"providers：{SEARCH_PROVIDERS_DESCRIPTION}{provider_selection_guidance(providers)}",
                    f"strategy：{SEARCH_STRATEGY_DESCRIPTION}",
                    f"search_engine：{SEARCH_ENGINE_DESCRIPTION}",
                    f"context：{SEARCH_CONTEXT_DESCRIPTION}",
                )
            )
            if enabled
            else "",
        }

    def _router(self):
        config = self.service.config
        if not config.search.enabled:
            raise ValueError(ErrorMessage.SEARCH_IS_DISABLED)
        # 路由或凭据变化后重建：常驻进程里的本地 CLI 与 MCP 调用无需重启即可用上新路由。
        signature = (
            tuple(config.search.providers),
            config.search.transport,
            credential_revision(),
        )
        with self._router_lock:
            if self.search_router is None or self._router_signature != signature:
                self.search_router = build_search_router(config.search, self.service.paths)
                self._router_signature = signature
        return self.search_router

    def search(self, query: dict):
        return self._router().search(TypeAdapter(SearchQuery).validate_python(query)).to_payload()

    def tool_search(self, **arguments):
        return run_tool_search(self._router(), self.service.config.search, arguments)
