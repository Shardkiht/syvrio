"""Git 同步用例：只协调 GitSyncService，不处理界面状态。"""

from __future__ import annotations

from ..infrastructure.vault.sync import GitSyncService, SyncResult


class GitUseCases:
    def __init__(self, service: GitSyncService) -> None:
        self.service = service

    @property
    def running(self) -> bool:
        return self.service.running

    def due(self) -> bool:
        return self.service.due()

    def status(self) -> dict:
        return self.service.status()

    def sync(
        self,
        trigger: str,
        on_progress=None,
        *,
        wait_for_git: bool = False,
    ) -> SyncResult:
        return self.service.sync(trigger, on_progress, wait_for_git=wait_for_git)
