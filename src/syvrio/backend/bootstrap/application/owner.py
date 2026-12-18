"""应用契约：承载对话用例的后端所有者。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from syvrio.backend.bootstrap.conversation.conversation import ConversationUseCases

__all__ = [
    "ConversationOwner",
]


class ConversationOwner(Protocol):
    @property
    def conversation(self) -> ConversationUseCases: ...
