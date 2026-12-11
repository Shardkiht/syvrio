"""额度快照（响应头采集、官方接口缓存）与本机实耗计数。用例不出网：HTTP 一律走 MockTransport。"""

from __future__ import annotations

import httpx
import pytest

from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.search.models import (
    FetchResult,
    ProviderError,
    ProviderErrorKind,
    QuotaSnapshot,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.repo import usage as usage_module
from syvrio.backend.modules.search.repo.cache import SearchCache
from syvrio.backend.modules.search.repo.usage import usage_month
from syvrio.backend.modules.search.service import http_client as http_client_module
from syvrio.backend.modules.search.service.fetch_router import FetchRouter
from syvrio.backend.modules.search.service.http_client import JsonApiClient
from syvrio.backend.modules.search.service.providers.tavily import TavilyQuota
from syvrio.backend.modules.search.service.providers.you import YouQuota
from syvrio.backend.modules.search.service.quota import (
    CACHE_TTL,
    QuotaSnapshots,
    parse_rate_headers,
)
from syvrio.backend.modules.search.service.quota_sources import official_quota_sources
from syvrio.backend.modules.search.service.router import SearchRouter
from tests.support.search_settings import NOW, Rig, Source, guard_network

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
    """不出网，并把限流头采集引到本用例的列表里，不碰进程级的默认快照。"""
    guard_network(monkeypatch)
    noted: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        http_client_module,
        "note_response_headers",
        lambda provider, headers: noted.append((provider, dict(headers))),
    )
    return noted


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


# ---------- 响应头解析 ----------


def test_parse_rate_headers_reads_the_ietf_and_the_common_headers():
    now = 1_800_000_000.0
    ietf = parse_rate_headers(
        "anysearch",
        {"RateLimit-Limit": "100;w=60", "RateLimit-Remaining": "37", "RateLimit-Reset": "12"},
        now=now,
    )
    assert ietf == QuotaSnapshot("anysearch", 100, 37, now + 12, "60s", "headers", now)
    # x-ratelimit-reset 多为绝对时间戳；httpx.Headers 与普通字典都能读。
    common = parse_rate_headers(
        "exa",
        httpx.Headers(
            {
                "x-ratelimit-limit": "1000",
                "x-ratelimit-remaining": "640",
                "x-ratelimit-reset": "1800000120",
            }
        ),
        now=now,
    )
    assert (common.limit, common.remaining) == (1000, 640)
    assert (common.reset_at, common.window, common.source, common.at) == (
        1800000120.0,
        "",
        "headers",
        now,
    )


def test_parse_rate_headers_keeps_what_it_can_read():
    only_left = parse_rate_headers("tavily", {"x-ratelimit-remaining": "3"}, now=NOW)
    assert (only_left.limit, only_left.remaining) == (None, 3)
    # 没有重置时间就留空；窗口为 0 同样视为未知。
    assert only_left.reset_at is None
    no_window = parse_rate_headers("tavily", {"ratelimit-limit": "100;w=0"}, now=NOW)
    assert (no_window.window, no_window.limit) == ("", 100)
    # 限额为 0 是上游给出的真实读数（已用尽），不是坏数据。
    exhausted = parse_rate_headers(
        "tavily", {"ratelimit-limit": "0", "ratelimit-remaining": "0"}, now=NOW
    )
    assert (exhausted.limit, exhausted.remaining) == (0, 0)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"retry-after": "30"},
        {"x-ratelimit-limit": "many"},
        {"x-ratelimit-limit": "-1", "x-ratelimit-remaining": "-5"},
    ],
)
def test_parse_rate_headers_returns_none_when_nothing_is_usable(headers):
    assert parse_rate_headers("tavily", headers, now=NOW) is None


# ---------- 快照缓存 ----------


def test_header_snapshots_outlive_the_cache_ttl_until_overwritten():
    clock = [NOW]
    quotas = QuotaSnapshots(clock=lambda: clock[0])
    quotas.note_headers("tavily", {"x-ratelimit-limit": "1000", "x-ratelimit-remaining": "900"})
    clock[0] = NOW + CACHE_TTL + 1
    kept = quotas.current("tavily")
    assert (kept.source, kept.remaining, kept.at) == ("headers", 900, NOW)
    # 每次真实请求的响应头都覆盖上一份快照。
    quotas.note_headers("tavily", {"x-ratelimit-limit": "1000", "x-ratelimit-remaining": "17"})
    assert quotas.current("tavily").remaining == 17


def test_header_snapshots_expire_once_the_known_reset_time_passes():
    clock = [NOW]
    quotas = QuotaSnapshots(clock=lambda: clock[0])
    quotas.note_headers("tavily", {"ratelimit-limit": "100;w=60", "ratelimit-reset": "30"})
    clock[0] = NOW + 29
    assert quotas.current("tavily") is not None
    clock[0] = NOW + 30
    assert quotas.current("tavily") is None


def test_upstream_snapshots_survive_past_the_cache_ttl_for_display():
    clock = [NOW]
    quotas = QuotaSnapshots(clock=lambda: clock[0])
    upstream = QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW)
    quotas.register(Source("tavily", upstream))
    assert quotas.refresh("tavily") == (True, upstream)
    clock[0] = NOW + CACHE_TTL - 1
    assert quotas.current("tavily") == upstream
    # 超过 TTL 仍作为首屏缓存返回（旧值优先于空白），是否陈旧交给 updated 时间戳体现。
    clock[0] = NOW + CACHE_TTL + 1
    assert quotas.current("tavily") == upstream


def test_note_headers_never_raises_on_unreadable_input():
    quotas = QuotaSnapshots(clock=lambda: NOW)
    quotas.note_headers("exa", object())
    quotas.note_headers("exa", {"ratelimit-limit": "1e999;w=60"})
    quotas.note_headers("exa", {b"x-ratelimit-remaining": None})
    assert quotas.current("exa") is None


def test_refreshing_an_unsupported_provider_only_returns_the_cache():
    quotas = QuotaSnapshots(clock=lambda: NOW)
    source = Source("tavily", QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW))
    quotas.register(source)
    quotas.note_headers("exa", {"x-ratelimit-remaining": "3"})
    assert quotas.refresh("exa") == (False, quotas.current("exa"))
    assert (quotas.supports("exa"), quotas.supports("tavily"), source.calls) == (False, True, 0)


def test_only_providers_with_a_verified_official_endpoint_are_registered():
    sources = official_quota_sources(lambda _name: "")
    assert [source.name for source in sources] == ["tavily", "you", "zhihu"]


# ---------- JSON 客户端 ----------


def client_for(handler, **kwargs) -> JsonApiClient:
    return JsonApiClient(
        "tavily",
        "https://api.tavily.com/",
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        **kwargs,
    )


def test_get_json_sends_a_read_only_request_with_the_given_timeout(offline):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(
            method=request.method,
            url=str(request.url),
            auth=request.headers.get("Authorization"),
            body=request.content,
            timeout=request.extensions.get("timeout"),
        )
        return httpx.Response(
            200, json={"key": {"usage": 0}}, headers={"x-ratelimit-limit": "1000"}
        )

    response = client_for(handler, timeout=2.0).get_json(
        "/usage", {"Authorization": "Bearer x"}, 3.5
    )

    assert response.json() == {"key": {"usage": 0}}
    assert seen["method"] == "GET"
    assert seen["url"] == "https://api.tavily.com/usage"
    assert seen["auth"] == "Bearer x"
    # GET 不带请求体；超时取本次下发的值。
    assert seen["body"] == b""
    assert seen["timeout"]["read"] == 3.5
    # 只采集限流头；响应自带的 content-type 等原样传入、由解析器忽略。
    assert [provider for provider, _headers in offline] == ["tavily"]
    assert offline[0][1]["x-ratelimit-limit"] == "1000"
    client_for(handler, timeout=2.0).get_json("/usage", {})
    assert seen["timeout"]["read"] == 2.0


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, ProviderErrorKind.AUTH),
        (403, ProviderErrorKind.AUTH),
        (402, ProviderErrorKind.QUOTA),
        (429, ProviderErrorKind.RATE_LIMIT),
        (500, ProviderErrorKind.UNAVAILABLE),
        (503, ProviderErrorKind.UNAVAILABLE),
        (302, ProviderErrorKind.BAD_RESPONSE),
        (404, ProviderErrorKind.BAD_RESPONSE),
    ],
)
def test_get_json_maps_every_non_success_status(offline, status, kind):
    client = client_for(
        lambda _request: httpx.Response(status, headers={"x-ratelimit-remaining": "1"})
    )
    with pytest.raises(ProviderError) as info:
        client.get_json("/usage", {})
    assert info.value.kind is kind
    assert info.value.detail == f"HTTP {status}"
    # 错误响应的限流头同样采集。
    assert offline == [("tavily", {"x-ratelimit-remaining": "1"})]


def test_get_json_turns_transport_faults_into_provider_errors(offline):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderError) as info:
        client_for(handler).get_json("/usage", {})
    assert info.value.kind is ProviderErrorKind.TIMEOUT
    assert offline == []


# ---------- Tavily 官方用量接口 ----------


def quota_for(handler, keys=("TAVILY_API_KEY",)) -> TavilyQuota:
    known = {name: "synthetic-tavily" for name in keys}
    return TavilyQuota(
        lambda name: known.get(name, ""),
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
    )


def test_tavily_quota_prefers_the_key_scope_then_the_account_plan(offline):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(
            method=request.method, url=str(request.url), auth=request.headers.get("Authorization")
        )
        return httpx.Response(
            200,
            json={
                "key": {"usage": 104, "limit": 1000},
                "account": {"plan_usage": 5, "plan_limit": 50},
            },
        )

    snapshot = quota_for(handler).quota()

    assert (seen["method"], seen["url"]) == ("GET", "https://api.tavily.com/usage")
    assert seen["auth"] == "Bearer synthetic-tavily"
    assert snapshot == QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        # key.limit 为 null：这把 Key 不单独限量，额度以账户套餐为准。
        (
            {
                "key": {"usage": 0, "limit": None},
                "account": {"plan_usage": 104, "plan_limit": 1000},
            },
            (1000, 896),
        ),
        # 已用量可能超过额度，剩余不记成负数。
        ({"key": {"usage": 12, "limit": 10}}, (10, 0)),
        # bool 是 int 的子类，不能当额度；缺失的数值保持未知。
        ({"key": {"usage": True, "limit": 10}}, (10, None)),
        ({"account": {"plan_limit": 1000}}, (1000, None)),
        ({}, (None, None)),
    ],
)
def test_tavily_quota_reads_whatever_the_payload_offers(offline, payload, expected):
    snapshot = quota_for(lambda _request: httpx.Response(200, json=payload)).quota()
    assert (snapshot.limit, snapshot.remaining) == expected
    assert (snapshot.provider, snapshot.source, snapshot.at) == ("tavily", "upstream", NOW)


def test_tavily_quota_without_a_key_never_calls_upstream():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    with pytest.raises(ProviderError) as info:
        quota_for(handler, keys=()).quota()
    assert info.value.kind is ProviderErrorKind.AUTH
    assert calls == []


@pytest.mark.parametrize(
    ("status", "kind", "pause"),
    [
        (401, ProviderErrorKind.AUTH, ""),
        (432, ProviderErrorKind.QUOTA, "plan_usage_limit"),
        (433, ProviderErrorKind.QUOTA, "pay_as_you_go_limit"),
        (503, ProviderErrorKind.UNAVAILABLE, ""),
    ],
)
def test_tavily_quota_maps_upstream_errors(offline, status, kind, pause):
    client = quota_for(lambda _request: httpx.Response(status, json={}))
    with pytest.raises(ProviderError) as info:
        client.quota()
    assert info.value.kind is kind
    assert info.value.pause_reason == pause


# ---------- You.com 官方账单余额 ----------


def you_quota_for(handler, keys=("YDC_API_KEY",)) -> YouQuota:
    known = {name: "synthetic-you" for name in keys}
    return YouQuota(
        lambda name: known.get(name, ""),
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
    )


def test_you_quota_reads_the_account_balance(offline):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(
            method=request.method, url=str(request.url), auth=request.headers.get("Authorization")
        )
        return httpx.Response(
            200,
            json={"data": {"type": "account", "attributes": {"balance": 9910.0}}},
        )

    snapshot = you_quota_for(handler).quota()

    # 账单余额走 api.you.com，与搜索的 ydc-index.io 不是同一主机；余额单位是美分。
    assert (seen["method"], seen["url"]) == (
        "GET",
        "https://api.you.com/v1/billing/account_balance",
    )
    assert seen["auth"] == "Bearer synthetic-you"
    assert snapshot == QuotaSnapshot("you", None, 9910, None, "", "upstream", NOW, unit="usd_cents")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"data": {"attributes": {"balance": 12345.7}}}, 12345),
        ({"data": {"attributes": {"balance": None}}}, None),
        ({"data": {"attributes": {}}}, None),
        ({"data": {}}, None),
        ({}, None),
    ],
)
def test_you_quota_reads_whatever_the_payload_offers(offline, payload, expected):
    snapshot = you_quota_for(lambda _request: httpx.Response(200, json=payload)).quota()
    assert (snapshot.limit, snapshot.remaining) == (None, expected)
    assert (snapshot.provider, snapshot.source, snapshot.at) == ("you", "upstream", NOW)


def test_you_quota_without_a_key_never_calls_upstream():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    with pytest.raises(ProviderError) as info:
        you_quota_for(handler, keys=()).quota()
    assert info.value.kind is ProviderErrorKind.AUTH
    assert calls == []


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, ProviderErrorKind.AUTH),
        (402, ProviderErrorKind.QUOTA),
        (503, ProviderErrorKind.UNAVAILABLE),
    ],
)
def test_you_quota_maps_upstream_errors(offline, status, kind):
    client = you_quota_for(lambda _request: httpx.Response(status, json={}))
    with pytest.raises(ProviderError) as info:
        client.quota()
    assert info.value.kind is kind


# ---------- 本机实耗 ----------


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


def test_the_usage_table_is_rebuilt_lazily(tmp_path):
    rig = Rig(tmp_path)
    rig.usage.note("tavily", "search")
    with transaction(rig.config.paths(rig.path)) as db:
        db.execute("DROP TABLE provider_usage")
    assert rig.usage.month() == {}
    rig.usage.note("tavily", "search")
    assert rig.usage.month() == {("tavily", "search"): 1}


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
