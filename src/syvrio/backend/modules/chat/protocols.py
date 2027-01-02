"""对话智能体 HTTP 路由所需的最小宿主协议，避免模块反向依赖 entries 层。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol

from ...infra.persistence.attachments import AttachmentBatch


class _TurnLike(Protocol):
    def receipt(self) -> dict[str, Any]: ...


class _TurnRegistryLike(Protocol):
    def get(self, turn_id: int, current_session_id: str | None) -> _TurnLike | None: ...


class _ConversationStateLike(Protocol):
    @property
    def current_id(self) -> str | None: ...


class _SchedulerLike(Protocol):
    registry: _TurnRegistryLike

    def replace(
        self,
        receipt_owner: str,
        replace_message_id: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
    ) -> _TurnLike: ...

    def retry(self, session_id: str, message_id: str) -> _TurnLike: ...

    def update_queued(self, turn_id: int, message: str) -> dict[str, Any]: ...

    def promote_queued(self, turn_id: int) -> None: ...

    def remove_queued(self, turn_id: int) -> None: ...

    def insert(self, turn_id: int, session_id: str | None, message: str) -> None: ...


class AgentRouteChannel(Protocol):
    scheduling: _SchedulerLike

    @property
    def conversation(self) -> _ConversationStateLike: ...

    def stream(self, turn: Any, after: int = 0) -> AsyncIterator[str]: ...

    def cancel(self, turn_id: int) -> bool: ...

    def active_turn_id(self) -> int | None: ...


class AgentRouteDirectory(Protocol):
    def channel(self, key: str) -> AgentRouteChannel: ...

    def submit_once(
        self,
        key: str,
        submission_id: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
    ) -> dict[str, Any]: ...

    def submit_batch_once(
        self,
        key: str,
        items: list[tuple[str, str, AttachmentBatch | None]],
        session_id: str | None,
    ) -> dict[str, Any]: ...

    def submit(
        self,
        key: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
    ) -> tuple[AgentRouteChannel, _TurnLike]: ...

    def queue_state(self, key: str) -> dict[str, Any]: ...


class ConversationOwner(Protocol):
    @property
    def conversation(self) -> Any: ...


class CommandExecutor(Protocol):
    def parse(self, line: str) -> tuple[str, str]: ...

    def is_mutating(self, name: str, argument: str) -> bool: ...

    def changes_turn_settings(self, name: str, argument: str) -> bool: ...

    def execute(
        self,
        line: str,
        *,
        busy: bool = False,
        confirmed: bool = False,
        **kwargs: Any,
    ) -> Any: ...
