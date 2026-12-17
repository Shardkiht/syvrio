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

    def pause_after_first_save(entry_path, syvrio_paths, before, after, defaults, *, keys=None):
        original_save(entry_path, syvrio_paths, before, after, defaults, keys=keys)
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
    from syvrio.backend.infra.persistence.database import DatabaseError, require_current_schema

    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime", tmp_path / "service.toml")
    with transaction(paths):
        pass
    with closing(sqlite3.connect(database_path(paths))) as conn:
        conn.execute("DROP TABLE settings")
        conn.commit()
        # 校验函数不得静默写库，缺 settings 表必须直接报错。
        with pytest.raises(DatabaseError):
            require_current_schema(conn)
        assert (
            conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='settings'"
            ).fetchone()
            is None
        )
    # 正常经 _initialize 打开已有合规主库时自动补建 settings 表。
    assert read_setting(paths, "llm") is None
    write_setting(paths, "llm", {"model": "backfilled"})
    assert read_setting(paths, "llm") == {"model": "backfilled"}


def test_resolve_entry_and_rejected_group_filenames(tmp_path):
    existing_dir = tmp_path / "cfgdir"
    existing_dir.mkdir()
    assert config_files.resolve_entry(existing_dir) == existing_dir / "service.toml"
    assert config_files.resolve_entry(f"{tmp_path / 'future'}/") == (
        tmp_path / "future" / "service.toml"
    )
    # 不存在且无尾部分隔符的路径按文件对待，不擅自视作目录。
    assert config_files.resolve_entry(tmp_path / "newcfg") == tmp_path / "newcfg"
    for name in ("memory.toml", "search.toml", "update.toml"):
        with pytest.raises(ConfigError, match="service.toml"):
            config_files.ConfigFiles(tmp_path / name)


def test_dynamic_settings_save_honors_cross_process_config_lock(tmp_path):
    import subprocess
    import sys

    entry = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    entry.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    layout = config_files.ConfigFiles(entry)
    script = (
        "from dataclasses import replace\n"
        "from pathlib import Path\n"
        "from syvrio.backend.infra.config import load_config, update_config\n"
        f"entry = Path({str(entry)!r})\n"
        "cfg = load_config(entry)\n"
        "update_config(entry, cfg, llm=replace(cfg.llm, model='child-model'))\n"
    )
    with layout.lock:
        child = subprocess.Popen([sys.executable, "-c", script])
        try:
            with pytest.raises(subprocess.TimeoutExpired):
                child.wait(timeout=0.4)
        except BaseException:
            child.kill()
            child.wait()
            raise
    assert child.wait(timeout=15) == 0
    assert load_config(entry).llm.model == "child-model"


def test_write_config_validates_search_routing_before_modifying_static_toml(tmp_path):
    entry = tmp_path / "service.toml"
    entry.write_text(f'vault = "{(tmp_path / "vault").as_posix()}"\n', encoding="utf-8")
    before = entry.read_bytes()
    cfg = load_config(entry)
    cfg.backup.keep = 9
    cfg.search.providers = []
    with pytest.raises(ConfigError, match="search.providers"):
        write_config(entry, cfg)
    assert entry.read_bytes() == before


def test_update_config_without_baseline_does_not_mask_unsaved_sections(tmp_path):
    from syvrio.backend.infra.config import LLMConfig

    entry = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    entry.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    cfg = Config(vault=vault, llm=LLMConfig(model="custom-model"))
    update_config(entry, cfg, context_window=80_000)
    assert load_config(entry).chat.context_window == 80_000
    assert load_config(entry).llm.model == "deepseek-chat"
    update_config(entry, cfg, llm=replace(cfg.llm, model="custom-model"))
    assert load_config(entry).llm.model == "custom-model"


def test_ensure_settings_table_works_inside_an_open_transaction(tmp_path):
    from syvrio.backend.infra.persistence.database import (
        _ensure_settings_table,
        _has_settings_table,
    )

    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime", tmp_path / "service.toml")
    with transaction(paths):
        pass
    with closing(sqlite3.connect(database_path(paths), isolation_level=None)) as conn:
        conn.execute("DROP TABLE settings")
        conn.execute("BEGIN IMMEDIATE")
        _ensure_settings_table(conn)
        conn.commit()
        assert _has_settings_table(conn)


def test_setup_save_model_does_not_skip_initialization_or_nonempty_guard(tmp_path):
    from syvrio.backend.bootstrap.lifecycle.maintenance import MaintenanceError
    from syvrio.backend.bootstrap.lifecycle.setup import SetupSession

    # 1. 空目录：保存模型会建库写 settings，但 Vault 尚未初始化，需继续初始化才写入 soul。
    vault = tmp_path / "fresh-vault"
    entry = tmp_path / "fresh-service.toml"
    setup = SetupSession(Config(vault=vault), entry)
    assert setup.needs_initialization() is True
    setup.save_model(
        "deepseek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "m1", None, 100_000
    )
    assert (vault / "syvrio.sqlite3").is_file()
    assert setup.needs_initialization() is True
    setup.initialize()
    assert setup.needs_initialization() is False

    # 2. 非空目录：保存模型提前建库后，初始化守卫仍必须拒绝覆盖非空目录。
    dirty_vault = tmp_path / "dirty-vault"
    dirty_vault.mkdir()
    (dirty_vault / "notes.txt").write_text("user data", encoding="utf-8")
    dirty_entry = tmp_path / "dirty-service.toml"
    dirty_setup = SetupSession(Config(vault=dirty_vault), dirty_entry)
    dirty_setup.save_model(
        "deepseek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "m1", None, 100_000
    )
    assert dirty_setup.needs_initialization() is True
    with pytest.raises(MaintenanceError, match="非空且不是 Syvrio 记忆库"):
        dirty_setup.initialize()


def test_write_config_without_baseline_preserves_existing_db_settings(tmp_path):
    from syvrio.backend.bootstrap.lifecycle.setup import local_setup

    vault = tmp_path / "vault"
    entry = tmp_path / "service.toml"
    paths = SyvrioPaths(vault, tmp_path / "runtime", entry)
    write_setting(paths, "llm", {"provider": "spark", "model": "custom-model"})
    write_setting(paths, "chat", {"context_window": 123_456})
    write_setting(paths, "web_share", {"domain": "demo.example", "github_user_id": "42"})

    # 入口文件缺失时，用无基线的默认 Config 调 write_config 不得清空已有动态设置。
    write_config(entry, Config(vault=vault))
    loaded = load_config(entry)
    assert loaded.llm.provider == "spark" and loaded.llm.model == "custom-model"
    assert loaded.chat.context_window == 123_456
    assert loaded.web_share == WebShareConfig(domain="demo.example", github_user_id="42")

    # 入口文件不存在时走 local_setup 只改搜索设置，也不得丢失已有模型/预算/分享。
    entry.unlink()
    with local_setup(entry) as session:
        session._config.vault = vault
        session.set_search_endpoint("http://127.0.0.1:9123")
        session.save()
    reloaded = load_config(entry)
    assert reloaded.search.searxng_base_url == "http://127.0.0.1:9123"
    assert reloaded.llm.model == "custom-model"
    assert reloaded.chat.context_window == 123_456
    assert reloaded.web_share.domain == "demo.example"


def test_sqlite_write_failure_maps_to_config_error_and_rolls_back_static_toml(
    tmp_path, monkeypatch
):
    from syvrio.backend.infra.config import SearchRouting, update_search_routing

    entry = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    entry.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    before = entry.read_bytes()

    def fail_sqlite(*args, **kwargs):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(config_module, "write_settings", fail_sqlite)
    cfg = load_config(entry)
    cfg.backup.keep = 9
    cfg.llm.model = "failing-model"
    with pytest.raises(ConfigError, match="readonly database"):
        write_config(entry, cfg)
    # 静态 TOML 必须回滚到写入前状态。
    assert entry.read_bytes() == before
    assert not (tmp_path / "search.toml").exists()

    monkeypatch.setattr("syvrio.backend.infra.config.routing.write_setting", fail_sqlite)
    with pytest.raises(ConfigError, match="readonly database"):
        update_search_routing(entry, cfg, SearchRouting(False, ["exa"], []))


def test_empty_config_path_is_rejected():
    from syvrio.backend.infra.config import resolve_config_path

    for value in ("", "   "):
        with pytest.raises(ConfigError, match="不能为空"):
            config_files.resolve_entry(value)
        with pytest.raises(ConfigError, match="不能为空"):
            resolve_config_path(value)
