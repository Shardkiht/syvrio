"""网页端自定义快捷键设置：校验组合键、冲突检测并从 Vault 主库读写。

只保存用户覆盖项，默认键位由代码维护；存储键为 `shortcuts.web`，TUI 以后使用
独立的 `shortcuts.tui`，避免浏览器保留键与终端绑定互相影响。
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from syvrio.backend.infra.base.errors import ErrorMessage, SyvrioError
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.settings import (
    delete_setting,
    read_setting,
    write_setting,
)

SHORTCUTS_KEY = "shortcuts.web"
SHORTCUT_ACTIONS = ("palette", "newChat", "model", "settings", "sidebar")
DEFAULT_COMBOS: dict[str, tuple[str, ...]] = {
    "palette": ("Ctrl+Shift+P", "Alt+P"),
    "newChat": ("Alt+N",),
    "model": ("Alt+M",),
    "settings": ("Alt+S",),
    "sidebar": ("Ctrl+B", "Alt+B"),
}
RESERVED_COMBOS = frozenset({"Ctrl+P", "Ctrl+Q"})
_KEY_PATTERN = re.compile(r"^(?:[a-z0-9]|f(?:[1-9]|1[0-2]))$", re.IGNORECASE)


class ShortcutSettingsError(SyvrioError):
    """快捷键组合键格式、保留键或冲突校验失败。"""


def normalize_combo(value: str) -> str:
    """把用户组合键规整为 `Ctrl+Alt+Shift+Key` 形式；不合法时抛错。"""
    if not isinstance(value, str):
        raise ShortcutSettingsError(ErrorMessage.SHORTCUT_COMBO_IS_INVALID.format(value))
    parts = [part.strip() for part in value.split("+")]
    if len(parts) < 2 or any(not part for part in parts):
        raise ShortcutSettingsError(ErrorMessage.SHORTCUT_COMBO_IS_INVALID.format(value))
    ctrl = alt = shift = False
    for part in parts[:-1]:
        token = part.lower()
        if token in {"ctrl", "control", "meta", "cmd", "command"}:
            ctrl = True
        elif token in {"alt", "option"}:
            alt = True
        elif token == "shift":
            shift = True
        else:
            raise ShortcutSettingsError(ErrorMessage.SHORTCUT_COMBO_IS_INVALID.format(value))
    key = parts[-1]
    if not _KEY_PATTERN.fullmatch(key):
        raise ShortcutSettingsError(ErrorMessage.SHORTCUT_COMBO_IS_INVALID.format(value))
    key = key.upper()
    if not (ctrl or alt):
        raise ShortcutSettingsError(ErrorMessage.SHORTCUT_COMBO_IS_INVALID.format(value))
    modifiers = []
    if ctrl:
        modifiers.append("Ctrl")
    if alt:
        modifiers.append("Alt")
    if shift:
        modifiers.append("Shift")
    modifiers.append(key)
    combo = "+".join(modifiers)
    if combo in RESERVED_COMBOS:
        raise ShortcutSettingsError(ErrorMessage.SHORTCUT_IS_RESERVED_BY_THE_BROWSER.format(combo))
    return combo


def _effective_overrides(raw: Mapping[str, object]) -> dict[str, str]:
    """校验覆盖项并返回规范化结果；覆盖值等于默认键位时视为未覆盖。"""
    if not isinstance(raw, Mapping):
        raise ShortcutSettingsError(ErrorMessage.INVALID_REQUEST_PAYLOAD)
    normalized: dict[str, str] = {}
    for action, value in raw.items():
        if action not in SHORTCUT_ACTIONS:
            raise ShortcutSettingsError(
                ErrorMessage.SHORTCUT_ACTION_IS_NOT_CUSTOMIZABLE.format(action)
            )
        if not isinstance(value, str):
            raise ShortcutSettingsError(ErrorMessage.SHORTCUT_COMBO_IS_INVALID.format(value))
        combo = normalize_combo(value)
        if combo not in DEFAULT_COMBOS[action]:
            normalized[action] = combo

    used: dict[str, str] = {}
    for action in SHORTCUT_ACTIONS:
        combos = (normalized[action],) if action in normalized else DEFAULT_COMBOS[action]
        for combo in combos:
            if combo in used:
                raise ShortcutSettingsError(
                    ErrorMessage.SHORTCUT_CONFLICTS_WITH_ACTION.format(combo, used[combo])
                )
            used[combo] = action
    return normalized


def load_shortcuts(paths: SyvrioPaths) -> dict[str, str]:
    """读取自定义快捷键；损坏、未知 action 或冲突项忽略并回退默认键位。"""
    stored = read_setting(paths, SHORTCUTS_KEY)
    if not isinstance(stored, dict):
        return {}
    raw = {
        action: stored[action]
        for action in SHORTCUT_ACTIONS
        if action in stored and isinstance(stored[action], str)
    }
    if not raw:
        return {}
    try:
        return _effective_overrides(raw)
    except ShortcutSettingsError:
        pass
    result: dict[str, str] = {}
    for action in SHORTCUT_ACTIONS:
        value = raw.get(action)
        if value is None:
            continue
        try:
            candidate = _effective_overrides({**result, action: value})
        except ShortcutSettingsError:
            continue
        result = candidate
    return result


def save_shortcuts(paths: SyvrioPaths, overrides: Mapping[str, object]) -> dict[str, str]:
    """校验并保存网页端快捷键覆盖项；空覆盖删除存储键恢复默认。"""
    normalized = _effective_overrides(overrides)
    if normalized:
        write_setting(paths, SHORTCUTS_KEY, normalized)
    else:
        delete_setting(paths, SHORTCUTS_KEY)
    return normalized
