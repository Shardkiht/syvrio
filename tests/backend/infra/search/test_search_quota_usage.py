"""本机实耗计数：云端请求按供应商、类型与月份归档，缓存命中与本地供应商不计。"""

from __future__ import annotations

import pytest

from syvrio.backend.modules.search.models import (
    FetchResult,
    ProviderError,
    ProviderErrorKind,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.repo import usage as usage_module
from syvrio.backend.modules.search.repo.cache import SearchCache
from syvrio.backend.modules.search.repo.usage import usage_month
from syvrio.backend.modules.search.service.fetch_router import FetchRouter
from syvrio.backend.modules.search.service.router import SearchRouter
from tests.support.search_settings import NOW, Rig, guard_network

pytestmark = pytest.mark.search

RESULTS = [
    SearchResult(f"title {index}", f"https://example.com/{index}", f"snippet {index}")
    for index in range(3)
]
PAGE = FetchResult(
    "https://example.com", "https://example.com", "Example", "正文" * 200, content_kind="page"
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """不出网，避免真实网络访问。"""
    guard_network(monkeypatch)


class FakeProvider:
    """按脚本返回或抛错的最小供应商，并记录真实调用次数。"""

    def __init__(self, name: str, *, result=None, error: Exception | None = None) -> None:
        self.name = name
        self.capabilities = {"search", "fetch"}
        self.result = result
        self.error = error
        self.calls = 0

    def search(self, _query: SearchQuery):
        return self._call()

    def fetch(self, _query):
        return self._call()

    def _call(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


def test_search_counts_each_real_cloud_request_including_failures(tmp_path):
    rig = Rig(tmp_path)
    # 真实适配器抛出的错误带着自己的供应商名；失败清单按它归档。
    providers = {
        "tavily": FakeProvider(
            "tavily", error=ProviderError("tavily", ProviderErrorKind.TIMEOUT, "t")
        ),
        "exa": FakeProvider("exa", error=ProviderError("exa", ProviderErrorKind.TIMEOUT, "t")),
        "open_websearch": FakeProvider("open_websearch", result=RESULTS),
    }
    router = SearchRouter(providers, order=list(providers), usage=rig.usage)

    outcome = router.search(SearchQuery("usage counting"))

    assert outcome.provider == "open_websearch"
    assert [item.provider for item in outcome.failed] == ["tavily", "exa"]
    # 云端每发一次请求计一次，失败也算；本地与自托管供应商不计。
    assert rig.usage.month() == {("tavily", "search"): 1, ("exa", "search"): 1}


def test_a_cache_hit_is_not_counted_as_a_request(tmp_path):
    rig = Rig(tmp_path)
    tavily = FakeProvider("tavily", result=RESULTS)
    cache = SearchCache(rig.config.paths(rig.path), ttl=600, clock=lambda: rig.now)
    router = SearchRouter({"tavily": tavily}, order=["tavily"], cache=cache, usage=rig.usage)

    first = router.search(SearchQuery("cache hit counting"))
    second = router.search(SearchQuery("cache hit counting"))

    assert (first.cached, second.cached, tavily.calls) == (False, True, 1)
    assert rig.usage.month() == {("tavily", "search"): 1}


def test_fetch_counts_each_real_cloud_request_but_not_local_ones(tmp_path, monkeypatch):
    # 抓取入口会先解析主机名做公网校验；固定解析结果，保证完全离线。
    monkeypatch.setattr(
        "socket.getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))]
    )
    rig = Rig(tmp_path)
    down = ProviderError("tavily", ProviderErrorKind.UNAVAILABLE, "down")
    providers = {
        "tavily": FakeProvider("tavily", error=down),
        "open_websearch": FakeProvider("open_websearch", result=PAGE),
    }
    router = FetchRouter(providers, order=list(providers), usage=rig.usage)

    result = router.fetch("https://example.com")

    assert result.provider == "open_websearch"
    assert rig.usage.month() == {("tavily", "fetch"): 1}


def test_usage_is_grouped_by_provider_kind_and_month(tmp_path):
    rig = Rig(tmp_path)
    rig.usage.note("tavily", "search")
    rig.usage.note("tavily", "search")
    rig.usage.note("exa", "fetch")
    rig.now += 40 * 24 * 3600
    assert rig.usage.month() == {}
    assert rig.usage.month(usage_month(NOW)) == {("tavily", "search"): 2, ("exa", "fetch"): 1}


def test_a_failed_count_never_breaks_the_call_it_belongs_to(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    degraded = []
    monkeypatch.setattr(
        usage_module, "record_once", lambda event, exc: degraded.append((event, type(exc).__name__))
    )

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(usage_module, "transaction", broken)
    rig.usage.note("tavily", "search")
    assert degraded == [("degraded.search_usage_count", "OSError")]
