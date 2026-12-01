"""设置相关的领域数据类：供应商选项、模型选项与设置操作结果。"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "ModelOption",
    "ProviderOption",
    "SettingsResult",
]


@dataclass
class SettingsResult:
    ok: bool
    message: str
    config_changed: bool = False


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
