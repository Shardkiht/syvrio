"""组装各常驻对话，管理持有 Vault 的进程所拥有的资源。"""

from __future__ import annotations

import threading
from pathlib import Path

from syvrio.backend.bootstrap.assembly.composition import ApplicationService
from syvrio.backend.bootstrap.assembly.resident import ResidentOperations
from syvrio.backend.bootstrap.commands.commands import CommandDispatcher
from syvrio.backend.bootstrap.conversation.channels import ConversationDirectory
from syvrio.backend.bootstrap.conversation.conversation import ConversationUseCases
from syvrio.backend.modules.agent import AgentRuntime
from syvrio.backend.modules.jobs import GitScheduler
from syvrio.backend.modules.memory import BackgroundMemory, MemoryService, get_service
from syvrio.backend.modules.sessions.repo.store import SessionStore
from syvrio.backend.modules.updates import ResidentActivity
from syvrio.backend.modules.vault import GitSyncService, open_vault

from ...infra.llm import LiteLLMChatModel
from ...infra.observability.diagnostics import record_event
from ...infra.persistence.database import keep_wal_open
from ...infra.persistence.errors import ConversationError
from ...infra.persistence.locking import LockTimeout
from ...infra.system.lease import BackendLease
from ...shared.errors import ErrorCode, ErrorMessage
from ..lifecycle.maintenance import prepare_vault_runtime


class ResidentChannel:
    def __init__(
        self,
        config_path: Path | None = None,
        service: MemoryService | None = None,
        *,
        parent: ResidentChannel | None = None,
    ) -> None:
        self._parent = parent
        self._service = parent._service if parent else service or get_service(config_path)
        self.git = (
            parent.git if parent else GitSyncService(self._service.config, self._service.paths)
        )
        self._sessions = parent._sessions if parent else SessionStore(self._service.paths)
        settings_lock = parent.scheduling.settings_lock if parent else threading.RLock()
        with settings_lock:
            model = (
                parent._runtime.model
                if parent and parent._runtime.model_config is self._service.config.llm
                else LiteLLMChatModel(self._service.config.llm)
            )
            self._runtime = AgentRuntime(self._service, model, self._sessions)
        self._runtime.start()
        self._runtime.allow_local_paths = False
        self.activity = parent.activity if parent else ResidentActivity()
        self._background = (
            parent._background
            if parent
            else BackgroundMemory(self._service, sessions=self._sessions, work=self.activity.work)
        )
        self._runtime.on_distillation = self._background.request_distillation
        self._runtime.on_title_needed = self._background.request_title
        self._app_service = ApplicationService(
            self._runtime,
            self._service,
            self._background,
            git=self.git,
            registry=parent.scheduling.registry if parent else None,
            settings_lock=settings_lock,
        )
        self._conversation = self._app_service.conversation
        self.scheduling = self._conversation.scheduling
        if parent is None:
            self.directory = ConversationDirectory(self, lambda: type(self)(parent=self))
            self._background.busy = self.directory.session_busy
            self._background.live_session = self.directory.live_session
        else:
            self.directory = parent.directory
        self._git_scheduler = (
            parent._git_scheduler
            if parent
            else GitScheduler(self._app_service.git, self.activity.work)
        )
        self._commands = CommandDispatcher(self._app_service)
        self._client_lock = BackendLease(self._service.paths)
        self._started = False
        self._wal_connection = None
        self._search_warmup: threading.Thread | None = None

    @property
    def conversation(self) -> ConversationUseCases:
        return self._conversation

    def local_operations(self) -> tuple[ResidentOperations, MemoryService]:
        return ResidentOperations(
            memory=self._app_service.memory,
            memory_history=self._service.store.version_history,
            read_profile=self._service.profile.read_text,
            sessions=self._sessions,
            reflection=self._app_service.reflection,
            git=self.git,
            settings_lock=self.scheduling.settings_lock,
        ), self._service

    # 生命周期

    def startup(self, ownership: BackendLease | None = None) -> None:
        try:
            if ownership is None:
                self._client_lock.acquire(timeout=0)
            else:
                self._client_lock = ownership
        except (LockTimeout, OSError) as exc:
            raise ConversationError(
                ErrorCode.CLIENT_BUSY,
                ErrorMessage.A_RESIDENT_SYVRIO_BACKEND_ALREADY_OWNS_THIS_VAULT,
            ) from exc
        try:
            prepare_vault_runtime(self._service.paths)
            self._wal_connection = keep_wal_open(self._service.paths)
            self._sessions.recover_deletions()
            open_vault(self.git, self._service.initialize_files)
            try:
                self.git.commit_pending_changes()
            except Exception as exc:
                record_event("backend.startup_hook_failed", exc)
            self._background.start()
            self._git_scheduler.start()
            self._started = True
        except BaseException:
            self._background.stop()
            if self._wal_connection is not None:
                self._wal_connection.close()
                self._wal_connection = None
            if ownership is None:
                self._client_lock.release()
            raise
        self._search_warmup = threading.Thread(
            target=self._warm_search, name="syvrio-search-warmup", daemon=True
        )
        try:
            self._search_warmup.start()
        except RuntimeError as exc:
            record_event("backend.startup_hook_failed", exc)

    def _warm_search(self) -> None:
        try:
            with self.activity.work() as admitted:
                if admitted:
                    self._app_service.warm_search()
        except Exception as exc:
            record_event("backend.startup_hook_failed", exc)

    def warm_search_later(self) -> None:
        """路由变更后让本地 daemon 在后台探活或启动，不阻塞设置保存。"""
        try:
            threading.Thread(
                target=self._warm_search, name="syvrio-search-warmup", daemon=True
            ).start()
        except RuntimeError as exc:
            record_event("backend.startup_hook_failed", exc)

    def shutdown(self) -> None:
        if self._parent is None:
            for channel in self.directory.close():
                if channel is not self:
                    channel.shutdown()
        if not self.scheduling.shutdown():
            return
        # 在所有写入方停止后才释放客户端锁。关闭时登记剩余工作，
        # 供下次启动处理，避免在关闭过程中再次调用模型。
        with self.scheduling.command_lock:
            try:
                self._runtime.close(distill=False)
            except Exception as exc:
                record_event("web.shutdown_distill_failed", exc)
            finally:
                if self._started:
                    self._git_scheduler.stop()
                    self._background.stop()
                    if self._search_warmup is not None and self._search_warmup.is_alive():
                        self._search_warmup.join()
                    self._wal_connection.close()
                    self._wal_connection = None
                    self._client_lock.release()
                    self._started = False
