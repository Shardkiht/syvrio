from __future__ import annotations

import sys
from importlib import metadata
from pathlib import Path

from syvrio.backend.infra.config import (
    CONFIG_FILENAME,
    KEYRING_SERVICE,
    Config,
    LLMConfig,
    RetrievalConfig,
    default_config_path,
    default_vault_path,
)
from syvrio.backend.modules.memory.service.core import MemoryService
from syvrio.clients.tui.widgets import ASSISTANT_NAME


def test_only_syvrio_console_script():
    scripts = {entry.name: entry.value for entry in metadata.entry_points(group="console_scripts")}
    assert scripts["syvrio"] == "syvrio.clients.cli:main"


def test_assistant_branding():
    assert ASSISTANT_NAME == "Syvrio"


def _isolate_config_dir(monkeypatch, tmp_path: Path) -> None:
    if sys.platform == "win32":
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def test_default_paths_are_syvrio(monkeypatch, tmp_path: Path):
    from syvrio.backend.infra.config import resolve_config_path
    from syvrio.backend.infra.persistence import paths

    monkeypatch.delenv("SYVRIO_CONFIG", raising=False)
    monkeypatch.delenv("SYVRIO_VAULT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _isolate_config_dir(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "syvrio.toml").write_text("vault = 'cwd-location'\n", encoding="utf-8")
    expected_root = tmp_path / "syvrio"
    assert default_config_path() == expected_root / "config" / "service.toml"
    assert default_vault_path() == expected_root / "vault"
    assert paths.update_root() == expected_root / "update"
    assert paths.default_credentials_dir() == expected_root / "credentials"
    assert CONFIG_FILENAME == "service.toml"
    # 支持直接传配置目录路径，自动落到同目录 service.toml。
    cfg_dir = tmp_path / "custom-config"
    cfg_dir.mkdir()
    assert resolve_config_path(cfg_dir) == cfg_dir / "service.toml"
    monkeypatch.setenv("SYVRIO_CONFIG", str(cfg_dir))
    assert default_config_path() == cfg_dir / "service.toml"


def test_setup_defaults_to_config_directory(monkeypatch, tmp_path: Path):
    from syvrio.backend.infra.config import resolve_config_path

    monkeypatch.delenv("SYVRIO_CONFIG", raising=False)
    _isolate_config_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    assert resolve_config_path(None) == tmp_path / "syvrio" / "config" / "service.toml"


def test_keyring_service_name():
    assert KEYRING_SERVICE == "syvrio"


def test_runtime_metadata_uses_syvrio_directory(tmp_path: Path):
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        retrieval=RetrievalConfig(method="keyword"),
    )
    service = MemoryService(config)
    from syvrio.backend.bootstrap.lifecycle.maintenance import initialize_vault

    initialize_vault(config)
    assert service.paths.state_dir.is_dir()
    assert not (config.vault / ".syvrio").exists()
    service.note("品牌测试条目", topic="misc")
    assert service.store.entries("misc")[0].topic == "general/misc"
