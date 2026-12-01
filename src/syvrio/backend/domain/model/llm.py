"""模型接入相关的领域数据类：消息类型、用量、工具调用、目录模型与供应商预设。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

__all__ = [
    "AssistantTurn",
    "CatalogModel",
    "ModelType",
    "ProviderPreset",
    "ToolCall",
    "Usage",
]


ModelType = Literal[
    "chat", "multimodal", "embedding", "rerank", "audio", "visual", "other", "unknown"
]


@dataclass(frozen=True, slots=True)
class CatalogModel:
    levels: tuple[str, ...] | None = None
    model_type: ModelType = "unknown"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cost_usd += other.cost_usd


@dataclass
class AssistantTurn:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    reasoning_content: str = ""
    reasoning_fragments: list[dict] = field(default_factory=list)
    reasoning_source: str = ""
    reasoning_seconds: float | None = None


@dataclass(frozen=True)
class ProviderPreset:
    key: str
    label: str
    base_url: str
    api_key_env: str
