"""Application Layer 组合入口：只协调核心服务，不包含界面逻辑。"""

from __future__ import annotations

from threading import RLock

from syvrio.backend.bootstrap.commands.reflection import DreamCommandHandler
from syvrio.backend.modules.agent import AgentRuntime
from syvrio.backend.modules.memory import MemoryService, MemoryUseCases
from syvrio.backend.modules.search import warm_search_daemon
from syvrio.backend.modules.vault import GitSyncService

from ...infra.config.settings import SettingsManager
from ..conversation.conversation import ConversationUseCases
from ..conversation.turns import TurnRegistry


class ApplicationService:
    def __init__(
        self,
        runtime: AgentRuntime,
        service: MemoryService,
        background=None,
        *,
        git: GitSyncService,
        registry: TurnRegistry | None = None,
        settings_lock: RLock | None = None,
    ) -> None:
        self.conversation = ConversationUseCases(
            runtime,
            runtime.sessions,
            registry=registry,
            settings_lock=settings_lock,
            background_job=background.session_job if background else None,
        )
        self.memory = MemoryUseCases(service)
        self.settings = SettingsManager(service.config, runtime, config_path=service.config_path)
        self.reflection = DreamCommandHandler(background)
        self.git = git
        self.config = service.config

    # ---------- 生命周期 ----------

    def warm_search(self) -> str | None:
        return warm_search_daemon(self.config.search, self.config.fetch)

    def close(self, distill: bool = True) -> dict:
        return self.conversation.runtime.close(distill=distill)

    @property
    def pending_count(self) -> int:
        return self.memory.pending_count()
