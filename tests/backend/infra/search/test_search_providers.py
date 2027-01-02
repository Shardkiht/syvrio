"""多厂商搜索 Provider 适配测试（任务卡 02-08）。

全部走 httpx.MockTransport，不发真实网络请求；Key 一律用占位字符串。
"""

from __future__ import annotations

import json

import httpx
import pytest

from syvrio.backend.infra.config import FetchConfig, SearchConfig
from syvrio.backend.modules.search.models import (
    FetchQuery,
    ProviderError,
    ProviderErrorKind,
    SearchQuery,
)
from syvrio.backend.modules.search.service.fetch_router import build_fetch_registry
from syvrio.backend.modules.search.service.http_client import JsonApiClient
from syvrio.backend.modules.search.service.providers.exa import ExaFetchProvider, ExaSearchProvider
from syvrio.backend.modules.search.service.providers.tavily import (
    TavilyFetchProvider,
    TavilySearchProvider,
)
from syvrio.backend.modules.search.service.providers.you import YouFetchProvider, YouSearchProvider
from syvrio.backend.modules.search.service.router import build_registry

pytestmark = pytest.mark.search

KEY = "test-key-placeholder"
URL = "https://example.com/a"


def mock_factory(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def make(provider_cls, handler, **kwargs):
    return provider_cls(KEY, client_factory=lambda: mock_factory(handler), **kwargs)


def capture(handler):
    """包装 handler，记录收到的请求。"""
    requests: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    return wrapped, requests


# ---------- 卡 02：registry 最小扩展 ----------


def test_registry_gates_providers_by_key_and_ignores_unknown_names(isolate_llm_credentials):
    assert set(build_registry(SearchConfig())) == {"open_websearch"}
    assert set(build_registry(SearchConfig(providers=["open_websearch", "not_a_provider"]))) == {
        "open_websearch"
    }

    # 环境变量不是凭据来源：未在凭据库登记时跳过外部供应商。
    config = SearchConfig(providers=["open_websearch", "tavily"])
    assert set(build_registry(config)) == {"open_websearch"}

    isolate_llm_credentials["TAVILY_API_KEY"] = KEY
    registry = build_registry(SearchConfig(providers=["tavily"]))
    assert set(registry) == {"tavily"}
    assert registry["tavily"].name == "tavily"


# ---------- 卡 03：共用 HTTP 客户端 ----------


def _client(handler, **kwargs) -> JsonApiClient:
    return JsonApiClient(
        "probe",
        "https://api.example.com",
        client_factory=lambda: mock_factory(handler),
        **kwargs,
    )


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, ProviderErrorKind.AUTH),
        (403, ProviderErrorKind.AUTH),
        (402, ProviderErrorKind.QUOTA),
        (429, ProviderErrorKind.RATE_LIMIT),
        (500, ProviderErrorKind.UNAVAILABLE),
        # 非 2xx 一律失败：400/404/408/422 与 3xx 重定向不得当成功响应返回。
        (308, ProviderErrorKind.BAD_RESPONSE),
        (400, ProviderErrorKind.BAD_RESPONSE),
        (404, ProviderErrorKind.BAD_RESPONSE),
        (408, ProviderErrorKind.BAD_RESPONSE),
        (422, ProviderErrorKind.BAD_RESPONSE),
        (418, ProviderErrorKind.BAD_RESPONSE),
    ],
)
def test_status_codes_map_to_failure_kinds_without_leaking_body(status, kind):
    client = _client(lambda request: httpx.Response(status, json={"secret": "x"}))
    with pytest.raises(ProviderError) as caught:
        client.post_json("/x", {}, {})
    assert caught.value.kind == kind
    # 不把上游响应体带进异常（可能包含不该进会话的内容）。
    assert "secret" not in caught.value.detail


@pytest.mark.parametrize("status", [200, 201, 204])
def test_2xx_status_returned_as_success(status):
    response = _client(lambda request: httpx.Response(status, json={})).post_json("/x", {}, {})
    assert response.status_code == status


def test_api_key_never_appears_in_error_details():
    client = _client(lambda request: httpx.Response(401, json={}))
    with pytest.raises(ProviderError) as caught:
        client.post_json("/x", {}, {"Authorization": f"Bearer {KEY}"})
    assert KEY not in str(caught.value) and KEY not in caught.value.detail


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (httpx.ConnectError, ProviderErrorKind.NETWORK),
        (httpx.ReadTimeout, ProviderErrorKind.TIMEOUT),
    ],
)
def test_network_and_timeout_errors_are_distinguished(error, kind):
    def handler(request):
        raise error("boom", request=request)

    with pytest.raises(ProviderError) as caught:
        _client(handler).post_json("/x", {}, {})
    assert caught.value.kind == kind


def test_malformed_json_is_bad_response():
    client = _client(lambda request: httpx.Response(200, text="not-json"))
    with pytest.raises(ProviderError) as caught:
        client.parse_json(client.post_json("/x", {}, {}))
    assert caught.value.kind == ProviderErrorKind.BAD_RESPONSE


def test_effective_timeout_takes_minimum():
    client = JsonApiClient("probe", "https://api.example.com", timeout=10.0)
    assert client.effective_timeout(None) is None
    assert client.effective_timeout(25.0) == 10.0
    assert client.effective_timeout(2.0) == 2.0


# ---------- 卡 05：Tavily Search ----------


def test_tavily_request_shape_and_result_mapping():
    sent, requests = capture(
        lambda request: httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Tibo latest updates",
                        "url": URL,
                        "content": "announcement body",
                        "score": 0.9,
                        "published_date": "2026-10-29",
                    },
                    {"url": "https://example.com/b"},
                ]
            },
        )
    )
    provider = make(TavilySearchProvider, sent)
    results = provider.search(SearchQuery("Tibo latest updates", limit=10))
    assert [item.url for item in results] == [URL, "https://example.com/b"]
    assert results[0].snippet == "announcement body"
    assert results[0].published == "2026-10-29"
    assert results[0].provider == "tavily"
    body = json.loads(requests[0].content)
    # 免费优先：Basic 深度 + 不自动升级 + 关闭一切附加计费项。
    assert body == {
        "query": "Tibo latest updates",
        "search_depth": "basic",
        "max_results": 10,
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
        "auto_parameters": False,
        "include_usage": True,
    }
    assert requests[0].headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    ("provider_cls", "payload"),
    [
        (TavilySearchProvider, {"response_time": 0.1}),
        (TavilySearchProvider, {"results": []}),
        (ExaSearchProvider, {"results": []}),
        (YouSearchProvider, {"results": {}}),
        (YouSearchProvider, {"results": {"web": []}}),
    ],
)
def test_search_missing_results_is_empty(provider_cls, payload):
    sent, _ = capture(lambda request: httpx.Response(200, json=payload))
    assert make(provider_cls, sent).search(SearchQuery("q")) == []


@pytest.mark.parametrize(
    ("provider_cls", "payload"),
    [
        (TavilySearchProvider, {"results": []}),
        (ExaSearchProvider, {"results": []}),
        (YouSearchProvider, {"results": {"web": []}}),
    ],
)
def test_natural_providers_prefer_objective_and_fall_back_to_query(provider_cls, payload):
    sent, requests = capture(lambda request: httpx.Response(200, json=payload))
    provider = make(provider_cls, sent)

    provider.search(SearchQuery("short keywords", objective="  完整自然语言问题  "))
    provider.search(SearchQuery("short keywords"))
    provider.search(SearchQuery("short keywords", objective="   "))

    assert [json.loads(item.content)["query"] for item in requests] == [
        "完整自然语言问题",
        "short keywords",
        "short keywords",
    ]


# ---------- 卡 06：Exa Search（固定 auto） ----------


def test_exa_fixed_auto_request_and_snippet_fallback():
    sent, requests = capture(
        lambda request: httpx.Response(
            200,
            json={
                "requestId": "rid",
                "results": [
                    {
                        "title": "Exa result",
                        "url": URL,
                        "publishedDate": "2026-10-01",
                        "summary": "总结内容",
                    },
                    {
                        "title": "No summary",
                        "url": "https://example.com/b",
                        "highlights": ["高亮片段", "another"],
                    },
                    {"title": "Text only", "url": "https://example.com/c", "text": "x" * 600},
                    {"title": "No snippet", "url": "https://example.com/d"},
                ],
            },
        )
    )
    provider = make(ExaSearchProvider, sent)
    results = provider.search(SearchQuery("Tibo latest updates", limit=10))
    assert [item.snippet for item in results] == [
        "总结内容",
        "高亮片段\n\nanother",
        "x" * 600,
        "",
    ]
    assert results[0].published == "2026-10-01"
    # 隐式正文抓取是额外计费项：请求体里不允许出现 contents/livecrawl 类参数。
    body = json.loads(requests[0].content)
    assert body == {"query": "Tibo latest updates", "type": "auto", "numResults": 10}
    assert requests[0].headers["x-api-key"] == KEY


# ---------- 卡 07：You.com Search ----------


def test_you_request_header_and_web_mapping():
    sent, requests = capture(
        lambda request: httpx.Response(
            200,
            json={
                "results": {
                    "web": [
                        {
                            "title": "Tibo news",
                            "url": URL,
                            "description": "full description",
                        },
                        {
                            "title": "Snippet only",
                            "url": "https://example.com/b",
                            "snippets": ["first snippet", "second"],
                        },
                        {"title": "No text", "url": "https://example.com/c"},
                    ]
                }
            },
        )
    )
    provider = make(YouSearchProvider, sent)
    results = provider.search(SearchQuery("Tibo latest news", limit=10))
    assert [item.snippet for item in results] == ["full description", "first snippet\n\nsecond", ""]
    # 日期字段未经真实响应核实：published 保持未知，不猜。
    assert all(item.published is None for item in results)
    assert all(item.provider == "you" for item in results)
    request = requests[0]
    assert request.headers["x-api-key"] == KEY
    assert "authorization" not in request.headers
    # 不发送 livecrawl/extraction_mode 等会产生抓取计费的参数。
    assert json.loads(request.content) == {"query": "Tibo latest news", "count": 10}


# ---------- 卡 10A/B/C：Fetch 适配 ----------


def test_tavily_fetch_request_and_mapping():
    sent, requests = capture(
        lambda request: httpx.Response(
            200,
            json={
                "results": [{"url": URL, "raw_content": "正文内容" * 10}],
                "failed_results": [],
            },
        )
    )
    provider = make(TavilyFetchProvider, sent)
    result = provider.fetch(FetchQuery(URL, 4000))

    request = requests[0]
    assert request.url.path == "/extract"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {"urls": [URL]}
    assert (result.url, result.final_url, result.content, result.truncated) == (
        URL,
        URL,
        "正文内容" * 10,
        False,
    )


def test_tavily_fetch_empty_results_reports_failed_reason_without_key():
    sent, _ = capture(
        lambda request: httpx.Response(
            200,
            json={
                "results": [],
                "failed_results": [{"url": URL, "error": "blocked"}],
            },
        )
    )
    provider = make(TavilyFetchProvider, sent)
    with pytest.raises(ProviderError) as caught:
        provider.fetch(FetchQuery(URL, 4000))
    assert caught.value.kind == ProviderErrorKind.BAD_RESPONSE
    assert "blocked" in caught.value.detail and KEY not in caught.value.detail


def test_exa_fetch_request_and_mapping():
    sent, requests = capture(
        lambda request: httpx.Response(
            200,
            json={
                "results": [{"title": "Example Page", "url": URL, "text": "正文内容" * 10}],
                "statuses": [{"id": URL, "status": "success"}],
            },
        )
    )
    provider = make(ExaFetchProvider, sent)
    result = provider.fetch(FetchQuery(URL, 4000))

    request = requests[0]
    assert request.url.path == "/contents"
    assert request.headers["x-api-key"] == KEY
    # 不请求 summary/highlights/livecrawl 等付费附加项。
    assert json.loads(request.content) == {"urls": [URL], "text": True}
    assert result.title == "Example Page"
    assert result.final_url == URL
    assert result.content == "正文内容" * 10
    assert result.truncated is False


def test_you_fetch_request_and_mapping():
    sent, requests = capture(
        lambda request: httpx.Response(
            200,
            json=[{"url": URL, "title": "Example Page", "markdown": "正文内容" * 10}],
        )
    )
    provider = make(YouFetchProvider, sent)
    result = provider.fetch(FetchQuery(URL, 4000))

    request = requests[0]
    assert request.url.path == "/v1/contents"
    assert request.headers["x-api-key"] == KEY
    # 不启用 livecrawl，也不请求 html 格式。
    assert json.loads(request.content) == {"urls": [URL], "formats": ["markdown"]}
    assert result.title == "Example Page"
    assert result.final_url == URL
    assert result.content == "正文内容" * 10
    assert result.truncated is False


@pytest.mark.parametrize(
    ("provider_cls", "response"),
    [
        (TavilyFetchProvider, lambda text: {"results": [{"url": URL, "raw_content": text}]}),
        (ExaFetchProvider, lambda text: {"results": [{"url": URL, "text": text}]}),
        (YouFetchProvider, lambda text: [{"url": URL, "markdown": text}]),
    ],
)
def test_fetch_truncates_to_max_chars(provider_cls, response):
    sent, _ = capture(lambda request: httpx.Response(200, json=response("x" * 500)))
    result = make(provider_cls, sent).fetch(FetchQuery(URL, 100))
    assert result.content == "x" * 100 and result.truncated is True


@pytest.mark.parametrize(
    ("provider_cls", "response"),
    [
        (TavilyFetchProvider, {"results": [{"url": URL, "raw_content": ""}]}),
        (ExaFetchProvider, {"results": []}),
        (ExaFetchProvider, {"results": [{"url": URL, "text": ""}]}),
        (YouFetchProvider, [{"url": URL, "markdown": ""}]),
    ],
)
def test_fetch_missing_content_is_error(provider_cls, response):
    sent, _ = capture(lambda request: httpx.Response(200, json=response))
    with pytest.raises(ProviderError) as caught:
        make(provider_cls, sent).fetch(FetchQuery(URL, 4000))
    assert caught.value.kind == ProviderErrorKind.BAD_RESPONSE


def test_fetch_registry_registers_tavily_only_with_api_key(isolate_llm_credentials):
    isolate_llm_credentials["TAVILY_API_KEY"] = KEY
    registry = build_fetch_registry(FetchConfig(providers=["tavily"]), SearchConfig())
    assert "tavily" in registry
    assert "fetch" in registry["tavily"].capabilities

    del isolate_llm_credentials["TAVILY_API_KEY"]
    registry = build_fetch_registry(FetchConfig(providers=["tavily"]), SearchConfig())
    assert "tavily" not in registry


def test_open_websearch_version_is_pinned_across_transports():
    from syvrio.backend.modules.search.service.providers.open_websearch import (
        OPEN_WEBSEARCH_PACKAGE,
        McpStdioTransport,
        OpenWebSearchProvider,
    )

    assert OPEN_WEBSEARCH_PACKAGE == "open-websearch@2.2.0"
    assert McpStdioTransport().args == ("-y", OPEN_WEBSEARCH_PACKAGE)
    provider = OpenWebSearchProvider("http://127.0.0.1:3000", transport="mcp")
    assert provider.transport.args == ("-y", OPEN_WEBSEARCH_PACKAGE)
