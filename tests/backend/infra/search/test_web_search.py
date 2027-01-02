from __future__ import annotations

import json
import os
import socket

import httpx
import pytest

from syvrio.backend.entries.mcp.server import build_server
from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.modules.chat.service.network_tools import SEARCH_NOTICE
from syvrio.backend.modules.search.models import (
    FetchResult,
    ProviderError,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.repo.cache import SearchCache
from syvrio.backend.modules.search.service import (
    FetchRouter,
    SearchRouter,
)
from syvrio.backend.modules.search.service import attempts as attempts_module
from syvrio.backend.modules.search.service import base as search_base
from syvrio.backend.modules.search.service import daemon as daemon_module
from syvrio.backend.modules.search.service.base import (
    assert_public_fetch_url,
)
from syvrio.backend.modules.search.service.providers.open_websearch import (
    OpenWebSearchProvider,
    subprocess_env,
)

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


async def test_mcp_omits_search_when_disabled(resident_backend):
    owner, resident = resident_backend
    owner._service.config.search.enabled = False
    server = build_server(client=resident)

    from fastmcp import Client

    async with Client(server) as client:
        tools = await client.list_tools()
        assert "search" not in {tool.name for tool in tools}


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
