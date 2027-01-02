"""多厂商 Search/Fetch 集成回归（卡 13）：全部走假件与 Mock，不联网。"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.config import Config, FetchConfig, LLMConfig, SearchConfig
from syvrio.backend.modules.search.service.fetch_router import build_fetch_registry
from syvrio.backend.modules.search.service.providers.catalog import PROVIDERS
from syvrio.backend.modules.search.service.router import build_registry

pytestmark = pytest.mark.search

KEY = "test-key-placeholder"
_EXTERNALS = ("tavily", "exa", "you")


@pytest.fixture
def provider_keys(isolate_llm_credentials):
    for name in _EXTERNALS:
        isolate_llm_credentials[PROVIDERS[name].credential_name] = KEY
    return isolate_llm_credentials


def test_search_and_fetch_registries_are_independent(provider_keys):
    search_config = SearchConfig(providers=["open_websearch", *_EXTERNALS])
    registry = build_registry(search_config)
    assert set(registry) == {"open_websearch", *_EXTERNALS}
    assert registry["open_websearch"].name == "open_websearch"
    # Exa Search 保持固定 type=auto 的请求契约。
    assert "search" in registry["exa"].capabilities

    fetch_config = FetchConfig(providers=["open_websearch", *_EXTERNALS])
    fetch_registry = build_fetch_registry(fetch_config, search_config)
    assert set(fetch_registry) == {"open_websearch", *_EXTERNALS}
    assert "fetch" in fetch_registry["open_websearch"].capabilities

    assert set(build_registry(SearchConfig(providers=["exa", "tavily"]))) == {"exa", "tavily"}
    assert set(
        build_fetch_registry(FetchConfig(providers=["tavily"]), SearchConfig(providers=["exa"]))
    ) == {"tavily"}


def test_unkeyed_provider_never_registers_or_fires(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", KEY)
    search_config = SearchConfig(providers=["open_websearch", "tavily"])
    assert "tavily" not in build_registry(search_config)
    assert "tavily" not in build_fetch_registry(FetchConfig(providers=["tavily"]), search_config)


def test_agent_search_and_fetch_schema(tmp_path):
    from syvrio.backend.infra.config import ChatConfig
    from syvrio.backend.modules.chat.service.tools import build_tools
    from syvrio.backend.modules.memory import MemoryService
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        chat=ChatConfig(),
        search=SearchConfig(enabled=True),
        fetch=FetchConfig(),
    )
    service = MemoryService(config)
    service.initialize_files()
    session = SessionStore(config.vault).create()
    tools = build_tools(service, session, config=service.config)

    schemas = {schema["function"]["name"]: schema["function"] for schema in tools.schemas()}
    assert "search" in schemas and "fetch_web" in schemas
    fetch_params = schemas["fetch_web"]["parameters"]
    assert set(fetch_params["properties"]) == {"url", "max_chars"}
    assert "default" not in fetch_params["properties"]["max_chars"]
    assert "maximum" not in fetch_params["properties"]["max_chars"]
    assert fetch_params["required"] == ["url"]
