from __future__ import annotations

import json
import os
import socket

import httpx
import pytest

from syvrio.backend.entries.mcp.server import build_server
from syvrio.backend.infra.config import (
    ChatConfig,
    Config,
    FetchConfig,
    LLMConfig,
    SearchConfig,
)
from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.modules.chat.service.network_tools import SEARCH_NOTICE
from syvrio.backend.modules.chat.service.tools import build_tools
from syvrio.backend.modules.memory import MemoryService
from syvrio.backend.modules.search import (
    SEARCH_OBJECTIVE_DESCRIPTION,
    SEARCH_QUERY_DESCRIPTION,
)
from syvrio.backend.modules.search.models import (
    FetchQuery,
    FetchResult,
    ProviderError,
    ProviderErrorKind,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.repo.cache import SearchCache
from syvrio.backend.modules.search.service import (
    FetchRouter,
    SearchRouter,
    build_fetch_router,
    build_search_router,
)
from syvrio.backend.modules.search.service import attempts as attempts_module
from syvrio.backend.modules.search.service import base as search_base
from syvrio.backend.modules.search.service import daemon as daemon_module
from syvrio.backend.modules.search.service.base import (
    assert_public_fetch_url,
    normalize_search_engines,
)
from syvrio.backend.modules.search.service.daemon import ensure_daemon
from syvrio.backend.modules.search.service.providers.open_websearch import (
    OPEN_WEBSEARCH_PACKAGE,
    OpenWebSearchProvider,
    subprocess_env,
)
from syvrio.backend.modules.search.service.router import normalize_url
from syvrio.backend.modules.sessions.repo.store import SessionStore

pytestmark = pytest.mark.search


def envelope(results: list[dict], partial: list[dict] | None = None) -> dict:
    return {
        "status": "ok",
        "data": {
            "query": "q",
            "engines": ["bing"],
            "totalResults": len(results),
            "results": results,
            "partialFailures": partial or [],
        },
        "error": None,
        "hint": None,
    }


def raw_result(title: str, url: str, description: str = "") -> dict:
    return {"title": title, "url": url, "description": description}


def mock_provider(handler, timeout: float = 1.0, **kwargs) -> OpenWebSearchProvider:
    return OpenWebSearchProvider(
        "http://127.0.0.1:3000",
        timeout=timeout,
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        **kwargs,
    )


def _dns(answers: list[tuple]) -> list[tuple]:
    return [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 443))
        if ":" not in address
        else (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 443, 0, 0))
        for address in answers
    ]


@pytest.fixture
def public_dns(monkeypatch):
    monkeypatch.setattr(
        search_base.socket, "getaddrinfo", lambda host, port, **kwargs: _dns(["93.184.216.34"])
    )


class FakeProvider:
    name = "fake"
    capabilities = {"search"}

    def __init__(self, results=None, error=None):
        self.results = list(results or [])
        self.error = error
        self.calls = 0
        self.queries: list[SearchQuery] = []

    def search(self, query):
        self.calls += 1
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return list(self.results)


class EngineProvider(FakeProvider):
    capabilities = {"search", "engines"}


class FailingProvider:
    name = "bad"
    capabilities = {"search"}

    def search(self, query):
        raise ProviderError("bad", ProviderErrorKind.TIMEOUT, "slow")


class _FetchOnly:
    """FetchRouter 单测用的最小抓取 provider。"""

    capabilities = {"fetch"}

    def __init__(self, name: str, result=None, error: Exception | None = None):
        self.name = name
        self.result = result
        self.error = error
        self.calls: list[str] = []

    def fetch(self, query):
        self.calls.append(query.url)
        if self.error is not None:
            raise self.error
        return self.result


def _agent_tools(tmp_path, router, **config_kwargs):
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        chat=ChatConfig(),
        search=SearchConfig(enabled=True, **config_kwargs),
    )
    service = MemoryService(config)
    service.initialize_files()
    session = SessionStore(config.vault).create()
    return build_tools(service, session, config=service.config, search_router=router)


# ---------- OpenWebSearch 适配器 ----------


def test_http_provider_maps_fetch_result():
    def handler(request):
        assert request.url.path == "/fetch-web"
        body = json.loads(request.content)
        assert body["url"] == "https://example.com/news"
        assert body["readability"] is True
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "url": "https://example.com/news",
                    "finalUrl": "https://example.com/news/",
                    "title": "News",
                    "content": "发布日期 2026-09-21",
                    "truncated": False,
                    "siteName": "Example",
                },
                "error": None,
                "hint": None,
            },
        )

    result = mock_provider(handler).fetch(FetchQuery("https://example.com/news", 2000))

    assert result.title == "News"
    assert result.final_url == "https://example.com/news/"
    assert result.site_name == "Example"
    assert "2026-09-21" in result.content


def test_http_provider_maps_real_schema():
    provider = mock_provider(
        lambda request: httpx.Response(
            200,
            json=envelope([raw_result("标题", "https://example.com/a", "摘要")]),
        )
    )
    results = provider.search(SearchQuery("查询"))

    assert len(results) == 1
    assert results[0].title == "标题"
    assert results[0].url == "https://example.com/a"
    assert results[0].snippet == "摘要"
    assert results[0].published is None
    assert results[0].provider == "open_websearch"


def test_open_websearch_keyword_provider_ignores_objective():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=envelope([]))

    mock_provider(handler).search(SearchQuery("keyword query", objective="Natural question?"))
    assert bodies[0]["query"] == "keyword query"


def test_search_sends_configured_and_per_query_engines():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=envelope([]))

    provider = mock_provider(handler, engines=["bing", "baidu"])
    provider.search(SearchQuery("q"))
    provider.search(SearchQuery("q", engines=("sogou",)))

    assert bodies[0]["engines"] == ["bing", "baidu"]
    assert bodies[1]["engines"] == ["sogou"]


@pytest.mark.parametrize(
    ("requested", "wire_limit", "article_length"),
    [
        (None, 200_000, 40_000),
        (500, 1000, 750),
        (12_000, 12_000, 15_000),
        (250_000, 200_000, 210_000),
    ],
)
def test_fetch_respects_daemon_protocol_and_optional_preview(requested, wire_limit, article_length):
    seen = {}
    article = "a" * (article_length - 3) + "END"

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["timeout"] = request.extensions.get("timeout")
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "url": "https://example.com/news",
                    "finalUrl": "https://example.com/news",
                    "title": "News",
                    "content": article[:wire_limit],
                    "truncated": len(article) > wire_limit,
                    "siteName": "Example",
                },
                "error": None,
                "hint": None,
            },
        )

    provider = mock_provider(handler, fetch_timeout=12.0)
    page = provider.fetch(FetchQuery("https://example.com/news", requested))

    assert page.content == article[:wire_limit][:requested]
    assert page.truncated == (len(page.content) < len(article))
    assert seen["body"]["maxChars"] == wire_limit
    assert seen["timeout"]["read"] == 12.0


def test_missing_fields_are_tolerated():
    provider = mock_provider(
        lambda request: httpx.Response(
            200,
            json=envelope(
                [
                    {"title": "没有 URL"},
                    {"url": "https://example.com/only-url"},
                    {"title": "正常", "url": "https://example.com/ok", "description": None},
                ]
            ),
        )
    )
    results = provider.search(SearchQuery("q"))

    assert [result.url for result in results] == [
        "https://example.com/only-url",
        "https://example.com/ok",
    ]
    assert results[0].title == "https://example.com/only-url"
    assert results[1].snippet == ""


def test_empty_results():
    provider = mock_provider(lambda request: httpx.Response(200, json=envelope([])))
    assert provider.search(SearchQuery("q")) == []


@pytest.mark.parametrize(
    ("handler", "kind"),
    [
        (
            lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=request)),
            ProviderErrorKind.TIMEOUT,
        ),
        (
            lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused", request=request)),
            ProviderErrorKind.NETWORK,
        ),
        (lambda request: httpx.Response(503, text="down"), ProviderErrorKind.UNAVAILABLE),
        (lambda request: httpx.Response(502), ProviderErrorKind.UNAVAILABLE),
        (
            lambda request: httpx.Response(400, text="query must be a non-empty string\n"),
            ProviderErrorKind.BAD_RESPONSE,
        ),
        (
            lambda request: httpx.Response(
                200,
                json={
                    "status": "error",
                    "data": None,
                    "error": {"code": "engine_error", "message": "boom"},
                },
            ),
            ProviderErrorKind.UNAVAILABLE,
        ),
    ],
)
def test_http_provider_error_classification(handler, kind):
    with pytest.raises(ProviderError) as caught:
        mock_provider(handler).search(SearchQuery("q"))
    assert caught.value.kind is kind


def test_connection_error_mentions_daemon_command():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderError) as caught:
        mock_provider(handler).search(SearchQuery("q"))
    assert caught.value.kind is ProviderErrorKind.NETWORK
    assert "open-websearch" in caught.value.detail


def test_429_retries_once_and_then_reports_rate_limit():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=envelope([raw_result("ok", "https://example.com")]))

    assert len(mock_provider(handler).search(SearchQuery("q"))) == 1
    assert len(calls) == 2

    calls.clear()
    with pytest.raises(ProviderError) as caught:
        mock_provider(
            lambda request: (
                calls.append(request),
                httpx.Response(429, headers={"Retry-After": "0"}),
            )[1]
        ).search(SearchQuery("q"))
    assert caught.value.kind is ProviderErrorKind.RATE_LIMIT
    assert len(calls) == 2


def test_fetch_5xx_surfaces_daemon_error_body():
    def handler(request):
        assert request.url.path == "/fetch-web"
        return httpx.Response(
            502,
            json={
                "status": "error",
                "data": None,
                "error": {
                    "code": "fetch_failed",
                    "message": "timeout of 20000ms exceeded",
                    "retryable": True,
                },
                "hint": "Verify that the target is reachable and retry.",
            },
        )

    with pytest.raises(ProviderError) as caught:
        mock_provider(handler).fetch(FetchQuery("https://example.com/news", 2000))

    detail = caught.value.detail
    assert caught.value.kind is ProviderErrorKind.UNAVAILABLE
    assert "502" in detail
    assert "timeout of 20000ms exceeded" in detail
    assert "Verify that the target is reachable" in detail


# ---------- SSRF 与抓取路由 ----------


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/file",
        "javascript:alert(1)",
        "http://localhost:8080/admin",
        "http://127.0.0.1:8080/admin",
        "http://[::1]/admin",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/",
    ],
)
def test_fetch_url_rejects_non_public_targets(url):
    with pytest.raises(ValueError):
        assert_public_fetch_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://[64:ff9b::7f00:1]/",
        "http://[64:ff9b:1::7f00:1]/",
        "http://[::127.0.0.1]/",
        "http://[2002:7f00:1::]/",
        "http://[2001:0:4136:e378:8000:63bf:3fff:fdd2]/",
        "http://[ff02::1]/",
        "http://[fe80::1]/",
        "http://[::]/",
        "http://240.0.0.1/",
    ],
)
def test_fetch_url_rejects_ipv6_transition_and_special_targets(url):
    with pytest.raises(ValueError, match="private or local"):
        assert_public_fetch_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com\\@127.0.0.1/",
        "https://example.com/a\nb",
        "https://example.com/a\rb",
        "https://example.com/a\tb",
        "https://example.com/a\x00b",
        "https://user:pass@example.com/",
        "https://user@example.com/",
    ],
)
def test_fetch_url_rejects_ambiguous_syntax_and_userinfo(url):
    with pytest.raises(ValueError):
        assert_public_fetch_url(url)


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "fe80::1", "ff02::1"])
def test_broad_fake_ip_config_cannot_allow_special_dns_answers(monkeypatch, address):
    monkeypatch.setenv("FAKE_IP_CIDRS", "0.0.0.0/0,::/0")
    monkeypatch.setattr(
        search_base.socket, "getaddrinfo", lambda host, port, **kwargs: _dns([address])
    )
    with pytest.raises(ValueError, match="non-public"):
        assert_public_fetch_url("https://example.com/")


def test_fetch_url_rejects_private_dns_answer(monkeypatch):
    monkeypatch.setattr(
        search_base.socket, "getaddrinfo", lambda host, port, **kwargs: _dns(["127.0.0.1"])
    )
    with pytest.raises(ValueError, match="non-public"):
        assert_public_fetch_url("https://rebind.example/")


def test_fetch_url_allows_configured_fake_ip(monkeypatch):
    monkeypatch.setenv("FAKE_IP_CIDRS", "198.18.0.0/15")
    monkeypatch.setattr(
        search_base.socket, "getaddrinfo", lambda host, port, **kwargs: _dns(["198.18.0.7"])
    )

    assert_public_fetch_url("https://example.com/")


@pytest.mark.parametrize("final_url", ["https://example.com/", "https://example.com/final"])
def test_router_fetch_allows_default_dual_stack_fake_dns(monkeypatch, final_url):
    monkeypatch.delenv("FAKE_IP_CIDRS", raising=False)
    monkeypatch.setattr(
        search_base.socket,
        "getaddrinfo",
        lambda host, port, **kwargs: _dns(["198.18.0.15", "2001:2::12"]),
    )

    class FetchProvider:
        capabilities = {"fetch"}

        def fetch(self, query):
            return FetchResult(query.url, final_url, "Title", "正文")

    router = FetchRouter({"fake": FetchProvider()})
    assert router.fetch("https://example.com/").content == "正文"


@pytest.mark.parametrize("configured", ["", "203.0.113.0/24"])
def test_explicit_fake_ip_ranges_replace_defaults(monkeypatch, configured):
    monkeypatch.setenv("FAKE_IP_CIDRS", configured)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kwargs: _dns(["198.18.0.15"]),
    )
    with pytest.raises(ValueError, match="non-public"):
        assert_public_fetch_url("https://example.com/")


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "fc00::1"])
def test_fake_dns_does_not_hide_private_answer(monkeypatch, address):
    monkeypatch.delenv("FAKE_IP_CIDRS", raising=False)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kwargs: _dns(["198.18.0.15", address]),
    )
    with pytest.raises(ValueError, match="non-public"):
        assert_public_fetch_url("https://example.com/")


@pytest.mark.parametrize("configured", [None, "0.0.0.0/0,::/0"])
@pytest.mark.parametrize("host", ["198.18.0.15", "[2001:2::12]", "127.0.0.1", "[::ffff:127.0.0.1]"])
def test_fake_ip_exceptions_never_allow_literal_non_public_targets(monkeypatch, configured, host):
    if configured is None:
        monkeypatch.delenv("FAKE_IP_CIDRS", raising=False)
    else:
        monkeypatch.setenv("FAKE_IP_CIDRS", configured)
    with pytest.raises(ValueError, match="private or local"):
        assert_public_fetch_url(f"http://{host}/")


def test_fetch_router_rejects_private_before_provider_and_on_redirect(public_dns):
    provider = _FetchOnly(
        "fake", FetchResult("https://example.com", "https://example.com", "t", "c")
    )
    router = FetchRouter({"fake": provider}, order=["fake"])
    with pytest.raises(ValueError, match="private or local"):
        router.fetch("http://127.0.0.1:8080/admin", 1000)
    with pytest.raises(ValueError, match="must use http or https"):
        router.fetch("ftp://example.com/file", 1000)
    assert provider.calls == []

    redirecting = _FetchOnly(
        "fake", FetchResult("https://example.com", "http://10.0.0.5/secret", "t", "c")
    )
    with pytest.raises(ValueError, match="private or local"):
        FetchRouter({"fake": redirecting}).fetch("https://example.com/start", 1000)

    searching = FakeProvider([SearchResult("ok", "https://example.com", "")], None)
    searching.name = "no-fetch"
    searching.capabilities = {"search"}
    with pytest.raises(ProviderError, match="No provider supports web fetching"):
        FetchRouter({"fake": searching}, order=["fake"]).fetch("https://example.com")


def test_fetch_router_falls_back_and_labels_errors(public_dns):
    ok = FetchResult("https://example.com", "https://example.com", "Page", "正文")
    first = _FetchOnly(
        "first", error=ProviderError("first", ProviderErrorKind.UNAVAILABLE, "HTTP 502")
    )
    second = _FetchOnly("second", ok)
    router = FetchRouter({"first": first, "second": second}, order=["first", "second"])

    result = router.fetch("https://example.com", 1000)
    assert first.calls == ["https://example.com"] and result is ok
    assert router.supports_fetch

    broken = FetchRouter(
        {
            "fake": _FetchOnly(
                "fake",
                error=ProviderError("open_websearch", ProviderErrorKind.UNAVAILABLE, "HTTP 502"),
            )
        }
    )
    with pytest.raises(ProviderError) as caught:
        broken.fetch("https://example.com", 1000)
    assert caught.value.provider == "fetch"
    assert "open_websearch" in caught.value.detail and "502" in caught.value.detail

    timed_out = FetchRouter(
        {
            "first": _FetchOnly(
                "first", error=ProviderError("first", ProviderErrorKind.TIMEOUT, "slow")
            ),
            "second": _FetchOnly(
                "second", error=ProviderError("second", ProviderErrorKind.NETWORK, "reset")
            ),
        },
        order=["first", "second"],
    )
    with pytest.raises(ProviderError) as caught:
        timed_out.fetch("https://example.com", 1000)
    assert caught.value.provider == "fetch"
    assert "first" in caught.value.detail and "second" in caught.value.detail


def test_fetch_router_distinguishes_upstream_limit_from_requested_preview(public_dns):
    url = "https://example.com"
    limited = _FetchOnly("first", FetchResult(url, url, "Title", "abcde", truncated=True))
    full = _FetchOnly("second", FetchResult(url, url, "Title", "abcdefghij"))
    router = FetchRouter({"first": limited, "second": full})
    assert router.fetch(url, 5) == limited.result
    assert not full.calls
    assert router.fetch(url) == full.result
    assert full.calls == [url]


# ---------- 预热、配置与工具 ----------


@pytest.mark.parametrize(
    ("enabled", "search", "fetch", "transport", "auto_start", "warm"),
    [
        (True, ["open_websearch"], [], "http", True, True),
        (False, ["open_websearch"], ["open_websearch"], "http", True, True),
        (False, ["open_websearch"], [], "http", True, False),
        (True, ["searxng"], [], "http", True, False),
        (True, ["open_websearch"], ["open_websearch"], "mcp", True, False),
        (True, ["open_websearch"], ["open_websearch"], "http", False, False),
    ],
)
def test_warmup_follows_configured_capabilities(
    monkeypatch, enabled, search, fetch, transport, auto_start, warm
):
    config = SearchConfig(
        enabled=enabled, providers=search, transport=transport, auto_start=auto_start
    )
    calls = []
    monkeypatch.setattr(daemon_module, "ensure_daemon", calls.append)
    daemon_module.warm_search_daemon(config, FetchConfig(providers=fetch))
    assert calls == ([config.base_url] if warm else [])


def test_warmup_never_spawns_local_daemon(monkeypatch):
    import time

    monkeypatch.setattr(daemon_module, "daemon_health", lambda *args, **kwargs: False)
    monkeypatch.setattr(daemon_module, "_spawn_daemon", lambda command, log_path: None)
    config = SearchConfig(
        enabled=True, providers=["open_websearch"], transport="http", auto_start=True
    )
    started = time.monotonic()
    assert (
        daemon_module.warm_search_daemon(config, FetchConfig(providers=["open_websearch"])) is None
    )
    assert time.monotonic() - started < 1.0


def test_build_fetch_router_from_config_defaults_to_open_websearch():
    router = build_fetch_router(FetchConfig(), SearchConfig(transport="http"))
    assert "open_websearch" in router.registry
    assert router.supports_fetch


def test_search_router_is_built_from_config(tmp_path):
    router = build_search_router(
        SearchConfig(base_url="http://127.0.0.1:3210", transport="http", max_requests=4),
        tmp_path,
    )
    assert "open_websearch" in router.registry
    assert router.max_results == 5
    assert router.max_requests == 4


def test_disabled_search_does_not_register_tool(tmp_path):
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        search=SearchConfig(enabled=False),
        fetch=FetchConfig(providers=[]),
    )
    service = MemoryService(config)
    service.initialize_files()
    session = SessionStore(config.vault).create()
    tools = build_tools(service, session, config=service.config)

    assert "search" not in tools._tools
    assert "fetch_web" not in tools._tools


def test_agent_fetch_tool_uses_config_fetch_router(tmp_path):
    class ConfigFetchRouter:
        supports_fetch = True

        def fetch(self, url, max_chars=None):
            return FetchResult(url, url, "Page", "来自独立 fetch 配置")

    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        chat=ChatConfig(),
        search=SearchConfig(enabled=False),
        fetch=FetchConfig(),
    )
    service = MemoryService(config)
    service.initialize_files()
    session = SessionStore(config.vault).create()
    tools = build_tools(service, session, config=service.config, fetch_router=ConfigFetchRouter())

    assert "search" not in tools._tools
    outcome = tools.execute("fetch_web", {"url": "https://example.com/news"})
    assert outcome.ok is True
    assert "来自独立 fetch 配置" in outcome.content


# ---------- 路由、去重与回退 ----------


def test_url_normalization_and_dedupe_limit():
    provider = FakeProvider(
        [
            SearchResult("a", "HTTPS://Example.COM/path/?utm_source=x", "a"),
            SearchResult("b", "https://example.com/path/", "b"),
            SearchResult("c", "https://example.com/other?utm_medium=y", "c"),
            SearchResult("d", "https://example.com/third", "d"),
        ]
    )
    router = SearchRouter({"fake": provider}, order=["fake"], max_results=2)
    outcome = router.search(SearchQuery("q", limit=2))

    assert [item.url for item in outcome.results] == [
        "https://example.com/path",
        "https://example.com/other",
    ]
    assert normalize_url("https://EXAMPLE.com/a/?utm_source=x&b=2") == "https://example.com/a?b=2"


def test_router_falls_back_and_reports_structured_errors():
    fallback = FakeProvider([SearchResult("ok", "https://example.com", "")])
    router = SearchRouter({"bad": FailingProvider(), "fake": fallback}, order=["bad", "fake"])
    outcome = router.search(SearchQuery("q"))

    assert outcome.provider == "fake"
    assert outcome.failed[0].provider == "bad"
    assert outcome.failed[0].kind == "timeout"

    only_bad = SearchRouter({"bad": FailingProvider()}, order=["bad"]).search(SearchQuery("q"))
    assert only_bad.results == [] and only_bad.failed[0].to_dict()["kind"] == "timeout"

    strict = SearchRouter({"fake": fallback}).search(
        SearchQuery("q", providers=("brave",), strategy="strict")
    )
    assert strict.results == [] and strict.failed[0].provider == "brave"


def test_enough_results_early_stop_releases_caller_while_slow_provider_finishes(monkeypatch):
    from threading import Event

    from syvrio.backend.modules.search.service import attempts

    monkeypatch.setattr(attempts, "HEDGE_DELAY", 0.05)
    started, release, finished = Event(), Event(), Event()

    class SlowProvider:
        name = "slow"
        capabilities = {"search"}

        def search(self, query):
            started.set()
            try:
                assert release.wait(4)
                return []
            finally:
                finished.set()

    class FastProvider:
        name = "fast"
        capabilities = {"search"}

        def search(self, query):
            assert started.is_set() and not finished.is_set()
            return [
                SearchResult(
                    f"Tibo roadmap {index}",
                    f"https://example.com/tibo/{index}",
                    "details",
                    provider="fast",
                )
                for index in range(5)
            ]

    router = SearchRouter({"slow": SlowProvider(), "fast": FastProvider()})
    try:
        outcome = router.search(SearchQuery("tibo"))
        assert outcome.provider == "fast"
        assert outcome.attempted == ["slow", "fast"]
        assert not finished.is_set()
    finally:
        release.set()
        assert finished.wait(4)


def test_cloud_providers_cap_concurrent_inflight_at_two_in_priority_order(monkeypatch):
    import time
    from threading import Event, Lock

    from syvrio.backend.modules.search.service import attempts

    monkeypatch.setattr(attempts, "HEDGE_DELAY", 0.03)
    lock = Lock()
    in_flight = 0
    max_in_flight = 0
    started_order: list[str] = []
    first_two_started = Event()
    release_second = Event()
    release_first = Event()
    first_done = Event()

    class CloudStub:
        capabilities = {"search"}

        def __init__(self, name: str):
            self.name = name

        def search(self, query):
            nonlocal in_flight, max_in_flight
            with lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                started_order.append(self.name)
                if len(started_order) == 2:
                    first_two_started.set()
            try:
                if self.name == "parallel_mcp":
                    assert release_first.wait(4)
                    return []
                if self.name == "zhihu_global":
                    assert release_second.wait(4)
                    return []
                return [
                    SearchResult(
                        f"{self.name} hit {i}",
                        f"https://example.com/{self.name}/{i}",
                        "snippet",
                        provider=self.name,
                    )
                    for i in range(5)
                ]
            finally:
                with lock:
                    in_flight -= 1
                if self.name == "parallel_mcp":
                    first_done.set()

    order = ["parallel_mcp", "zhihu_global", "zhihu", "exa"]
    router = SearchRouter({name: CloudStub(name) for name in order}, order=order)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(router.search, SearchQuery("cloud cap test"))
        assert first_two_started.wait(4)
        # 超过多个 HEDGE_DELAY 后，前两家尚未返回时不得启动第 3、4 家云端供应商。
        time.sleep(0.15)
        assert started_order == ["parallel_mcp", "zhihu_global"]
        # 第 2 家返回空结果后，才按优先级启动第 3 家 zhihu，且不会启动第 4 家 exa。
        release_second.set()
        outcome = future.result(timeout=4)
        release_first.set()
        assert first_done.wait(4)

    assert max_in_flight == 2
    assert started_order == ["parallel_mcp", "zhihu_global", "zhihu"]
    assert outcome.provider == "zhihu"
    assert outcome.attempted == ["parallel_mcp", "zhihu_global", "zhihu"]


def test_query_variants_can_overlap_within_a_single_provider_without_exceeding_budget(monkeypatch):
    from threading import Barrier

    from syvrio.backend.modules.search.service import attempts

    monkeypatch.setattr(attempts, "HEDGE_DELAY", 0.05)
    overlap = Barrier(3, timeout=4)
    calls = []

    class Provider:
        name = "fake"
        capabilities = {"search", "engines"}

        def search(self, query):
            calls.append((query.query, query.engines))
            overlap.wait()
            return []

    router = SearchRouter({"fake": Provider()}, engines=["bing"], max_requests=3)
    outcome = router.search(SearchQuery("tibo", context_terms=("Codex", "OpenAI")))
    assert len(calls) == 3
    assert {phrase for phrase, _ in calls} == {"tibo", "tibo Codex", "tibo OpenAI"}
    assert {engines for _, engines in calls} == {("bing",)}
    assert "请求次数上限" in outcome.hint


def test_parallel_deadline_does_not_wait_for_an_unresponsive_provider(tmp_path):
    from threading import Event

    release, finished = Event(), Event()

    class Provider:
        name = "fake"
        capabilities = {"search"}

        def search(self, query):
            try:
                assert release.wait(4)
                return [
                    SearchResult("Tibo", "https://example.com/tibo", "details", provider="fake")
                ]
            finally:
                finished.set()

    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=60)
    router = SearchRouter({"fake": Provider()}, cache=cache, timeout_budget=0.5)
    try:
        outcome = router.search(SearchQuery("tibo"))
        assert not outcome.results and not outcome.cached
        assert any(item.kind == "timeout" for item in outcome.failed)
        assert not finished.is_set()
    finally:
        release.set()
        assert finished.wait(4)


# ---------- 缓存 ----------


def test_cache_avoids_second_provider_call_and_expires(tmp_path):
    now = [0.0]
    provider = FakeProvider([SearchResult("ok", "https://example.com", "")])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=10, clock=lambda: now[0])
    router = SearchRouter({"fake": provider}, order=["fake"], cache=cache)

    first = router.search(SearchQuery("q"))
    second = router.search(SearchQuery("q"))
    assert first.results and second.cached is True and provider.calls == 1

    now[0] = 11
    router.search(SearchQuery("q"))
    assert provider.calls == 2


def test_budget_exhausted_results_are_not_cached(tmp_path):
    weak = FakeProvider([SearchResult("Unrelated", "https://example.com/w", "")])
    never = FakeProvider([SearchResult("Tibo roadmap", "https://example.com/s", "details")])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=60)
    router = SearchRouter(
        {"weak": weak, "never": never},
        order=["weak", "never"],
        cache=cache,
        max_requests=1,
    )

    first = router.search(SearchQuery("tibo"))
    assert weak.calls == 1 and never.calls == 0 and "请求次数上限" in first.hint

    second = router.search(SearchQuery("tibo"))
    assert weak.calls == 2 and never.calls == 0 and "请求次数上限" in second.hint


def test_budget_exhausted_core_hits_are_not_cached(tmp_path):
    provider = FakeProvider(
        [SearchResult("Tibo update", "https://example.com/a", "notes about tibo")]
    )
    second = FakeProvider([])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=60)
    router = SearchRouter(
        {"fake": provider, "second": second},
        order=["fake", "second"],
        cache=cache,
        max_requests=1,
    )

    outcome = router.search(SearchQuery("tibo codex"))
    assert provider.calls == 1 and second.calls == 0
    assert outcome.results and "请求次数上限" in outcome.hint

    router.search(SearchQuery("tibo codex"))
    assert provider.calls == 2


def test_truncated_results_are_never_cached(tmp_path, monkeypatch):
    clock = [0.0]

    class SlowTimeoutProvider:
        name = "slow"
        capabilities = {"search", "engines"}

        def __init__(self):
            self.calls = 0

        def search(self, query):
            self.calls += 1
            if query.query == "timeout":
                clock[0] += 12.0
                raise ProviderError("slow", ProviderErrorKind.TIMEOUT, "upstream timeout")
            result = [SearchResult("Tibo roadmap", "https://example.com/tibo", "t")]
            clock[0] += 20.0
            return result

    provider = SlowTimeoutProvider()
    monkeypatch.setattr(attempts_module.time, "perf_counter", lambda: clock[0])
    router = SearchRouter(
        {"slow": provider},
        order=["slow"],
        cache=SearchCache(vault_paths(tmp_path / "vault"), ttl=60),
        engines=["bing"],
        fallback_engines=("baidu",),
        max_engines=2,
        timeout_budget=10.0,
    )

    first = router.search(SearchQuery("tibo"))
    assert first.results and first.cached is False
    assert "超时预算已用尽" in first.hint
    calls = provider.calls
    assert router.search(SearchQuery("tibo")).cached is False
    assert provider.calls == calls + 1

    clock[0] = 0.0
    timed_out = router.search(SearchQuery("timeout"))
    assert not timed_out.results and timed_out.cached is False
    assert any(item.kind == "timeout" for item in timed_out.failed)
    calls = provider.calls
    assert router.search(SearchQuery("timeout")).cached is False
    assert provider.calls == calls + 1


def test_compare_timeout_keeps_actual_verification_and_skips_cache(tmp_path, monkeypatch):
    clock = [0.0]

    class StrongProvider:
        capabilities = {"search"}

        def __init__(self, name, url, slow=False):
            self.name = name
            self.url = url
            self.slow = slow
            self.calls = 0

        def search(self, query):
            self.calls += 1
            if self.slow:
                clock[0] += 12.0
            return [SearchResult("Tibo roadmap", self.url, "details", None, self.name)]

    first = StrongProvider("first", "https://example.com/1")
    second = StrongProvider("second", "https://example.com/2", slow=True)
    monkeypatch.setattr(attempts_module.time, "perf_counter", lambda: clock[0])
    router = SearchRouter(
        {"first": first, "second": second},
        order=["first", "second"],
        cache=SearchCache(vault_paths(tmp_path / "vault"), ttl=60),
        timeout_budget=10.0,
    )

    outcome = router.search(SearchQuery("tibo", providers=("first", "second"), strategy="compare"))
    assert outcome.verification == "complete"
    assert "已合并 2 家" in outcome.hint and "超时预算已用尽" in outcome.hint
    assert outcome.cached is False

    router.search(SearchQuery("tibo", providers=("first", "second"), strategy="compare"))
    assert first.calls == 2 and second.calls == 2


def test_completed_result_is_cached(tmp_path):
    provider = FakeProvider(
        [SearchResult("Tibo roadmap", "https://example.com/tibo", "details", None, "fake")]
    )
    router = SearchRouter(
        {"fake": provider},
        order=["fake"],
        cache=SearchCache(vault_paths(tmp_path / "vault"), ttl=60),
        timeout_budget=10.0,
    )

    first = router.search(SearchQuery("tibo"))
    second = router.search(SearchQuery("tibo"))

    assert first.cached is False and "超时" not in first.hint
    assert second.cached is True
    assert provider.calls == 1


def test_cache_key_separates_search_engines(tmp_path):
    provider = EngineProvider([SearchResult("q", "https://example.com", "")])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=60)
    router = SearchRouter({"fake": provider}, order=["fake"], cache=cache, engines=["bing"])

    router.search(SearchQuery("q", limit=1))
    router.search(SearchQuery("q", engines=("baidu",), limit=1))
    router.search(SearchQuery("q", limit=1))

    assert provider.calls == 2
    assert provider.queries[1].engines == ("baidu",)


def test_web_cache_is_independent_from_vault_writes(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from syvrio.backend.infra.persistence.database import transaction

    paths = vault_paths(tmp_path / "vault")
    cache = SearchCache(paths, ttl=60)

    def save_and_read():
        cache.set("test", [], "provider")
        return cache.get_record("test")

    with ThreadPoolExecutor(1) as executor, transaction(paths) as db:
        assert (
            db.execute("SELECT 1 FROM sqlite_schema WHERE name='search_cache'").fetchone() is None
        )
        assert executor.submit(save_and_read).result(timeout=5).provider == "provider"

    file = paths.cache_dir / "web-search.sqlite3"
    file.unlink()
    assert cache.get_record("test") is None
    assert save_and_read().provider == "provider"


def test_unavailable_web_cache_preserves_search_results(tmp_path):
    paths = vault_paths(tmp_path / "vault")
    paths.cache_dir.mkdir(parents=True, exist_ok=True)
    (paths.cache_dir / "web-search.sqlite3").write_bytes(b"invalid test cache")

    cache = SearchCache(paths, ttl=60)
    assert cache.get_record("test") is None
    cache.set("test", [], "provider")
    assert cache.get_record("test") is None


def test_corrupted_cache_entry_is_treated_as_miss(tmp_path):
    from syvrio.backend.infra.persistence.cache_database import cache_transaction

    path = vault_paths(tmp_path / "vault")
    with cache_transaction(path, "web-search") as db:
        db.executemany(
            "INSERT INTO search_cache VALUES(?,?,?)",
            [
                ("bad-expiry", 0, "[]"),
                ("bad-result", 9999999999, json.dumps({"results": [{"unexpected": 1}]})),
            ],
        )
    cache = SearchCache(path, ttl=60)

    assert cache.get_record("bad-expiry") is None
    assert cache.get_record("bad-result") is None
    cache.set("good", [], "fake")
    record = cache.get_record("good")
    assert record is not None and record.results == [] and record.provider == "fake"


def test_old_cache_without_verification_metadata_is_invalidated(tmp_path):
    from syvrio.backend.infra.persistence.cache_database import cache_transaction

    path = vault_paths(tmp_path / "vault")
    with cache_transaction(path, "web-search") as db:
        db.execute(
            "INSERT INTO search_cache VALUES(?,?,?)",
            ("old", 9999999999, json.dumps({"provider": "fake", "results": []})),
        )
    cache = SearchCache(path, ttl=60)
    assert cache.get_record("old") is None


# ---------- daemon 生命周期 ----------


def test_ensure_daemon_reuses_running_process_and_defaults_port(monkeypatch):
    spawns = []
    result = ensure_daemon(
        "http://127.0.0.1:3000",
        health_check=lambda: True,
        spawn=lambda: spawns.append(1),
    )
    assert result == "running"
    assert spawns == []

    seen = []
    monkeypatch.setattr(
        daemon_module, "daemon_health", lambda base_url: seen.append(base_url) or True
    )
    assert ensure_daemon("http://127.0.0.1") == "running"
    assert seen == ["http://127.0.0.1:3000"]


def test_ensure_daemon_spawns_and_waits_for_health():
    checks = iter([False, False, True])
    spawns = []
    result = ensure_daemon(
        "http://127.0.0.1:3000",
        health_check=lambda: next(checks),
        spawn=lambda: spawns.append(1),
        sleep=lambda _: None,
    )

    assert result == "started"
    assert spawns == [1]


@pytest.mark.parametrize("installed", [None, "/installed/open-websearch"])
def test_ensure_daemon_prefers_installed_service(monkeypatch, tmp_path, installed):
    checks = iter([False, True])
    commands = []
    monkeypatch.setattr(daemon_module.shutil, "which", lambda name: installed)
    monkeypatch.setattr(daemon_module, "npx_command", lambda command, args: [command, *args])
    monkeypatch.setattr(
        daemon_module, "_spawn_daemon", lambda command, log: commands.append(command)
    )
    assert (
        ensure_daemon(
            "http://127.0.0.1:3000",
            health_check=lambda: next(checks),
            sleep=lambda _: None,
            log_path=tmp_path / "daemon.log",
        )
        == "started"
    )
    expected = [installed] if installed else ["npx", "-y", OPEN_WEBSEARCH_PACKAGE]
    assert commands == [expected + ["serve", "--port", "3000"]]


def test_ensure_daemon_timeout_is_structured():
    with pytest.raises(ProviderError) as caught:
        ensure_daemon(
            "http://127.0.0.1:3000",
            timeout=0,
            health_check=lambda: False,
            spawn=lambda: None,
            sleep=lambda _: None,
        )
    assert caught.value.kind is ProviderErrorKind.TIMEOUT


@pytest.mark.skipif(os.name != "nt", reason="Windows console flags")
def test_spawn_daemon_hides_console_window(tmp_path, monkeypatch):
    captured = {}

    class FakePopen:
        def __init__(self, command, **kwargs):
            captured["command"] = command
            captured.update(kwargs)

    monkeypatch.setattr(daemon_module.subprocess, "Popen", FakePopen)
    daemon_module._spawn_daemon(["cmd", "/c", "npx"], tmp_path / "daemon.log")

    assert captured["creationflags"] & daemon_module.subprocess.CREATE_NO_WINDOW
    assert captured["startupinfo"].dwFlags & daemon_module.subprocess.STARTF_USESHOWWINDOW
    assert captured["startupinfo"].wShowWindow == daemon_module.subprocess.SW_HIDE


def test_open_websearch_subprocess_env_whitelists_secrets(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.local:8080")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    monkeypatch.setenv("NPM_CONFIG_CACHE", "/tmp/npm-cache")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-secret")
    monkeypatch.setenv("NPM_TOKEN", "npm-secret")
    monkeypatch.setenv("SYVRIO_VAULT", "/secret/vault")

    env = subprocess_env({"MODE": "stdio"})

    assert env["PATH"] == "/usr/bin"
    assert env["HTTP_PROXY"] == "http://proxy.local:8080"
    assert env["LC_ALL"] == "C.UTF-8"
    assert env["NPM_CONFIG_CACHE"] == "/tmp/npm-cache"
    assert env["MODE"] == "stdio"
    for name in (
        "OPENAI_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
        "NPM_TOKEN",
        "SYVRIO_VAULT",
    ):
        assert name not in env


def test_spawn_daemon_filters_secrets_and_pins_package(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret")
    monkeypatch.setenv("SYVRIO_TOKEN", "secret")
    captured = {}
    monkeypatch.setattr(
        daemon_module.subprocess, "Popen", lambda command, **kwargs: captured.update(kwargs)
    )

    daemon_module._spawn_daemon(["unused"], tmp_path / "daemon.log")

    env = captured["env"]
    assert OPEN_WEBSEARCH_PACKAGE == "open-websearch@2.2.0"
    assert env["PATH"] == "/usr/bin"
    assert env["OPEN_WEBSEARCH_QUIET_STARTUP"] == "true"
    assert "TAVILY_API_KEY" not in env
    assert "SYVRIO_TOKEN" not in env


@pytest.mark.skipif(os.name == "nt", reason="POSIX uid-scoped log directory")
def test_default_log_path_is_uid_scoped(monkeypatch, tmp_path):
    monkeypatch.setattr(daemon_module.tempfile, "gettempdir", lambda: str(tmp_path))

    path = daemon_module._default_log_path()

    assert path == tmp_path / f"syvrio-open-websearch-{os.getuid()}" / "open-websearch.log"


@pytest.mark.skipif(os.name == "nt", reason="POSIX log permissions and O_NOFOLLOW")
def test_prepare_log_dir_creates_private_uid_dir(tmp_path):
    import stat

    log_path = tmp_path / "uid-dir" / "daemon.log"
    daemon_module._prepare_log_dir(log_path)

    assert log_path.parent.is_dir()
    assert stat.S_IMODE(log_path.parent.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name == "nt", reason="POSIX O_NOFOLLOW")
def test_spawn_daemon_refuses_symlink_log(tmp_path, monkeypatch):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    log_path = tmp_path / "daemon.log"
    log_path.symlink_to(victim)
    monkeypatch.setattr(daemon_module.subprocess, "Popen", lambda *a, **k: None)

    with pytest.raises(ProviderError, match="无法启动 open-websearch"):
        daemon_module._spawn_daemon(["unused"], log_path)

    assert victim.read_text() == "keep"


@pytest.mark.skipif(os.name == "nt", reason="POSIX O_NOFOLLOW")
def test_prepare_log_dir_rejects_symlink_parent(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)

    with pytest.raises(OSError):
        daemon_module._prepare_log_dir(link / "daemon.log")


@pytest.mark.parametrize(
    ("configured", "ipv6_route", "expected"),
    [
        (None, False, "198.18.0.0/15"),
        (None, True, "2001:2::/48,198.18.0.0/15"),
        ("", False, ""),
        ("198.18.0.0/16,2001:2::/64", True, "198.18.0.0/16,2001:2::/64"),
        ("2001:2::/64,198.18.0.0/16", False, "2001:2::/64,198.18.0.0/16"),
    ],
)
def test_spawn_daemon_uses_routed_family_and_honors_explicit_order(
    tmp_path, monkeypatch, configured, ipv6_route, expected
):
    from unittest.mock import MagicMock

    if configured is None:
        monkeypatch.delenv("FAKE_IP_CIDRS", raising=False)
    else:
        monkeypatch.setenv("FAKE_IP_CIDRS", configured)
    socket_factory = MagicMock()
    connect = socket_factory.return_value.__enter__.return_value.connect
    if not ipv6_route:
        connect.side_effect = OSError("no IPv6 route")
    monkeypatch.setattr(daemon_module.socket, "socket", socket_factory)
    captured = {}
    monkeypatch.setattr(
        daemon_module.subprocess, "Popen", lambda command, **kwargs: captured.update(kwargs)
    )
    daemon_module._spawn_daemon(["unused"], tmp_path / "daemon.log")
    assert captured["env"]["FAKE_IP_CIDRS"] == expected
    if configured is None:
        connect.assert_called_once_with(("2001:2::1", 9))
    else:
        socket_factory.assert_not_called()


# ---------- Agent 搜索 / 抓取工具 ----------


def test_agent_search_tool_returns_notice_and_results(tmp_path):
    provider = FakeProvider([SearchResult("标题", "https://example.com", "摘要")])
    tools = _agent_tools(tmp_path, SearchRouter({"fake": provider}, order=["fake"]))

    outcome = tools.execute("search", {"query": "查询", "limit": 3})

    assert outcome.ok is True
    assert outcome.content.startswith(SEARCH_NOTICE)
    assert outcome.data["results"][0]["url"] == "https://example.com"


def test_agent_search_tool_schema_and_objective(tmp_path):
    provider = FakeProvider([SearchResult("标题", "https://example.com", "摘要")])
    tools = _agent_tools(tmp_path, SearchRouter({"fake": provider}, order=["fake"]))

    properties = tools._tools["search"].parameters["properties"]
    assert "engine" not in properties and "search_engine" in properties
    assert properties["query"]["description"] == SEARCH_QUERY_DESCRIPTION
    assert properties["objective"] == {
        "type": "string",
        "description": SEARCH_OBJECTIVE_DESCRIPTION,
    }

    outcome = tools.execute("search", {"query": "查询", "objective": "  完整自然语言问题  "})
    assert outcome.ok is True
    assert provider.queries[-1].objective == "完整自然语言问题"

    empty = tools.execute("search", {"query": "查询", "objective": None})
    assert empty.ok is True and provider.queries[-1].objective == ""


def test_agent_search_tool_engines_and_validation(tmp_path):
    provider = EngineProvider([SearchResult("标题", "https://example.com", "摘要")])
    tools = _agent_tools(tmp_path, SearchRouter({"fake": provider}, order=["fake"]))

    single = tools.execute("search", {"query": "查询", "search_engine": "baidu"})
    assert single.ok is True and provider.queries[-1].engines == ("baidu",)

    multiple = tools.execute(
        "search", {"query": "多引擎", "search_engine": ["bing", "baidu", "bing"]}
    )
    assert multiple.ok is True and provider.queries[-1].engines == ("bing", "baidu")

    for unknown in ("engine", "preferred_provider"):
        invalid = tools.execute("search", {"query": "旧参数", unknown: "baidu"})
        assert not invalid.ok and unknown in invalid.content

    bad_engine = tools.execute("search", {"query": "查询", "search_engine": "notreal"})
    assert bad_engine.ok is False
    assert provider.calls == 2

    limited = _agent_tools(
        tmp_path / "limited",
        SearchRouter({"fake": provider}, order=["fake"]),
        max_search_engines=2,
    )
    over = limited.execute("search", {"query": "查询", "search_engine": ["bing", "baidu", "sogou"]})
    assert over.ok is False and provider.calls == 2


def test_long_fetch_reaches_model_and_session_with_tail_intact(tmp_path, monkeypatch, public_dns):
    from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall
    from syvrio.backend.modules.search.service.providers.anysearch import AnySearchFetchProvider
    from tests.backend.service.agent.test_agent import FakeChatModel, build_runtime

    url = "https://example.com/article"
    article = "source " * 5_000 + "END OF SOURCE"
    response = {"code": 0, "data": {"url": url, "title": "Article", "content": article}}
    provider = AnySearchFetchProvider(
        "",
        client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response))
        ),
    )
    router = FetchRouter({"anysearch": provider})
    monkeypatch.setattr(
        "syvrio.backend.modules.chat.service.network_tools.build_fetch_router",
        lambda *args: router,
    )
    calls = [
        ToolCall("whole", "fetch_web", {"url": url}),
        ToolCall("preview", "fetch_web", {"url": url, "max_chars": 12_000}),
    ]
    model = FakeChatModel([AssistantTurn(tool_calls=calls), AssistantTurn(content="Done")])
    runtime, _ = build_runtime(tmp_path, model)
    runtime.config.auto_recall = 0
    assert not runtime.ask("Read the entire source, then get a preview.").compacted

    sent = [m["content"] for m in model.calls[1][0] if m["role"] == "tool"]
    saved = [
        r["content"]
        for r in runtime.sessions.load(runtime.current.id).records
        if r["type"] == "tool"
    ]
    assert sent == saved
    full, preview = [json.loads(content.removeprefix(SEARCH_NOTICE + "\n")) for content in sent]
    assert (full["content"], full["truncated"]) == (article, False)
    assert (preview["content"], preview["truncated"]) == (article[:12_000], True)


def test_agent_fetch_tool_returns_page_content(tmp_path):
    class FetchRouter:
        supports_fetch = True

        def fetch(self, url, max_chars=None):
            return FetchResult(url, url, "Page", "发布日期 2026-09-21", False, "Example")

    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        chat=ChatConfig(),
        search=SearchConfig(enabled=True),
    )
    service = MemoryService(config)
    service.initialize_files()
    session = SessionStore(config.vault).create()
    tools = build_tools(service, session, config=service.config, fetch_router=FetchRouter())

    assert tools._tools["fetch_web"].executor == "network"
    outcome = tools.execute("fetch_web", {"url": "https://example.com/news"})

    assert outcome.ok is True
    assert outcome.content.startswith(SEARCH_NOTICE)
    assert "2026-09-21" in outcome.content


# ---------- MCP ----------


async def test_mcp_exposes_search_when_enabled(resident_backend, monkeypatch):
    provider = EngineProvider([SearchResult("标题", "https://example.com", "摘要")])
    router = SearchRouter({"fake": provider}, order=["fake"])
    owner, resident = resident_backend
    owner._service.config.search.enabled = True
    monkeypatch.setattr(
        "syvrio.backend.entries.local.dispatcher.build_search_router", lambda *_: router
    )
    server = build_server(client=resident)

    from fastmcp import Client

    async with Client(server) as client:
        tools = await client.list_tools()
        schema = next(tool.input_schema for tool in tools if tool.name == "search")
        assert set(schema["properties"]) == {
            "query",
            "objective",
            "limit",
            "context",
            "search_engine",
            "providers",
            "strategy",
        }
        result = await client.call_tool("search", {"query": "查询"})
        assert result.data["results"][0]["url"] == "https://example.com"
        await client.call_tool("search", {"query": "智谱 GLM", "search_engine": "baidu"})
        assert provider.queries[-1].engines == ("baidu",)
        await client.call_tool("search", {"query": "智谱 GLM", "search_engine": ["baidu", "bing"]})
        assert provider.queries[-1].engines == ("baidu", "bing")
        await client.call_tool(
            "search", {"query": "智谱 GLM", "objective": "  GLM 最新版本是什么？  "}
        )
        assert provider.queries[-1].objective == "GLM 最新版本是什么？"


async def test_mcp_search_guidance_uses_enabled_providers(resident_backend, monkeypatch):
    router = SearchRouter(
        {"exa": FakeProvider(), "tavily": FakeProvider(), "parallel_mcp": FakeProvider()},
        order=["exa", "tavily", "parallel_mcp"],
    )
    owner, resident = resident_backend
    owner._service.config.search.enabled = True
    monkeypatch.setattr(
        "syvrio.backend.entries.local.dispatcher.build_search_router", lambda *_: router
    )
    server = build_server(client=resident)

    from fastmcp import Client

    async with Client(server) as client:
        tools = await client.list_tools()
        description = next(tool for tool in tools if tool.name == "search").description
        assert "英文技术资料优先 exa" in description
        assert "复杂资料用 parallel_mcp" in description
        assert SEARCH_OBJECTIVE_DESCRIPTION in description
        for name in ("anysearch",):
            assert name not in description


async def test_mcp_omits_search_when_disabled(resident_backend):
    owner, resident = resident_backend
    owner._service.config.search.enabled = False
    server = build_server(client=resident)

    from fastmcp import Client

    async with Client(server) as client:
        tools = await client.list_tools()
        assert "search" not in {tool.name for tool in tools}


# ---------- 引擎参数归一化与候补链 ----------


@pytest.mark.parametrize(
    "value, expected",
    [
        ('["bing"]', "bing"),
        ('["baidu", "bing", "baidu"]', ("baidu", "bing")),
        ('["baidu"]', "baidu"),
        ('["baidu", "bing"]', ("baidu", "bing")),
        (["baidu", '["bing", "baidu"]'], ("baidu", "bing")),
    ],
)
def test_engine_argument_accepts_json_array_strings(value, expected):
    single = isinstance(expected, str)
    wanted = (expected,) if single else expected
    assert normalize_search_engines(value, ["bing", "baidu"]) == wanted


@pytest.mark.parametrize("value", ["[1]", '["notreal"]', '["bing"', ["[1]"], ['["bing"']])
def test_engine_argument_rejects_invalid_json_array_strings(value):
    with pytest.raises(ValueError):
        normalize_search_engines(value, ["bing", "baidu"])


def test_default_engine_failure_falls_back_once():
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if body["engines"] == ["bing"]:
            return httpx.Response(
                200,
                json=envelope(
                    [],
                    partial=[
                        {"engine": "bing", "code": "ECONNRESET", "message": "TLS connection failed"}
                    ],
                ),
            )
        return httpx.Response(200, json=envelope([raw_result("Synthetic", "https://example.com")]))

    provider = mock_provider(handler, engines=["bing"])
    router = SearchRouter({"open_websearch": provider}, order=["open_websearch"], engines=["bing"])
    results = router.search(SearchQuery("synthetic", limit=1))
    assert len(results.results) == 1
    assert [item["engines"] for item in requests] == [["bing"], ["sogou"]]


def test_enough_results_return_without_fallback_requests():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200, json=envelope([raw_result("Tibo Codex resets", "https://example.com/tibo")])
        )

    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"])
    outcome = router.search(SearchQuery("tibo codex", limit=1))
    assert len(outcome.results) == 1
    assert len(calls) == 1


def test_empty_first_result_falls_back_to_candidate_engine():
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if body["engines"] == ["bing"]:
            return httpx.Response(200, json=envelope([]))
        return httpx.Response(
            200, json=envelope([raw_result("Tibo 重置追踪", "https://example.com/tibo")])
        )

    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"])
    outcome = router.search(SearchQuery("tibo", limit=1))
    assert len(outcome.results) == 1
    assert outcome.results[0].engine == "sogou"
    assert [item["engines"] for item in requests] == [["bing"], ["sogou"]]


def test_context_terms_generate_variant_queries():
    queries = []

    def handler(request):
        body = json.loads(request.content)
        queries.append(body["query"])
        if body["query"] == "tibo":
            return httpx.Response(200, json=envelope([]))
        return httpx.Response(
            200,
            json=envelope([raw_result("Tibo (Thibault Sottiaux)", "https://example.com/tibo")]),
        )

    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"])
    outcome = router.search(SearchQuery("tibo", context_terms=("Codex", "OpenAI")))
    assert len(outcome.results) == 1
    assert queries[0] == "tibo" and queries[1] == "tibo Codex"


def test_explicit_engine_skips_variants_and_fallback():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=envelope([]))

    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"])
    outcome = router.search(SearchQuery("tibo", engines=("baidu",), context_terms=("Codex",)))
    assert not outcome.results
    assert len(calls) == 1 and calls[0]["engines"] == ["baidu"]


def test_timeout_budget_stops_fallback_before_requests():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=envelope([]))

    router = SearchRouter(
        {"open_websearch": mock_provider(handler)},
        engines=["bing"],
        timeout_budget=0.0,
    )
    outcome = router.search(SearchQuery("tibo"))
    assert not outcome.results and not outcome.cached
    assert calls == []
    assert outcome.failed[0].kind == "timeout"


def test_generic_provider_without_engines_capability_runs_once():
    provider = FakeProvider([SearchResult("ok", "https://example.com", "")])
    router = SearchRouter({"fake": provider}, order=["fake"])
    outcome = router.search(SearchQuery("synthetic"))
    assert len(outcome.results) == 1
    assert provider.calls == 1


def test_multi_engine_candidates_dedupe_and_stop_at_limit():
    def handler(request):
        body = json.loads(request.content)
        engines = body["engines"]
        if engines == ["bing"]:
            return httpx.Response(
                200,
                json=envelope(
                    [
                        raw_result("noise one", "https://example.com/dup"),
                        raw_result("noise two", "https://example.com/b"),
                    ]
                ),
            )
        if engines == ["baidu"]:
            return httpx.Response(
                200,
                json=envelope(
                    [
                        raw_result("noise three", "https://example.com/dup"),
                        raw_result("noise four", "https://example.com/d"),
                    ]
                ),
            )
        return httpx.Response(200, json=envelope([]))

    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"])
    outcome = router.search(SearchQuery("xyzabc", limit=3))
    assert len(outcome.results) == 3
    assert {item.url for item in outcome.results} == {
        "https://example.com/dup",
        "https://example.com/b",
        "https://example.com/d",
    }
    assert [item.engine for item in outcome.results] == ["bing", "bing", "baidu"]


def test_results_preserve_provider_order():
    def handler(request):
        return httpx.Response(
            200,
            json=envelope(
                [
                    raw_result("第一条", "https://example.com/1", "这里提到 tibo codex 的转述"),
                    raw_result("Tibo Codex 指南", "https://example.com/2"),
                ]
            ),
        )

    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"])
    outcome = router.search(SearchQuery("tibo codex", limit=2))
    assert [item.url for item in outcome.results] == [
        "https://example.com/1",
        "https://example.com/2",
    ]


# ---------- 时效缓存与缓存键 ----------


def test_freshness_query_success_cache_is_short(tmp_path):
    now = [1000.0]
    provider = FakeProvider([SearchResult("ok", "https://example.com", "")])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=86400, clock=lambda: now[0])
    router = SearchRouter({"fake": provider}, order=["fake"], cache=cache)
    router.search(SearchQuery("ok 查询"))
    now[0] += 700
    assert router.search(SearchQuery("ok 查询")).cached
    assert router.search(SearchQuery("最新 ok 新闻")).results
    now[0] += 700
    outcome = router.search(SearchQuery("最新 ok 新闻"))
    assert outcome.results and not outcome.cached
    assert provider.calls == 3


def test_freshness_query_checks_objective(tmp_path):
    now = [1000.0]
    provider = FakeProvider([SearchResult("ok", "https://example.com", "")])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=86400, clock=lambda: now[0])
    router = SearchRouter({"fake": provider}, order=["fake"], cache=cache)

    router.search(SearchQuery("ok 查询", objective="最新进展"))
    now[0] += 700
    outcome = router.search(SearchQuery("ok 查询", objective="最新进展"))

    assert outcome.results and not outcome.cached
    assert provider.calls == 2


def test_cache_key_distinguishes_context_strategy_and_fallback(tmp_path):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append((body["query"], body.get("engines")))
        if body["query"] == "tibo":
            return httpx.Response(200, json=envelope([]))
        return httpx.Response(
            200,
            json=envelope([raw_result(f"{body['query']} hit", "https://example.com/x")]),
        )

    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=3600)
    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"], cache=cache)
    router.search(SearchQuery("tibo", context_terms=("Codex", "OpenAI"), limit=1))
    assert len(calls) == 2
    router.search(SearchQuery("tibo", context_terms=("OpenAI", "Codex"), limit=1))
    assert len(calls) == 4
    router.search(SearchQuery("tibo", context_terms=("Codex", "OpenAI"), limit=1))
    assert len(calls) == 4
    router.search(SearchQuery("litellm docs", limit=1))
    router.search(SearchQuery("litellm docs", engines=("bing",), limit=1))
    assert len(calls) == 6
    other = SearchRouter(
        {"open_websearch": mock_provider(handler)},
        engines=["bing"],
        cache=cache,
        fallback_engines=("sogou",),
    )
    other.search(SearchQuery("tibo", context_terms=("Codex", "OpenAI"), limit=1))
    assert len(calls) == 8


def test_cached_results_match_first_request_order(tmp_path):
    def handler(request):
        return httpx.Response(
            200,
            json=envelope(
                [
                    raw_result("无关标题A", "https://example.com/1", "这里提到 tibo codex 转述"),
                    raw_result("Tibo Codex 指南", "https://example.com/2"),
                ]
            ),
        )

    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=3600)
    router = SearchRouter({"open_websearch": mock_provider(handler)}, engines=["bing"], cache=cache)
    first = router.search(SearchQuery("tibo codex"))
    second = router.search(SearchQuery("tibo codex"))
    assert second.cached
    assert [(r.title, r.url, r.engine) for r in first.results] == [
        (r.title, r.url, r.engine) for r in second.results
    ]


def test_explicit_engine_failure_is_not_cached_as_empty(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200,
            json=envelope(
                [],
                partial=[{"engine": "bing", "code": "ETIMEDOUT", "message": "request timed out"}],
            ),
        )

    provider = mock_provider(handler)
    router = SearchRouter(
        {"open_websearch": provider},
        order=["open_websearch"],
        cache=SearchCache(vault_paths(tmp_path / "vault"), ttl=300),
    )
    for _ in range(2):
        result = router.search(SearchQuery("synthetic", engines=("bing",)))
        assert not result.results
        assert result.failed[0].kind == "timeout"
        assert not result.cached
    assert len(calls) == 2


def test_legacy_empty_search_cache_is_not_reused(tmp_path):
    import hashlib

    provider = FakeProvider([SearchResult("ok", "https://example.com", "")])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=60)
    legacy_key = hashlib.sha256(
        "\x1f".join(["q", "5", "auto", "", "", "fake"]).encode()
    ).hexdigest()
    cache.set(legacy_key, [], "fake")
    router = SearchRouter({"fake": provider}, order=["fake"], cache=cache)
    result = router.search(SearchQuery("q"))
    assert result.results and not result.cached
    assert provider.calls == 1


def test_empty_results_use_short_ttl(tmp_path):
    now = [1000.0]
    provider = FakeProvider([])
    cache = SearchCache(vault_paths(tmp_path / "vault"), ttl=3600, clock=lambda: now[0])
    router = SearchRouter({"fake": provider}, order=["fake"], cache=cache)
    first = router.search(SearchQuery("q"))
    assert not first.results and not first.cached
    now[0] += 60
    second = router.search(SearchQuery("q"))
    assert not second.results and second.cached
    assert provider.calls == 1
    provider.results = [SearchResult("ok", "https://example.com", "")]
    now[0] += 300
    third = router.search(SearchQuery("q"))
    assert third.results and not third.cached
    assert provider.calls == 2


def test_budget_exhaustion_preserves_collected_candidates(monkeypatch):
    clock = [0.0]
    calls = []

    class SlowProvider:
        capabilities = {"search", "engines"}

        def search(self, query):
            calls.append(query)
            clock[0] = 2.0
            return [SearchResult("Unrelated candidate", "https://example.com/candidate", "")]

    monkeypatch.setattr(attempts_module.time, "perf_counter", lambda: clock[0])
    router = SearchRouter({"fake": SlowProvider()}, engines=["bing"], timeout_budget=1)
    result = router.search(SearchQuery("alpha"))
    assert [item.title for item in result.results] == ["Unrelated candidate"]
    assert result.hint
    assert any(item.kind == "timeout" for item in result.failed)
    assert len(calls) == 1
