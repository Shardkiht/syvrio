"""LLM 首选 Provider 的离线回归：优先级、回退、供应商暂停与缓存隔离。"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.modules.search.models import (
    ProviderError,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.repo.cache import SearchCache
from syvrio.backend.modules.search.repo.pauses import ProviderPauses
from syvrio.backend.modules.search.service.router import SearchRouter

pytestmark = pytest.mark.search


class _Provider:
    capabilities = {"search"}

    def __init__(self, name, results=None, error=None):
        self.name = name
        self.results = list(results or [])
        self.error = error
        self.calls: list[SearchQuery] = []

    def search(self, query):
        self.calls.append(query)
        if self.error is not None:
            raise self.error
        return list(self.results)


def _strong(name: str, url: str) -> SearchResult:
    return SearchResult("Tibo roadmap", url, "details", None, name)


def _cache(tmp_path) -> SearchCache:
    return SearchCache(vault_paths(tmp_path / "vault"), 60)


def test_explicit_engine_skips_providers_that_cannot_select_it():
    generic = _Provider("generic", [_strong("generic", "https://example.com/ignored")])

    class Selectable(_Provider):
        capabilities = {"search", "engines"}

    selectable = Selectable("selectable", [_strong("selectable", "https://example.com/actual")])
    router = SearchRouter({"generic": generic, "selectable": selectable})
    result = router.search(SearchQuery("tibo", engines=("bing",)))
    assert not generic.calls
    assert result.attempted == ["selectable"]
    assert [(item.provider, item.engine) for item in result.results] == [("selectable", "bing")]

    unavailable = router.search(
        SearchQuery("tibo", engines=("bing",), strategy="strict", providers=("generic",))
    )
    assert not generic.calls and not unavailable.results
    assert unavailable.failed[0].kind == "unsupported_engine"


def test_requested_provider_cannot_bypass_official_pause(tmp_path):
    limited = _Provider("searxng", [_strong("searxng", "https://example.com/limited")])
    backup = _Provider("anysearch", [_strong("anysearch", "https://example.com/a")])
    pauses = ProviderPauses(vault_paths(tmp_path / "vault"))
    pauses.note_error("searxng", ProviderError("searxng", "quota", "empty", pause_reason="empty"))
    router = SearchRouter(
        {"searxng": limited, "anysearch": backup},
        order=["anysearch", "searxng"],
        provider_pauses=pauses,
    )
    outcome = router.search(SearchQuery("tibo", providers=("searxng",)))
    assert not limited.calls
    assert backup.calls
    assert outcome.provider == "anysearch"
    assert any(item.kind == "quota" for item in outcome.failed)


def test_requested_provider_respects_global_request_budget():
    weak = _Provider("searxng", [SearchResult("Unrelated", "https://example.com/w", "")])
    strong = _Provider("anysearch", [_strong("anysearch", "https://example.com/a")])
    router = SearchRouter(
        {"searxng": weak, "anysearch": strong},
        order=["anysearch", "searxng"],
        max_requests=1,
    )
    outcome = router.search(SearchQuery("tibo", providers=("searxng",)))
    assert len(weak.calls) == 1 and not strong.calls
    assert any(item.kind == "budget_exhausted" for item in outcome.failed)


def test_requested_provider_does_not_confuse_upstream_search_engine():
    class EngineProvider(_Provider):
        capabilities = {"search", "engines"}

    provider = EngineProvider("searxng", [_strong("searxng", "https://example.com/a")])
    router = SearchRouter({"searxng": provider}, order=["searxng"])
    outcome = router.search(SearchQuery("tibo", engines=("baidu",), providers=("searxng",)))
    assert outcome.results
    assert provider.calls[0].engines == ("baidu",)


def test_compare_dedupes_same_page_and_does_not_claim_independent_sources():
    first = _Provider("searxng", [_strong("searxng", "https://www.example.com/a?utm_source=x")])
    second = _Provider("anysearch", [_strong("anysearch", "https://example.com/a")])
    router = SearchRouter(
        {"searxng": first, "anysearch": second},
        order=["searxng", "anysearch"],
    )
    outcome = router.search(SearchQuery("tibo", strategy="compare"))
    assert first.calls and second.calls
    assert len(outcome.results) == 1
    assert "同一页面" in outcome.hint and "不构成独立证据" in outcome.hint


def test_strict_only_calls_explicitly_selected_providers():
    first = _Provider("first", [_strong("first", "https://example.com/1")])
    second = _Provider("second", [_strong("second", "https://example.com/2")])
    third = _Provider("third", [_strong("third", "https://example.com/3")])
    router = SearchRouter(
        {"first": first, "second": second, "third": third},
        order=["first", "second", "third"],
    )
    outcome = router.search(SearchQuery("tibo", providers=("second",), strategy="strict"))
    assert outcome.provider == "second"
    assert outcome.attempted == ["second"]
    assert not first.calls and not third.calls


def test_compare_budget_truncation_is_not_cached(tmp_path):
    first = _Provider("searxng", [_strong("searxng", "https://example.com/s")])
    second = _Provider("anysearch", [_strong("anysearch", "https://example.com/a")])
    router = SearchRouter(
        {"searxng": first, "anysearch": second},
        order=["searxng", "anysearch"],
        cache=_cache(tmp_path),
        max_requests=1,
    )
    first_outcome = router.search(
        SearchQuery("tibo", providers=("searxng", "anysearch"), strategy="compare")
    )
    assert "交叉验证未完成" in first_outcome.hint
    assert first_outcome.verification == "incomplete"

    second_outcome = router.search(
        SearchQuery("tibo", providers=("searxng", "anysearch"), strategy="compare")
    )
    assert second_outcome.cached is False
    assert len(first.calls) == 2 and not second.calls


def test_compare_truncation_keeps_actual_contributor_verification(tmp_path):
    first = _Provider(
        "searxng",
        [SearchResult("Unrelated page", "https://example.com/s", "tibo", None, "searxng")],
    )
    second = _Provider(
        "anysearch",
        [SearchResult("Unrelated page", "https://example.com/a", "tibo", None, "anysearch")],
    )
    third = _Provider(
        "tavily",
        [SearchResult("Unrelated page", "https://example.com/t", "tibo", None, "tavily")],
    )
    router = SearchRouter(
        {"searxng": first, "anysearch": second, "tavily": third},
        order=["searxng", "anysearch", "tavily"],
        cache=_cache(tmp_path),
        max_requests=2,
    )
    outcome = router.search(SearchQuery("tibo codex", strategy="compare"))

    assert outcome.verification == "complete"
    assert outcome.cached is False
    assert "交叉验证：已合并 2 家" in outcome.hint
    assert len(first.calls) == 1 and len(second.calls) == 1 and not third.calls

    router.search(SearchQuery("tibo codex", strategy="compare"))
    assert len(first.calls) == 2


def test_compare_cache_restores_verification_state(tmp_path):
    first = _Provider("searxng", [_strong("searxng", "https://example.com/s")])
    second = _Provider("anysearch", [_strong("anysearch", "https://example.com/a")])
    router = SearchRouter(
        {"searxng": first, "anysearch": second},
        order=["searxng", "anysearch"],
        cache=_cache(tmp_path),
    )
    first_outcome = router.search(SearchQuery("tibo", strategy="compare"))
    cached = router.search(SearchQuery("tibo", strategy="compare"))
    assert cached.cached is True
    assert cached.verification == "complete"
    assert cached.attempted == first_outcome.attempted == ["searxng", "anysearch"]
    assert "交叉验证：已合并 2 家" in cached.hint
    assert len(first.calls) == 1 and len(second.calls) == 1

    only = _Provider("searxng", [_strong("searxng", "https://example.com/solo")])
    empty = _Provider("anysearch", [])
    incomplete_router = SearchRouter(
        {"searxng": only, "anysearch": empty},
        order=["searxng", "anysearch"],
        cache=SearchCache(vault_paths(tmp_path / "incomplete"), 60),
    )
    inc_first = incomplete_router.search(SearchQuery("tibo-incomplete", strategy="compare"))
    assert inc_first.verification == "incomplete"
    assert len(only.calls) == 1 and len(empty.calls) == 1
    inc_cached = incomplete_router.search(SearchQuery("tibo-incomplete", strategy="compare"))
    assert inc_cached.cached is True
    assert inc_cached.verification == "incomplete"
    assert "交叉验证未完成：仅 1 家" in inc_cached.hint
    assert inc_cached.results
