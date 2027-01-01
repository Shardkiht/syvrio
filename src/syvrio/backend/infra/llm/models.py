"""模型接入与设置相关的数据类：消息、用量、工具调用、目录模型、供应商预设与设置选项。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

__all__ = [
    "AssistantTurn",
    "CatalogModel",
    "ModelOption",
    "ModelType",
    "ProviderOption",
    "ProviderPreset",
    "SettingsResult",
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

    def add(self, other: Usage) -> None:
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


@dataclass
class SettingsResult:
    ok: bool
    message: str
    config_changed: bool = False
    code: str = ""
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class ProviderOption:
    key: str
    label: str
    configured: bool
    current: bool
    can_remove_key: bool


@dataclass
class ModelOption:
    provider: str
    model: str
    label: str
    current: bool = False
    recent: bool = False
    provider_label: str = ""
