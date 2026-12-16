"""联网搜索路由的局部写回：保留注释、只改三个键、恢复默认与原位发布。"""

from __future__ import annotations

import json
import sqlite3
import tomllib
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
from syvrio.backend.infra.config.routing import apply_routing
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.infra.persistence.usage_schema import install
from syvrio.backend.infra.security.credentials import delete_api_key, save_api_key

pytestmark = pytest.mark.config

SOURCE = """\
# 本地配置：保留全部注释
vault = "/data/vault"

[search]
# 总开关
enabled = true   # 行内注释
providers = [
  "open_websearch",   # 免费
  # 备用来源
  "tavily",
]
timeout = 12

[fetch]
providers = ["open_websearch"]

[backup]
enabled = false   # 不自动备份
"""


def entry(tmp_path: Path, text: str = SOURCE) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def parsed(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_write_only_changes_the_routing_keys_and_keeps_every_comment(tmp_path):
    path = entry(tmp_path)
    update_search_routing(
        path,
        Config(
            vault=tmp_path / "vault", llm=LLMConfig(), retrieval=RetrievalConfig(method="keyword")
        ),
        SearchRouting(False, ["exa", "open_websearch"], []),
    )
    text = path.read_text(encoding="utf-8")
    assert parsed(path)["search"] == {
        "enabled": False,
        "providers": ["exa", "open_websearch"],
        "timeout": 12,
    }
    assert parsed(path)["fetch"] == {"providers": []}
    for comment in (
        "# 本地配置：保留全部注释",
        "# 总开关",
        "# 行内注释",
        "# 免费",
        "# 备用来源",
        "# 不自动备份",
    ):
        assert comment in text
    # 元素连同自己的行内注释整行保留，新元素按同一缩进追加。
    assert '  "open_websearch", # 免费' in text
    assert '  "exa",' in text and text.index('"exa"') < text.index('"open_websearch"')
    assert text.endswith("[backup]\nenabled = false   # 不自动备份\n")
    assert not list(tmp_path.glob(".syvrio-config-transaction.json"))


def test_reset_removes_only_the_overrides(tmp_path):
    path = entry(tmp_path)
    update_search_routing(path, Config(vault=tmp_path / "vault"), None)
    data = parsed(path)
    assert data["search"] == {"timeout": 12}
    assert data["fetch"] == {}
    assert data["vault"] == "/data/vault" and data["backup"] == {"enabled": False}
    text = path.read_text(encoding="utf-8")
    assert "# 本地配置：保留全部注释" in text and "# 总开关" in text and "# 不自动备份" in text
    # 多行值里独立的注释行留在原处；随元素移除的行内注释不保留。
    assert "# 备用来源" in text and "# 免费" not in text
    loaded = load_config(path)
    assert default_routing() == SearchRouting(
        loaded.search.enabled, loaded.search.providers, loaded.fetch.providers
    )


def test_missing_keys_and_tables_are_added_without_touching_other_lines(tmp_path):
    path = entry(tmp_path, "# 只有开关\n[search]\nenabled = false\n\n[backup]\nenabled = false")
    write = SearchRouting(True, ["searxng"], ["exa"])
    update_search_routing(path, Config(vault=tmp_path / "vault"), write)
    assert path.read_text(encoding="utf-8") == (
        "# 只有开关\n"
        "[search]\n"
        "enabled = true\n"
        'providers = ["searxng"]\n'
        "\n"
        "[backup]\n"
        "enabled = false"
        '\n\n[fetch]\nproviders = ["exa"]\n'
    )
    assert parsed(path)["backup"] == {"enabled": False}


def test_empty_entry_creates_both_tables(tmp_path):
    path = entry(tmp_path, "")
    update_search_routing(path, Config(vault=tmp_path / "vault"), SearchRouting(False, ["exa"], []))
    assert path.read_text(encoding="utf-8") == (
        '[search]\nenabled = false\nproviders = ["exa"]\n\n[fetch]\nproviders = []\n'
    )


def test_root_dotted_keys_are_edited_in_place():
    text = 'search.enabled = false\nsearch.timeout = 9\nfetch.providers = ["open_websearch"]\n'
    updated = apply_routing(
        text, {"search": {"enabled": True, "providers": ["exa"]}, "fetch": {"providers": None}}
    )
    assert updated == 'search.enabled = true\nsearch.timeout = 9\nsearch.providers = ["exa"]\n'
    assert tomllib.loads(updated) == {
        "search": {"enabled": True, "timeout": 9, "providers": ["exa"]}
    }


def test_reset_with_only_root_dotted_keys_removes_them_without_error(tmp_path):
    text = (
        "# 保留注释\n"
        'vault = "/data/vault"\n'
        "search.enabled = false  # 行内\n"
        'search.providers = ["exa"]\n'
        'fetch.providers = ["exa"]\n'
        "\n[backup]\nenabled = false\n"
    )
    path = entry(tmp_path, text)
    update_search_routing(path, Config(vault=tmp_path / "vault"), None)
    after = path.read_text(encoding="utf-8")
    assert "search.enabled" not in after and "search.providers" not in after
    assert "fetch.providers" not in after
    assert "# 保留注释" in after
    assert parsed(path) == {"vault": "/data/vault", "backup": {"enabled": False}}


def test_crlf_line_endings_and_untouched_values_are_preserved():
    text = '# 说明\r\n[search]\r\nproviders = [\r\n  "tavily",\r\n]\r\nenabled = true\r\n'
    updated = apply_routing(text, {"search": {"enabled": False}})
    assert (
        updated == '# 说明\r\n[search]\r\nproviders = [\r\n  "tavily",\r\n]\r\nenabled = false\r\n'
    )


@pytest.mark.parametrize(
    "text",
    [
        "[search]\nenabled = true\n[search]\nenabled = false\n",
        '["search"]\nenabled = true\n',
        "[search]\nenabled = 'unterminated\n",
    ],
)
def test_unsupported_layout_is_rejected_and_the_file_is_left_untouched(tmp_path, text):
    path = entry(tmp_path, text)
    before = path.read_bytes()
    with pytest.raises(ConfigError):
        update_search_routing(
            path, Config(vault=tmp_path / "vault"), SearchRouting(False, ["exa"], [])
        )
    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".syvrio-config-transaction.json"))


def test_recovery_finishes_an_interrupted_save_before_reading(tmp_path):
    path = entry(tmp_path)
    staged = '[search]\nenabled = false\nproviders = ["searxng"]\n'
    record = {"entry": path.name, "files": {"config.toml": staged}}
    (tmp_path / ".syvrio-config-transaction.json").write_text(json.dumps(record), "utf-8")
    update_search_routing(
        path,
        Config(vault=tmp_path / "vault"),
        SearchRouting(False, ["searxng", "exa"], []),
    )
    # 以中断前已提交意图的内容为基础，而不是磁盘上的旧文件。
    assert parsed(path)["search"] == {"enabled": False, "providers": ["searxng", "exa"]}
    assert "git" not in parsed(path)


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
    data = parsed(path)
    assert (data["search"]["providers"], data["fetch"]["providers"]) in (
        (["exa"], []),
        (["tavily", "exa"], ["tavily"]),
    )
    assert not list(tmp_path.glob(".syvrio-config-transaction.json"))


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
    # 之后的整体保存只提交它自己改动的字段，不回写旧路由，也不破坏路由值。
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
def test_invalid_routing_is_rejected_before_touching_the_file(tmp_path, routing):
    path = entry(tmp_path)
    before = path.read_bytes()
    with pytest.raises(ConfigError):
        update_search_routing(path, Config(vault=tmp_path / "vault"), routing)
    assert path.read_bytes() == before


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
