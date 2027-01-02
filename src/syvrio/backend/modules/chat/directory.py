"""将客户端视图关联到各已打开会话中唯一运行的对话。"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import RLock
from typing import Any

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.modules.sessions import Session

from ...infra.persistence.attachments import AttachmentBatch
from ...infra.persistence.errors import ConversationError, SessionProtectedError
from .protocols import ConversationOwner
from .turns import ConversationTurn

VIEW_IDLE_TTL_SECONDS = 1800.0
_DEFAULT_VIEW_IDLE_TTL = VIEW_IDLE_TTL_SECONDS


class ConversationDirectory[C: ConversationOwner]:
    idle_ttl: float = _DEFAULT_VIEW_IDLE_TTL

    def __init__(self, owner: C, create: Callable[[], C], *, idle_ttl: float | None = None) -> None:
        self.owner = owner
        self._create = create
        self._lock = RLock()
        if idle_ttl is None:
            configured = getattr(type(self), "idle_ttl", _DEFAULT_VIEW_IDLE_TTL)
            idle_ttl = VIEW_IDLE_TTL_SECONDS if configured == _DEFAULT_VIEW_IDLE_TTL else configured
        self.idle_ttl = float(idle_ttl)
        self._views: dict[str, C] = {}
        self._view_last_seen: dict[str, float] = {}
        self._archived: dict[str, str] = {}
        self._pending_queues: dict[str, list[str]] = {}
        self._channels = (owner,)
        self._submitting: Counter[C] = Counter()
        self._first_view = True
        self._closed = False
        owner.conversation.scheduling.on_idle = lambda: self._retire(owner)

    def load_persisted_queues(self) -> int:
        """启动时读取各会话持久化队列并由目录托管，避免孤立挂在未绑定的根通道上。"""
        persisted = self.owner.conversation.read_persisted_queues()
        with self._lock:
            self._pending_queues.clear()
            total = 0
            for sid, lines in persisted.items():
                bound = self._bound(sid)
                if bound is not None:
                    total += bound.conversation.restore_session_queue(sid, lines)
                elif lines:
                    self._pending_queues[sid] = list(lines)
                    total += len(lines)
            return total

    def snapshot_pending_queues(self) -> dict[str, list[str]]:
        """返回尚未打开加载的待恢复队列快照，供停机时与活跃通道合并持久化。"""
        with self._lock:
            return {sid: list(lines) for sid, lines in self._pending_queues.items() if lines}

    def _attach_persisted_queue(self, channel: C, session_id: str) -> None:
        lines = self._pending_queues.pop(session_id, None)
        if lines:
            channel.conversation.restore_session_queue(session_id, lines)

    def clear_pending_queue(self, session_id: str) -> None:
        """移除指定会话在目录内存和磁盘中的排队记录。"""
        with self._lock:
            self._pending_queues.pop(session_id, None)
        self.owner.conversation.clear_persisted_queue(session_id)

    def close(self) -> tuple[C, ...]:
        with self._lock:
            self._closed = True
            return self._channels

    def _require_open(self) -> None:
        if self._closed:
            raise ConversationError(
                ErrorCode.SHUTTING_DOWN, ErrorMessage.THE_SERVICE_IS_SHUTTING_DOWN
            )

    def session_busy(self, session_id: str) -> bool:
        # 后台调用方已持有 Vault 锁，使用不可变的通道快照，避免反向获取导航锁。
        return any(
            channel.conversation.scheduling.session_busy(session_id) for channel in self._channels
        )

    @property
    def busy(self) -> bool:
        return any(channel.conversation.scheduling.activity()[0] for channel in self._channels)

    def live_session(self, session_id: str) -> Session | None:
        channel = self._bound(session_id)
        return channel.conversation.runtime.session if channel is not None else None

    def _bound(self, session_id: str) -> C | None:
        return next(
            (item for item in self._channels if item.conversation.current_id == session_id), None
        )

    def _fresh(self) -> C:
        for channel in self._channels:
            self._retire(channel)
        for channel in self._channels:
            if (
                channel not in self._submitting
                and channel not in self._views.values()
                and channel.conversation.current_id is None
                and not channel.conversation.scheduling.activity()[0]
            ):
                return channel
        channel = self._create()
        channel.conversation.scheduling.on_idle = lambda: self._retire(channel)
        self._channels = (*self._channels, channel)
        return channel

    def _touch_view(self, view: str, now: float | None = None) -> None:
        self._view_last_seen[view] = time.monotonic() if now is None else now

    def _prune_idle_views(self, *, keep: str | None = None) -> None:
        if self.idle_ttl is None:
            return
        now = time.monotonic()
        ttl = max(0.0, self.idle_ttl)
        for view in list(self._views):
            if view == keep:
                continue
            seen = self._view_last_seen.get(view)
            if seen is None:
                self._view_last_seen[view] = now
                continue
            if now - seen < ttl:
                continue
            channel = self._views.get(view)
            if channel is None:
                self._view_last_seen.pop(view, None)
                continue
            if self._submitting.get(channel, 0) > 0:
                continue
            if channel.conversation.scheduling.activity()[0]:
                continue
            self._archived.pop(view, None)
            self._view_last_seen.pop(view, None)
            self._views.pop(view, None)
            self._retire(channel)

    def channel(self, view: str) -> C:
        with self._lock:
            self._require_open()
            self._prune_idle_views(keep=view)
            if view not in self._views:
                self._views[view] = self.owner if self._first_view else self._fresh()
                self._first_view = False
            self._touch_view(view)
            return self._views[view]

    @contextmanager
    def _submission(self, view: str) -> Iterator[C]:
        # 回执落盘时保留通道；视图可以切走，但旧通道不能被复用。
        with self._lock:
            channel = self.channel(view)
            self._touch_view(view)
            self._submitting[channel] += 1
        try:
            yield channel
        finally:
            with self._lock:
                self._submitting[channel] -= 1
                if not self._submitting[channel]:
                    del self._submitting[channel]
                    self._retire(channel)

    def submit(
        self,
        view: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
    ) -> tuple[C, ConversationTurn]:
        with self._submission(view) as channel:
            turn = channel.conversation.scheduling.submit(message, session_id, attachments)
            with self._lock:
                if self._views.get(view) is channel:
                    self._archived.pop(view, None)
            return channel, turn

    def submit_once(
        self,
        view: str,
        submission_id: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
    ) -> dict:
        with self._submission(view) as channel:
            receipt = channel.conversation.scheduling.submit_once(
                submission_id, message, session_id, attachments
            )
            with self._lock:
                if self._views.get(view) is not channel:
                    return receipt
                sid = receipt["session_id"]
                if channel.conversation.current_id is None:
                    self.select(view, sid)
                elif channel.conversation.current_id != sid:
                    raise ConversationError(
                        ErrorCode.SESSION_MISMATCH,
                        ErrorMessage.REOPEN_THE_ORIGINAL_CONVERSATION_TO_RECOVER_THIS_MESSAGE,
                    )
                self._archived.pop(view, None)
            return receipt

    def submit_batch_once(
        self,
        view: str,
        items: list[tuple[str, str, AttachmentBatch | None]],
        session_id: str | None,
    ) -> dict[str, Any]:
        with self._submission(view) as channel:
            result = channel.conversation.scheduling.submit_batch_once(items, session_id)
            with self._lock:
                if self._views.get(view) is not channel:
                    return result
                sid = result.get("session_id")
                if sid is not None:
                    if channel.conversation.current_id is None:
                        self.select(view, sid)
                    elif channel.conversation.current_id != sid:
                        raise ConversationError(
                            ErrorCode.SESSION_MISMATCH,
                            ErrorMessage.REOPEN_THE_ORIGINAL_CONVERSATION_TO_RECOVER_THIS_MESSAGE,
                        )
                self._archived.pop(view, None)
            return result

    def _navigation_channel(self, view: str, previous: C) -> C:
        # 即使最后一个读取端离开，活动回合或暂停的队列仍持有该对话。
        if (
            previous in self._submitting
            or previous.conversation.scheduling.activity()[0]
            or any(key != view and owner is previous for key, owner in self._views.items())
        ):
            return self._fresh()
        return previous

    def new[T](self, view: str, action: Callable[[C], T], session_id: str | None = None) -> T:
        with self._lock:
            previous = self.channel(view)
            previous.conversation.scheduling.check_session(session_id)
            channel = self._navigation_channel(view, previous)
            result = action(channel)
            self._views[view] = channel
            self._touch_view(view)
            self._archived.pop(view, None)
            self._retire(previous)
            return result

    def select(self, view: str, session_id: str) -> C:
        with self._lock:
            previous = self.channel(view)
            channel = self._bound(session_id)
            if channel is None:
                channel = self._navigation_channel(view, previous)
                channel.conversation.browse(session_id)
            self._attach_persisted_queue(channel, session_id)
            self._views[view] = channel
            self._touch_view(view)
            self._archived.pop(view, None)
            self._retire(previous)
            return channel

    def rename(self, view: str, session_id: str, title: str) -> None:
        with self._lock:
            self._require_open()
            self._touch_view(view)
            conversation = (self._bound(session_id) or self.channel(view)).conversation
            with conversation.scheduling.operation("rename", require_idle=False):
                if not conversation.session_exists(session_id):
                    raise ConversationError(
                        ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND
                    )
                conversation.rename_session(session_id, title)

    def set_archived(self, session_id: str, archived: bool) -> None:
        with self._lock:
            self._require_open()
            bound = self._bound(session_id)
            if bound in self._submitting:
                raise ConversationError(ErrorCode.BUSY, ErrorMessage.A_MESSAGE_IS_BEING_SUBMITTED)
            if archived and self._pending_queues.get(session_id):
                raise SessionProtectedError(ErrorMessage.THIS_SESSION_STILL_HAS_QUEUED_MESSAGES)
            (bound or self.owner).conversation.set_archived(session_id, archived)
            if archived:
                self._pending_queues.pop(session_id, None)
            if bound is not None and archived:
                for key in [key for key, channel in self._views.items() if channel is bound]:
                    self._archived[key] = session_id
                    del self._views[key]
                    self._view_last_seen.pop(key, None)
                self._retire(bound)

    @contextmanager
    def session_operation(
        self, session_id: str, name: str, *, require_idle: bool = True
    ) -> Iterator[C | None]:
        """锁定目标会话所属通道（未打开时以目录锁阻止并发绑定）执行会话级操作。"""
        with self._lock:
            self._require_open()
            if self.session_busy(session_id):
                raise ConversationError(
                    ErrorCode.BUSY,
                    ErrorMessage.A_REPLY_IS_BEING_GENERATED_STOP_IT_OR_WAIT,
                )
            bound = self._bound(session_id)
            if bound is None:
                yield None
                return
            with bound.conversation.scheduling.operation(name, require_idle=require_idle):
                yield bound

    def set_pinned(self, session_id: str, pinned: bool) -> str:
        with self._lock:
            self._require_open()
            return (self._bound(session_id) or self.owner).conversation.set_pinned(
                session_id, pinned
            )

    def queue_state(self, view: str) -> dict:
        channel = self.channel(view)
        while True:
            # 读取通道状态可能等待该会话的操作，期间其他视图仍可导航和读取。
            queue = channel.conversation.scheduling.queue_state()
            with self._lock:
                current = self._views.get(view)
                if current is not None and current is not channel:
                    channel = current
                    continue
                queue["replying_session_ids"] = [
                    sid
                    for item in self._channels
                    if (sid := item.conversation.ask_in_flight) is not None
                ]
                self._touch_view(view)
                if view in self._archived and queue["session_id"] is None:
                    queue["archived_session_id"] = self._archived[view]
                return queue

    def disconnect(self, view: str) -> None:
        with self._lock:
            self._archived.pop(view, None)
            self._view_last_seen.pop(view, None)
            channel = self._views.pop(view, None)
            if channel is not None:
                self._retire(channel)

    def _retire(self, channel: C) -> None:
        with self._lock:
            if (
                self._closed
                or channel in self._submitting
                or channel in self._views.values()
                or channel.conversation.scheduling.activity()[0]
            ):
                return
            if channel.conversation.current_id:
                try:
                    channel.conversation.navigate(None)
                except ConversationError as exc:
                    if exc.code in {ErrorCode.BUSY, ErrorCode.SHUTTING_DOWN}:
                        return
                    raise
            if channel is not self.owner:
                self._channels = tuple(item for item in self._channels if item is not channel)
                channel.conversation.scheduling.on_idle = None
