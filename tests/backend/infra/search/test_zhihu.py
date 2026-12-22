"""知乎搜索与额度适配：MockTransport 回归，不发起真实请求。"""

from __future__ import annotations

import httpx
import pytest

from syvrio.backend.infra.config import SearchConfig
from syvrio.backend.modules.search.models import ProviderError, ProviderErrorKind, SearchQuery
from syvrio.backend.modules.search.service.providers.zhihu import (
    ZhihuGlobalSearchProvider,
    ZhihuQuota,
    ZhihuSearchProvider,
)
from syvrio.backend.modules.search.service.router import build_registry

pytestmark = pytest.mark.search

KEY = "synthetic-zhihu-key"


def factory(handler):
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    ("provider_cls", "path", "limit"),
    [
        (ZhihuSearchProvider, "/api/v1/content/zhihu_search", 10),
        (ZhihuGlobalSearchProvider, "/api/v1/content/global_search", 20),
    ],
)
def test_zhihu_keyword_provider_ignores_objective(provider_cls, path, limit):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"Code": 0, "Data": {"Items": []}})

    provider = provider_cls(KEY, client_factory=factory(handler))
    provider.search(SearchQuery("中文 query", objective="一个完整的自然语言问题？", limit=100))
    assert seen[0].url.path == path
    assert dict(seen[0].url.params) == {"Query": "中文 query", "Count": str(limit)}


@pytest.mark.parametrize(
    ("provider_cls", "path", "limit"),
    [
        (ZhihuSearchProvider, "/api/v1/content/zhihu_search", 10),
        (ZhihuGlobalSearchProvider, "/api/v1/content/global_search", 20),
    ],
)
def test_search_request_and_response(provider_cls, path, limit):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "Code": 0,
                "Data": {
                    "Items": [
                        {
                            "Title": "合成标题",
                            "Url": "https://example.com/article",
                            "ContentText": "含<em>高亮</em>的摘要",
                            "EditTime": 1758470400,
                        },
                        {"Title": "无链接"},
                    ]
                },
            },
        )

    provider = provider_cls(KEY, client_factory=factory(handler))
    results = provider.search(SearchQuery("中文 & query", limit=100))
    assert len(results) == 1
    assert results[0].snippet == "含高亮的摘要"
    assert results[0].published == "2025-09-21T16:00:00+00:00"
    assert results[0].provider == provider.name
    assert seen[0].url.path == path
    assert dict(seen[0].url.params) == {"Query": "中文 & query", "Count": str(limit)}
    assert seen[0].headers["Authorization"] == f"Bearer {KEY}"
    assert seen[0].headers["X-Request-Timestamp"].isdigit()
    assert provider.capabilities == {"search"}


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (20001, ProviderErrorKind.AUTH),
        (30001, ProviderErrorKind.RATE_LIMIT),
        (30002, ProviderErrorKind.QUOTA),
    ],
)
def test_business_errors_are_not_empty_results(code, kind):
    provider = ZhihuSearchProvider(
        KEY,
        client_factory=factory(
            lambda _: httpx.Response(200, json={"Code": code, "Message": "secret"})
        ),
    )
    with pytest.raises(ProviderError) as caught:
        provider.search(SearchQuery("test"))
    assert caught.value.kind == kind
    assert caught.value.provider == "zhihu"
    assert "secret" not in str(caught.value)
    if code == 30002:
        assert caught.value.pause_reason == "quota_exhausted"


@pytest.mark.parametrize("provider_cls", [ZhihuSearchProvider, ZhihuGlobalSearchProvider])
def test_malformed_items_fail(provider_cls):
    provider = provider_cls(
        KEY,
        client_factory=factory(
            lambda _: httpx.Response(200, json={"Code": 0, "Data": {"Items": {}}})
        ),
    )
    with pytest.raises(ProviderError) as caught:
        provider.search(SearchQuery("test"))
    assert caught.value.kind == ProviderErrorKind.BAD_RESPONSE


def test_quota_reports_the_shared_pool_without_summing():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "Code": 0,
                "Data": [
                    # 两个 APIID 共用同一个 5000 池，分别返回相同的读数。
                    {"APIID": "zhihu_search", "TotalQuota": 5000, "RemainingQuota": 4998},
                    {"APIID": "global_search", "TotalQuota": 5000, "RemainingQuota": 4998},
                ],
            },
        )

    source = ZhihuQuota(lambda _: KEY, client_factory=factory(handler), clock=lambda: 1758470400)
    snapshot = source.quota()
    assert snapshot.provider == "zhihu"
    # 共享池只取一份：5000 / 4998，而不是相加后的 10000 / 9996。
    assert snapshot.limit == 5000
    assert snapshot.remaining == 4998
    assert snapshot.window == "daily"
    assert dict(seen[0].url.params) == {"APIIDs": "zhihu_search,global_search"}


def test_quota_missing_pool_fails():
    source = ZhihuQuota(
        lambda _: KEY,
        client_factory=factory(
            lambda _: httpx.Response(200, json={"Code": 0, "Data": [{"APIID": "zhihu_search"}]})
        ),
    )
    with pytest.raises(ProviderError) as caught:
        source.quota()
    assert caught.value.kind == ProviderErrorKind.BAD_RESPONSE


def test_quota_requires_key_without_request():
    def handler(_):
        raise AssertionError("没有 Key 时不应请求")

    with pytest.raises(ProviderError) as caught:
        ZhihuQuota(lambda _: "", client_factory=factory(handler)).quota()
    assert caught.value.kind == ProviderErrorKind.AUTH


def test_registry_registers_both_zhihu_modes(isolate_llm_credentials):
    isolate_llm_credentials["ZHIHU_ACCESS_SECRET"] = KEY
    config = SearchConfig()
    config.providers = ["zhihu", "zhihu_global"]
    registry = build_registry(config)
    assert set(registry) == {"zhihu", "zhihu_global"}


def test_registry_skips_zhihu_without_key():
    config = SearchConfig()
    config.providers = ["zhihu", "zhihu_global"]
    assert build_registry(config, lambda _: "") == {}


def test_error_details_never_include_key():
    provider = ZhihuSearchProvider(
        KEY, client_factory=factory(lambda _: httpx.Response(401, json={"Code": 20001}))
    )
    with pytest.raises(ProviderError) as caught:
        provider.search(SearchQuery("test"))
    assert KEY not in str(caught.value)
