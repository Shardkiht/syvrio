"""Application Layer 组合入口：只协调核心服务，不包含界面逻辑。"""

from __future__ import annotations

from threading import RLock

from syvrio.backend.bootstrap.commands.reflection import DreamCommandHandler
from syvrio.backend.modules.agent import AgentRuntime
from syvrio.backend.modules.memory import MemoryService, MemoryUseCases
from syvrio.backend.modules.search import (
    SearchSettingsService,
    official_quota_sources,
    quota_snapshots,
    warm_search_daemon,
)
from syvrio.backend.modules.vault import BackupService

from ...infra.llm.settings import SettingsManager
from ..conversation.conversation import ConversationUseCases
from ..conversation.turns import TurnRegistry


class ApplicationService:
    def __init__(
        self,
        runtime: AgentRuntime,
        service: MemoryService,
        background=None,
        *,
        backup: BackupService | None = None,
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
        # 与 SettingsManager 共用同一份 Config：保存后原位替换 search/fetch，
        # 进行中的回合沿用开始时的快照，新回合与新请求读到最新路由。
        # 额度快照是进程内单例：官方查询与响应头被动采集共用同一份缓存，这里只登记已核实的官方接口。
        quotas = quota_snapshots()
        for source in official_quota_sources():
            quotas.register(source)
        self.search_settings = SearchSettingsService(
            service.config, service.paths, config_path=service.config_path, quotas=quotas
        )
        self.reflection = DreamCommandHandler(background)
        self.backup = backup or BackupService(service.config, service.paths)
        self.config = service.config

    # ---------- 生命周期 ----------

    def warm_search(self) -> str | None:
        return warm_search_daemon(self.config.search, self.config.fetch)

    def close(self, distill: bool = True) -> dict:
        return self.conversation.runtime.close(distill=distill)

    @property
    def pending_count(self) -> int:
        return self.memory.pending_count()
