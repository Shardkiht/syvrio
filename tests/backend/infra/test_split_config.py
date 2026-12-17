from __future__ import annotations

import sqlite3
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest

from syvrio.backend.infra import config as config_module
from syvrio.backend.infra.config import (
    Config,
    ConfigError,
    UpdateConfig,
    WebShareConfig,
    load_config,
    update_config,
    write_config,
)
from syvrio.backend.infra.config import files as config_files
from syvrio.backend.infra.persistence.database import database_path, transaction
from syvrio.backend.infra.persistence.settings import delete_setting, read_setting, write_setting
from syvrio.backend.shared.paths import SyvrioPaths

pytestmark = pytest.mark.config


def test_removing_group_overrides_restores_only_their_defaults(tmp_path):
    entry = tmp_path / "service.toml"
    vault = tmp_path / "history"
    entry.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    (tmp_path / "memory.toml").write_text(
        "[recall]\nauto_recall = 0\n[dream]\nauto_reflect = false\n", encoding="utf-8"
    )
    (tmp_path / "search.toml").write_text("[search]\nmax_results = 9\n", encoding="utf-8")
    paths = SyvrioPaths(vault, tmp_path / "runtime", entry)
    write_setting(paths, "llm", {"provider": "spark", "model": "custom-model"})
    write_setting(paths, "chat", {"context_window": 80000})

    first = load_config(entry)
    assert (
        first.llm.provider == "spark"
        and first.chat.auto_recall == 0
        and not first.chat.auto_reflect
        and first.search.max_results == 9
    )

    (tmp_path / "memory.toml").unlink()
    restored = load_config(entry)
    assert restored.chat.auto_recall == 3 and restored.chat.auto_reflect
    assert restored.chat.context_window == 80000 and restored.llm.model == "custom-model"
    assert restored.search.max_results == 9

    (tmp_path / "search.toml").unlink()
    assert load_config(entry).search.max_results == 5

    delete_setting(paths, "llm")
    assert load_config(entry).llm.provider == "deepseek"
    delete_setting(paths, "chat")
    assert load_config(entry).chat.context_window == 200000
    assert load_config(entry).vault == vault

    entry.unlink()
    with pytest.raises(ConfigError, match="service.toml"):
        load_config(entry)
    with pytest.raises(ConfigError, match="service.toml"):
        load_config()


def test_dynamic_keys_are_rejected_in_toml_files(tmp_path):
    entry = tmp_path / "service.toml"
    for filename, content, match in (
        ("service.toml", '[llm]\nmodel = "x"\n', "settings 表"),
        ("service.toml", "[chat]\ncontext_window = 80000\n", "settings 表"),
        ("service.toml", '[web_share]\ndomain = "demo.example"\n', "settings 表"),
        ("service.toml", '[fetch]\nproviders = ["exa"]\n', "settings 表"),
        ("search.toml", "[search]\nenabled = false\n", "未知配置字段"),
        ("search.toml", '[search]\nproviders = ["exa"]\n', "未知配置字段"),
    ):
        entry.write_text("", encoding="utf-8")
        (tmp_path / "search.toml").unlink(missing_ok=True)
        (tmp_path / filename).write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError, match=match):
            load_config(entry)


def test_dream_window_round_trip_and_deleted_override(tmp_path):
    entry = tmp_path / "service.toml"
    memory = tmp_path / "memory.toml"
    cfg = load_config(entry)
    cfg.dream.context_window = 128000
    cfg.chat.context_window = 64000
    write_config(entry, cfg)
    assert tomllib.loads(memory.read_text(encoding="utf-8")) == {
        "dream": {"context_window": 128000}
    }
    assert not (tmp_path / "chat.toml").exists()
    assert not (tmp_path / "models.toml").exists()
    restored = load_config(entry)
    assert (restored.dream.context_window, restored.chat.context_window) == (128000, 64000)
    memory.unlink()
    restored = load_config(entry)
    assert (restored.dream.context_window, restored.chat.context_window) == (200000, 64000)
    memory.write_text("[dream]\ncontext_window = 0\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"dream\.context_window"):
        load_config(entry)


def test_saving_one_setting_preserves_independent_edits_and_follows_deleted_group(tmp_path):
    entry = tmp_path / "service.toml"
    search = tmp_path / "search.toml"
    search.write_text("# manual note\n[search]\nmax_results = 8\n", encoding="utf-8")
    cfg = load_config(entry)
    old_bytes = search.read_bytes()
    other = load_config(entry)
    other.chat.cue_limit = 9
    write_config(entry, other)
    cfg.chat.context_window = 123456
    write_config(entry, cfg)
    assert search.read_bytes() == old_bytes
    assert load_config(entry).chat.cue_limit == 9
    search.unlink()
    cfg.chat.context_window = 200000
    write_config(entry, cfg)
    assert not search.exists()
    assert read_setting(cfg.paths(entry), "chat") is None
    assert load_config(entry).search.max_results == 5


def test_packaged_defaults_are_required_and_used(tmp_path, monkeypatch):
    entry = tmp_path / "service.toml"
    bundle = tmp_path / "bundle"
    defaults = bundle / "defaults"
    defaults.mkdir(parents=True)
    for source in config_files.files("syvrio.backend.infra.config").joinpath("defaults").iterdir():
        if source.name.endswith(".toml"):
            (defaults / source.name).write_bytes(source.read_bytes())
    monkeypatch.setattr(config_files, "files", lambda package: bundle)
    memory = defaults / "memory.toml"
    memory.write_text(
        memory.read_text(encoding="utf-8").replace("default_limit = 10", "default_limit = 17"),
        encoding="utf-8",
    )
    assert load_config(entry).retrieval.default_limit == 17
    memory.unlink()
    with pytest.raises(ConfigError, match="memory.toml.*修复安装"):
        load_config(entry)


def test_config_read_completes_interrupted_save(tmp_path, monkeypatch):
    entry = tmp_path / "service.toml"
    config = load_config(entry)
    config.search.max_results = 9
    config.retrieval.default_limit = 15
    original = config_files.atomic_write

    def interrupt(path: Path, payload: bytes):
        if path.name == "search.toml":
            raise OSError("interrupted")
        original(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(config_files, "atomic_write", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            write_config(entry, config)
    saved = load_config(entry)
    assert saved.search.max_results == 9 and saved.retrieval.default_limit == 15
    assert not (tmp_path / ".syvrio-config-transaction.json").exists()


def test_live_settings_advance_baseline_without_overwriting_other_writers(tmp_path):
    entry = tmp_path / "service.toml"
    entry.write_text(
        f'# keep comment\nvault = "{(tmp_path / "vault").as_posix()}"\n', encoding="utf-8"
    )
    before_toml = entry.read_bytes()
    config = load_config(entry)
    chat = config.chat
    update_config(entry, config, llm=replace(config.llm, model="first-model"))
    update_config(
        entry, config, web_share=WebShareConfig(domain="first.example", github_user_id="42")
    )
    # 动态设置只写主库 settings 表，不改动静态 TOML 文件。
    assert entry.read_bytes() == before_toml
    other = load_config(entry)
    assert other.llm.model == "first-model" and other.web_share == config.web_share
    other.llm.model = "external-model"
    other.web_share.domain = "external.example"
    write_config(entry, other)

    update_config(entry, config, context_window=125_000)
    assert chat is config.chat and chat.context_window == 125_000
    saved = load_config(entry)
    assert saved.llm.model == "external-model"
    assert saved.web_share.domain == "external.example"
    assert saved.chat.context_window == chat.context_window


def test_shared_config_publishes_concurrent_updates_in_save_order(tmp_path, monkeypatch):
    entry = tmp_path / "service.toml"
    config = load_config(entry)
    share = WebShareConfig(domain="share.example", github_user_id="42")
    llm = replace(config.llm, model="new-model")
    first_saved = Event()
    publish_first = Event()
    second_started = Event()
    second_done = Event()
    original_save = config_module._save_dynamic_settings

    def pause_after_first_save(syvrio_paths, before, after, defaults, *, keys=None):
        original_save(syvrio_paths, before, after, defaults, keys=keys)
        if keys and "web_share" in keys:
            first_saved.set()
            assert publish_first.wait(10)

    def change_model():
        second_started.set()
        update_config(entry, config, llm=llm)
        second_done.set()

    monkeypatch.setattr(config_module, "_save_dynamic_settings", pause_after_first_save)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(update_config, entry, config, web_share=share)
        try:
            assert first_saved.wait(5)
            second = pool.submit(change_model)
            assert second_started.wait(5)
            published_out_of_order = second_done.wait(0.5)
        finally:
            publish_first.set()
        first.result(timeout=5)
        second.result(timeout=5)

    saved = load_config(entry)
    assert config.llm.model == saved.llm.model == llm.model
    assert config.web_share == saved.web_share == share
    assert not published_out_of_order

    saved.llm.model = "external-model"
    write_config(entry, saved)
    update_config(entry, config, context_window=125_000)
    assert load_config(entry).llm.model == "external-model"


def test_restore_default_after_dataclass_replace(tmp_path):
    entry = tmp_path / "service.toml"
    cfg = load_config(entry)
    modified = replace(cfg, llm=replace(cfg.llm, model="example"))
    write_config(entry, modified)
    write_config(entry, replace(modified, llm=cfg.llm))
    assert load_config(entry) == cfg
    assert read_setting(cfg.paths(entry), "llm") is None


def test_update_section_and_config_directory_entry(tmp_path):
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    entry = cfg_dir / "service.toml"
    write_config(
        cfg_dir,
        Config(
            vault=tmp_path / "vault",
            update=UpdateConfig(
                channel="stable",
                service="syvrio-web.service",
                port=8746,
                python="/usr/bin/python3.13",
            ),
        ),
    )
    assert entry.is_file()
    loaded = load_config(cfg_dir)
    assert loaded.update.service == "syvrio-web.service"
    assert loaded.update.python == "/usr/bin/python3.13"


def test_settings_table_is_auto_created_on_existing_vault(tmp_path):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime", tmp_path / "service.toml")
    with transaction(paths):
        pass
    with closing(sqlite3.connect(database_path(paths))) as conn:
        conn.execute("DROP TABLE settings")
        conn.commit()
    assert read_setting(paths, "llm") is None
    write_setting(paths, "llm", {"model": "backfilled"})
    assert read_setting(paths, "llm") == {"model": "backfilled"}
