from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

from syvrio.backend.modules.chat.service.network_tools import SEARCH_NOTICE, register_network_tools
from syvrio.backend.modules.chat.service.registry import ToolRegistry
from syvrio.backend.modules.search.models import FetchResult, ProviderError, SearchResult
from syvrio.backend.modules.search.repo.pauses import ProviderPauses
from syvrio.backend.modules.search.service.fetch_router import FetchRouter
from syvrio.backend.modules.search.service.router import SearchRouter


@pytest.mark.parametrize("tool", ["search", "fetch_web"])
@pytest.mark.parametrize("fallback", [True, False])
def test_model_and_tool_display_receive_quota_notice(service, tool, fallback):
    url = "https://1.1.1.1/sample"
    error = ProviderError("exa", "quota", "NO_MORE_CREDITS", pause_reason="NO_MORE_CREDITS")
    exhausted = Mock(capabilities={"search", "fetch"})
    exhausted.search.side_effect = exhausted.fetch.side_effect = error
    providers = {"exa": exhausted}
    if fallback:
        available = Mock(capabilities={"search", "fetch"}, last_partial_failures=[])
        available.search.return_value = [SearchResult("Synthetic report", url, "Synthetic report")]
        available.fetch.return_value = FetchResult(url, url, "Synthetic report", "Content")
        providers["backup"] = available
    pauses = ProviderPauses(service.paths)
    registry = ToolRegistry()
    register_network_tools(
        registry,
        service.config.search,
        service.config.fetch,
        service.paths,
        5,
        SearchRouter(providers, provider_pauses=pauses),
        FetchRouter(providers, provider_pauses=pauses),
    )
    args = {"query": "Synthetic report"} if tool == "search" else {"url": url}
    outcome = registry.execute(tool, args)
    payload = json.loads(outcome.content.removeprefix(SEARCH_NOTICE + "\n"))
    assert outcome.ok is fallback
    assert payload["quota_exhausted"] == ["exa"]
    assert "Quota exhausted: exa" in outcome.display
    if fallback:
        assert payload["provider"] == "backup"
    schema = next(
        item["function"] for item in registry.schemas() if item["function"]["name"] == tool
    )
    assert "quota_exhausted" in schema["description"]


def test_network_search_tool_accepts_and_forwards_objective(service):
    from syvrio.backend.modules.search import (
        SEARCH_OBJECTIVE_DESCRIPTION,
        SEARCH_QUERY_DESCRIPTION,
    )
    from syvrio.backend.modules.search.models import SearchQuery

    captured: list[SearchQuery] = []

    class Provider:
        capabilities = {"search"}

        def search(self, query: SearchQuery):
            captured.append(query)
            return [SearchResult("Synthetic report", "https://example.com", "Synthetic report")]

    registry = ToolRegistry()
    register_network_tools(
        registry,
        service.config.search,
        service.config.fetch,
        service.paths,
        5,
        SearchRouter({"open_websearch": Provider()}),
        FetchRouter({}),
    )
    schema = next(
        item["function"] for item in registry.schemas() if item["function"]["name"] == "search"
    )
    properties = schema["parameters"]["properties"]
    assert properties["query"]["description"] == SEARCH_QUERY_DESCRIPTION
    assert properties["objective"] == {
        "type": "string",
        "description": SEARCH_OBJECTIVE_DESCRIPTION,
    }

    outcome = registry.execute("search", {"query": "Synthetic report", "objective": " 完整问题 "})
    assert outcome.ok is True
    assert captured[-1].objective == "完整问题"

    empty = registry.execute("search", {"query": "Synthetic report", "objective": None})
    assert empty.ok is True
    assert captured[-1].objective == ""


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080/admin",
        "http://[64:ff9b::7f00:1]/",
        "http://[2002:7f00:1::]/",
        "https://example.com\\@127.0.0.1/",
        "https://example.com/a\nb",
        "https://user:pass@example.com/",
    ],
)
def test_fetch_web_tool_rejects_ssrf_and_ambiguous_urls(service, url):
    class NeverFetch:
        capabilities = {"fetch"}

        def fetch(self, query):
            raise AssertionError("provider must not be called for rejected URLs")

    registry = ToolRegistry()
    register_network_tools(
        registry,
        service.config.search,
        service.config.fetch,
        service.paths,
        5,
        SearchRouter({}),
        FetchRouter({"fake": NeverFetch()}),
    )

    outcome = registry.execute("fetch_web", {"url": url})

    assert outcome.ok is False
