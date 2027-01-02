"""网页端自定义快捷键：校验、冲突检测与 settings 表持久化。"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.settings import read_setting, write_setting
from syvrio.backend.modules.system import (
    ShortcutSettingsError,
    load_shortcuts,
    save_shortcuts,
)

pytestmark = pytest.mark.config


def test_saves_normalized_overrides_and_clears_to_defaults(tmp_path):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    assert load_shortcuts(paths) == {}

    saved = save_shortcuts(paths, {"sidebar": "alt + shift + b", "palette": "Alt+P"})
    assert saved == {"sidebar": "Alt+Shift+B"}
    assert read_setting(paths, "shortcuts.web") == {"sidebar": "Alt+Shift+B"}
    assert load_shortcuts(paths) == {"sidebar": "Alt+Shift+B"}

    assert save_shortcuts(paths, {}) == {}
    assert read_setting(paths, "shortcuts.web") is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"escape": "Alt+E"}, "not customizable"),
        ({"sidebar": "Shift+B"}, "Invalid shortcut"),
        ({"sidebar": "Ctrl+Shift"}, "Invalid shortcut"),
        ({"settings": "Ctrl+P"}, "reserved by the browser"),
        ({"newChat": "Alt+M"}, "already used by"),
        ({"palette": "Alt+X", "sidebar": "Alt+X"}, "already used by palette"),
    ],
)
def test_rejects_invalid_or_conflicting_overrides(tmp_path, overrides, message):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    with pytest.raises(ShortcutSettingsError, match=message):
        save_shortcuts(paths, overrides)
    assert read_setting(paths, "shortcuts.web") is None


def test_override_can_take_a_combo_freed_by_another_override(tmp_path):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    saved = save_shortcuts(paths, {"sidebar": "Alt+X", "newChat": "Alt+B"})
    assert saved == {"sidebar": "Alt+X", "newChat": "Alt+B"}


def test_load_ignores_corrupted_or_conflicting_stored_entries(tmp_path):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    write_setting(
        paths,
        "shortcuts.web",
        {"sidebar": "Ctrl+P", "newChat": "Alt+M", "model": "Alt+K", "unknown": "Alt+U"},
    )
    assert load_shortcuts(paths) == {"model": "Alt+K"}


def test_load_accepts_swapped_shortcuts_that_are_valid_as_a_whole(tmp_path):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    saved = save_shortcuts(paths, {"palette": "Alt+N", "newChat": "Alt+P"})
    assert saved == {"palette": "Alt+N", "newChat": "Alt+P"}
    assert load_shortcuts(paths) == {"palette": "Alt+N", "newChat": "Alt+P"}
