"""联网搜索路由的持久化：写入主库 settings 表、不触碰静态 TOML、恢复默认与原位发布。"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from syvrio.backend.infra.config import (
    Config,
    LLMConfig,
    RetrievalConfig,
    SearchRouting,
    WebShareConfig,
    credential_revision,
    default_routing,
    load_config,
    update_config,
    update_search_routing,
)
from syvrio.backend.infra.config.files import ConfigError
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.infra.persistence.settings import read_setting
from syvrio.backend.infra.persistence.usage_schema import install
from syvrio.backend.infra.security.credentials import delete_api_key, save_api_key

pytestmark = pytest.mark.config

SOURCE = """\
# 本地配置：静态文件全程不被路由写回改动
vault = "{vault}"

[backup]
enabled = false   # 不自动备份
"""


def entry(tmp_path: Path) -> Path:
    path = tmp_path / "service.toml"
    path.write_text(SOURCE.format(vault=(tmp_path / "vault").as_posix()), encoding="utf-8")
    return path


def test_write_persists_to_database_without_touching_static_toml(tmp_path):
    path = entry(tmp_path)
    before = path.read_bytes()
    cfg = Config(
        vault=tmp_path / "vault", llm=LLMConfig(), retrieval=RetrievalConfig(method="keyword")
    )
    update_search_routing(path, cfg, SearchRouting(False, ["exa", "open_websearch"], []))
    assert path.read_bytes() == before
    assert not (tmp_path / "search.toml").exists()
    assert read_setting(cfg.paths(path), "search_routing") == {
        "enabled": False,
        "providers": ["exa", "open_websearch"],
        "fetch_providers": [],
    }
    loaded = load_config(path)
    assert (loaded.search.enabled, loaded.search.providers, loaded.fetch.providers) == (
        False,
        ["exa", "open_websearch"],
        [],
    )


def test_reset_deletes_database_override_and_restores_defaults(tmp_path):
    path = entry(tmp_path)
    before = path.read_bytes()
    cfg = Config(vault=tmp_path / "vault")
    update_search_routing(path, cfg, SearchRouting(False, ["exa"], []))
    assert read_setting(cfg.paths(path), "search_routing") is not None

    update_search_routing(path, cfg, None)
    assert path.read_bytes() == before
    assert read_setting(cfg.paths(path), "search_routing") is None
    loaded = load_config(path)
    assert default_routing() == SearchRouting(
        loaded.search.enabled, loaded.search.providers, loaded.fetch.providers
    )


def test_concurrent_saves_are_serialized_into_a_whole_routing(tmp_path):
    path = entry(tmp_path)
    choices = [SearchRouting(True, ["exa"], []), SearchRouting(True, ["tavily", "exa"], ["tavily"])]

    def save(index: int) -> None:
        for _ in range(12):
            update_search_routing(
                path,
                Config(
                    vault=tmp_path / "vault",
                    llm=LLMConfig(),
                    retrieval=RetrievalConfig(method="keyword"),
                ),
                choices[index % 2],
            )

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(save, range(8)))
    loaded = load_config(path)
    assert (loaded.search.providers, loaded.fetch.providers) in (
        (["exa"], []),
        (["tavily", "exa"], ["tavily"]),
    )


def test_update_publishes_new_objects_and_keeps_the_old_snapshot(tmp_path):
    path = entry(tmp_path)
    config = Config(
        vault=tmp_path / "vault", llm=LLMConfig(), retrieval=RetrievalConfig(method="keyword")
    )
    old_search, old_fetch = config.search, config.fetch
    update_search_routing(path, config, SearchRouting(False, ["exa"], ["tavily"]))
    # 进行中的调用方仍持有开始时的对象，读到的是旧快照。
    assert old_search.enabled and old_search.providers == ["open_websearch"]
    assert old_fetch.providers == ["open_websearch"]
    assert config.search is not old_search
    assert (config.search.enabled, config.search.providers) == (False, ["exa"])
    assert config.fetch.providers == ["tavily"]
    # 之后的动态保存只提交它自己改动的字段，不回写旧路由，也不破坏路由值。
    update_config(path, config, web_share=WebShareConfig(domain="demo.example", github_user_id="1"))
    reloaded = load_config(path)
    assert (reloaded.search.enabled, reloaded.search.providers) == (False, ["exa"])
    assert reloaded.fetch.providers == ["tavily"]
    assert reloaded.web_share.domain == "demo.example"


def test_routing_without_a_path_only_publishes_in_memory():
    config = Config(vault=Path("/none"))
    update_search_routing(None, config, SearchRouting(False, ["searxng"], []))
    assert (config.search.enabled, config.search.providers) == (False, ["searxng"])
    assert config.fetch.providers == []


@pytest.mark.parametrize(
    "routing",
    [
        SearchRouting(True, [], []),
        SearchRouting(True, ["exa", ""], []),
        SearchRouting("yes", ["exa"], []),  # type: ignore[arg-type]
    ],
)
def test_invalid_routing_is_rejected_before_touching_database(tmp_path, routing):
    path = entry(tmp_path)
    cfg = Config(vault=tmp_path / "vault")
    with pytest.raises(ConfigError):
        update_search_routing(path, cfg, routing)
    assert read_setting(cfg.paths(path), "search_routing") is None


def test_credential_revision_follows_successful_key_writes(isolate_llm_credentials):
    start = credential_revision()
    assert save_api_key("EXA_API_KEY", "synthetic-one")
    assert credential_revision() == start + 1
    assert save_api_key("EXA_API_KEY", "synthetic-two")
    assert credential_revision() == start + 2
    assert delete_api_key("EXA_API_KEY")
    assert credential_revision() == start + 3
    assert isolate_llm_credentials == {}


def test_usage_table_is_created_for_new_vaults_and_backfilled_for_older_ones(tmp_path):
    paths = vault_paths(tmp_path / "vault")
    with transaction(paths):
        pass
    with transaction(paths, write=False) as db:
        assert db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_usage'"
        ).fetchone()
    # 升级前建立的主库没有这张表，仍然可以正常打开和读取。
    with closing(sqlite3.connect(paths.vault_dir / "syvrio.sqlite3")) as connection:
        connection.execute("DROP TABLE provider_usage")
        connection.commit()
    with transaction(paths, write=False) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_usage'"
        ).fetchone()
    for _ in range(2):
        with transaction(paths) as db:
            install(db)
    with transaction(paths, write=False) as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(provider_usage)")]
    assert columns == ["provider", "kind", "month", "count"]
