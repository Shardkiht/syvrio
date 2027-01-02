"""进程装配根与常驻通道宿主：集中创建顶层对象、完成依赖注入并管理其生命周期。

装配只做 new、接线、共享与启停顺序；具体实现留在各模块与 infra。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from syvrio.backend.composition.service import ApplicationService
from syvrio.backend.entries.commands.dispatcher import CommandDispatcher
from syvrio.backend.entries.local.dispatcher import ResidentOperations
from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.infra.jobs import ResidentActivity
from syvrio.backend.infra.llm import LiteLLMChatModel
from syvrio.backend.infra.observability.diagnostics import record_event
from syvrio.backend.infra.persistence.database import keep_wal_open
from syvrio.backend.infra.persistence.errors import ConversationError
from syvrio.backend.infra.persistence.locking import LockTimeout
from syvrio.backend.infra.system.lease import BackendLease
from syvrio.backend.modules.chat import AgentRuntime, ConversationDirectory, ConversationUseCases
from syvrio.backend.modules.memory import BackgroundMemory, MemoryService, get_service
from syvrio.backend.modules.sessions.repo.store import SessionStore
from syvrio.backend.modules.system import (
    BackupScheduler,
    BackupService,
    open_vault,
    prepare_vault_runtime,
)

__all__ = ["ResidentChannel", "ResidentParts", "bind_resident_root", "build_resident_parts"]


class ResidentChannel:
    """常驻通道：持有装配出的顶层对象，负责启停顺序与共享状态。"""

    warmup_join_timeout: float = 5.0
    background_stop_timeout: float = 10.0

    def __init__(
        self,
        config_path: Path | None = None,
        service: MemoryService | None = None,
        *,
        parent: ResidentChannel | None = None,
        bind_root: bool = True,
    ) -> None:
        parts = build_resident_parts(config_path=config_path, service=service, parent=parent)
        self._parent = parts.parent
        self._owner: Any = self
        self._service = parts.service
        self.backup = parts.backup
        self._sessions = parts.sessions
        self._runtime = parts.runtime
        self.activity = parts.activity
        self._background = parts.background
        self._app_service = parts.app_service
        self._conversation = parts.conversation
        self.scheduling = parts.scheduling
        self.directory = parts.directory
        self._backup_scheduler = parts.backup_scheduler
        self._commands = parts.commands
        self._client_lock = parts.client_lock
        self._started = False
        self._wal_connection = None
        self._search_warmup: threading.Thread | None = None
        if parent is None and bind_root:
            bind_resident_root(self)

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
            backup=self.backup,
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
            open_vault(self._service.paths, self._service.initialize_files)
            try:
                if self.directory is not None:
                    self.directory.load_persisted_queues()
                else:
                    self._conversation.restore_queue()
            except Exception as exc:
                record_event("backend.startup_hook_failed", exc)
            self.backup.ensure_schedule_initialized()
            self._background.start()
            self._backup_scheduler.start()
            self._started = True
        except BaseException:
            self._backup_scheduler.stop()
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

    def shutdown(self, *, persist_queue: bool = True) -> None:
        channels: tuple[Any, ...] = ()
        aggregate = self._parent is None and hasattr(self.directory, "snapshot_pending_queues")
        if self._parent is None:
            channels = tuple(self.directory.close())
            for channel in channels:
                if channel is not self and channel is not self._owner:
                    if aggregate:
                        channel.shutdown(persist_queue=False)
                    else:
                        channel.shutdown()
        if aggregate:
            if not self.scheduling.shutdown(persist=False):
                return
            merged = self.directory.snapshot_pending_queues()
            seen: set[int] = set()
            for channel in (*channels, self):
                scheduler = getattr(channel, "scheduling", None)
                if scheduler is None or id(scheduler) in seen:
                    continue
                seen.add(id(scheduler))
                for sid, line in scheduler.shutdown_remaining():
                    merged.setdefault(sid, []).append(line)
            self._conversation.preserve_queues(merged)
        elif persist_queue:
            if not self.scheduling.shutdown():
                return
        elif not self.scheduling.shutdown(persist=False):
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
                    self._backup_scheduler.stop()
                    self._background.stop(timeout=self.background_stop_timeout)
                    if self._search_warmup is not None and self._search_warmup.is_alive():
                        self._search_warmup.join(self.warmup_join_timeout)
                        if self._search_warmup.is_alive():
                            logging.getLogger(__name__).warning(
                                "Search warmup thread did not stop within %.1fs during shutdown",
                                self.warmup_join_timeout,
                            )
                    self._wal_connection.close()
                    self._wal_connection = None
                    self._client_lock.release()
                    self._started = False


class ResidentParts:
    """一次顶层装配的产出；由 ResidentChannel.__init__ 原样接收。"""


def build_resident_parts(
    *,
    config_path: Path | None = None,
    service: MemoryService | None = None,
    parent: ResidentChannel | None = None,
) -> ResidentParts:
    """创建一组常驻通道所需的顶层对象并完成相互注入。"""
    parts = ResidentParts()
    parts.parent = parent
    parts.service = parent._service if parent else service or get_service(config_path)
    parts.backup = (
        parent.backup if parent else BackupService(parts.service.config, parts.service.paths)
    )
    parts.sessions = parent._sessions if parent else SessionStore(parts.service.paths)
    settings_lock = parent.scheduling.settings_lock if parent else threading.RLock()
    with settings_lock:
        model = (
            parent._runtime.model
            if parent and parent._runtime.model_config is parts.service.config.llm
            else LiteLLMChatModel(parts.service.config.llm)
        )
        parts.runtime = AgentRuntime(parts.service, model, parts.sessions)
    parts.runtime.start()
    parts.runtime.allow_local_paths = False
    parts.activity = parent.activity if parent else ResidentActivity()
    parts.background = (
        parent._background
        if parent
        else BackgroundMemory(parts.service, sessions=parts.sessions, work=parts.activity.work)
    )
    parts.runtime.on_distillation = parts.background.request_distillation
    parts.runtime.on_title_needed = parts.background.request_title
    parts.app_service = ApplicationService(
        parts.runtime,
        parts.service,
        parts.background,
        backup=parts.backup,
        registry=parent.scheduling.registry if parent else None,
        settings_lock=settings_lock,
    )
    parts.conversation = parts.app_service.conversation
    parts.scheduling = parts.conversation.scheduling
    parts.directory = parent.directory if parent else None
    parts.backup_scheduler = (
        parent._backup_scheduler if parent else BackupScheduler(parts.backup, parts.activity.work)
    )
    parts.commands = CommandDispatcher(parts.app_service)
    parts.client_lock = BackendLease(parts.service.paths)
    return parts


def bind_resident_root(
    channel: ResidentChannel,
    *,
    owner: Any = None,
    child_factory: Callable[[], Any] | None = None,
) -> None:
    """根通道需要自身实例才能建目录；子通道复用父通道的目录。"""
    root = channel if owner is None else owner
    channel._owner = root
    factory = child_factory or (lambda: type(channel)(parent=channel))
    directory = ConversationDirectory(root, factory)
    channel.directory = directory
    channel._background.busy = directory.session_busy
    channel._background.live_session = directory.live_session
