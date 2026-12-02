"""模型接入契约：对话模型需提供的能力。"""

from __future__ import annotations

from typing import Protocol

from syvrio.backend.domain.model.llm import AssistantTurn

__all__ = [
    "ChatModel",
]


class ChatModel(Protocol):
    def chat(self, messages: list[dict], tools: list[dict]) -> AssistantTurn: ...
