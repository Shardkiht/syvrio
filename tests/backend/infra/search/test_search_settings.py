"""联网搜索设置用例：路由校验、本地服务就绪判断、首屏视图与路由保存。

凭据库、路由写入与本地服务探测全部走注入端口或替换后的探测函数：
不读真实凭据，不连接本机端口，也不访问上游。
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import httpx
import pytest

from syvrio.backend.infra.config import (
    ConfigError,
    SearchConfig,
    SearchRouting,
    default_routing,
    default_searxng_url,
)
from syvrio.backend.modules.search.models import ProviderError, QuotaSnapshot, SearchSettingsError
from syvrio.backend.modules.search.service import daemon as daemon_module
from syvrio.backend.modules.search.service.daemon import daemon_ready
from syvrio.backend.modules.search.service.providers import open_websearch as websearch_module
from syvrio.backend.modules.search.service.providers import searxng as searxng_module
from syvrio.backend.modules.search.service.providers.open_websearch import launcher_available
from syvrio.backend.modules.search.service.providers.searxng import instance_reachable
from syvrio.backend.modules.search.service.quota import CACHE_TTL
from syvrio.backend.modules.search.service.settings import (
    PROBE_TTL,
    key_check,
    missing_setup,
    validate_routing,
)
from tests.support.search_settings import (
    ALL_KEYS,
    CLOUD,
    NOW,
    Probes,
    Rig,
    Source,
    has_all_keys,
    local_search,
)

pytestmark = pytest.mark.search


@pytest.fixture(autouse=True)
def probes(monkeypatch) -> Probes:
    return Probes(monkeypatch)


# ---------- 路由校验 ----------


def test_validate_routing_tidies_names_and_keeps_priority_order():
    routing = validate_routing(
        [" tavily ", "exa", "tavily", ""], ["exa"], transport="http", has_key=has_all_keys
    )
    assert routing == (["tavily", "exa"], ["exa"])


@pytest.mark.parametrize(
    ("search", "fetch", "transport", "reason", "provider"),
    [
        (["nope"], [], "http", "unknown_provider", "nope"),
        ([], [], "http", "no_search_provider", ""),
        (["searxng"], ["searxng"], "http", "fetch_unsupported", "searxng"),
        (["open_websearch"], ["open_websearch"], "mcp", "fetch_mcp_transport", "open_websearch"),
        (["anysearch", "tavily"], [], "http", "key_required", "tavily"),
    ],
)
def test_validate_routing_rejects_what_cannot_be_saved(search, fetch, transport, reason, provider):
    # AnySearch 的 Key 可选，缺 Key 也能启用；Tavily 缺 Key 则不行。
    def has_key(env_name: str) -> bool:
        return env_name == "ANYSEARCH_API_KEY"

    with pytest.raises(SearchSettingsError) as caught:
        validate_routing(search, fetch, transport=transport, has_key=has_key)
    assert (caught.value.reason, caught.value.provider) == (reason, provider)


def test_validate_routing_rejects_non_string_names():
    with pytest.raises(SearchSettingsError) as caught:
        validate_routing([1], [], transport="http", has_key=has_all_keys)
    assert caught.value.reason == "invalid_names"


def test_key_check_blocks_a_missing_required_key_but_allows_anonymous_use():
    def no_key(_env_name: str) -> bool:
        return False

    assert key_check("anysearch", no_key) == (True, "anysearch 未配置 Key，将以匿名模式运行。")
    assert key_check("tavily", no_key) == (False, "tavily 未在凭据库中找到 API Key，无法启用。")
    # 本地与自托管服务不需要 Key。
    assert key_check("searxng", no_key) == (True, "")
    assert key_check("open_websearch", no_key) == (True, "")
    assert key_check("tavily", has_all_keys) == (True, "")


def test_validate_routing_refuses_services_that_are_not_ready():
    def unconfigured(name: str) -> str:
        return {"open_websearch": "daemon", "searxng": "instance_url"}.get(name, "")

    def always_ready(_env_name: str) -> bool:
        return True

    with pytest.raises(SearchSettingsError) as caught:
        validate_routing(
            ["exa", "open_websearch"],
            [],
            transport="http",
            has_key=always_ready,
            unconfigured=unconfigured,
        )
    assert (caught.value.reason, caught.value.provider) == ("daemon", "open_websearch")
    with pytest.raises(SearchSettingsError) as caught:
        validate_routing(
            ["searxng", "exa"],
            [],
            transport="http",
            has_key=always_ready,
            unconfigured=unconfigured,
        )
    assert (caught.value.reason, caught.value.provider) == ("instance_url", "searxng")
    # 不关心就绪状态的调用方（例如移除 Key 时的整组校验）可以不传 unconfigured。
    assert validate_routing(
        ["exa", "open_websearch"], [], transport="http", has_key=always_ready
    ) == (["exa", "open_websearch"], [])


# ---------- 本地与自托管服务是否就绪 ----------


def test_missing_setup_probes_only_the_default_searxng_address(probes: Probes):
    search = SearchConfig()
    assert search.searxng_base_url == default_searxng_url()
    assert missing_setup("searxng", search) == "instance_url"
    probes.instance = True
    assert missing_setup("searxng", search) == ""
    # 改过实例地址就算已配置（例如跑在容器里、映射到别的端口），不去连接。
    probes.instance = False
    search.searxng_base_url = "http://127.0.0.1:9123"
    assert missing_setup("searxng", search) == ""
    assert probes.calls == ["instance", "instance"]


def test_missing_setup_open_websearch_needs_a_ready_daemon(probes: Probes):
    search = local_search()
    assert missing_setup("open_websearch", search) == "daemon"
    probes.daemon = True
    assert missing_setup("open_websearch", search) == ""
    # 云端供应商没有本机运行条件，不做探测。
    assert all(missing_setup(name, search) == "" for name in CLOUD)
    assert probes.calls == ["daemon", "daemon"]


def test_daemon_ready_prefers_a_launcher_then_probes_http_transport_only(monkeypatch):
    probed: list[str] = []

    def health(base_url: str) -> bool:
        probed.append(base_url)
        return True

    monkeypatch.setattr(daemon_module, "daemon_health", health)
    monkeypatch.setattr(daemon_module, "launcher_available", lambda: True)
    assert daemon_ready(SearchConfig(transport="http"))
    assert probed == []  # 找得到启动命令就不发请求
    monkeypatch.setattr(daemon_module, "launcher_available", lambda: False)
    assert not daemon_ready(SearchConfig(transport="mcp"))
    assert probed == []  # MCP (stdio) 传输不使用 HTTP daemon
    assert daemon_ready(SearchConfig(transport="http", base_url="http://127.0.0.1:3000"))
    assert probed == ["http://127.0.0.1:3000"]


def test_instance_reachable_accepts_any_answer_but_not_a_refusal(monkeypatch):
    seen: dict = {}
    state = {"fail": False}

    class Client:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def stream(self, method, url):
            if state["fail"]:
                raise httpx.ConnectError("refused", request=httpx.Request("GET", url))
            seen["request"] = (method, url)
            return contextlib.nullcontext()

    url = "http://127.0.0.1:8888"
    fake = SimpleNamespace(Client=Client, HTTPError=httpx.HTTPError, InvalidURL=httpx.InvalidURL)
    monkeypatch.setattr(searxng_module, "httpx", fake)
    # 实例回 403/500 也算：只看那个地址上有没有服务在应答。
    assert instance_reachable(url) is True
    assert seen["request"] == ("GET", url)
    assert seen["trust_env"] is False and seen["timeout"] == 0.25
    state["fail"] = True
    assert instance_reachable(url) is False
    # 真正的 httpx 客户端只用于不带协议的地址：解析阶段就失败，不会建立连接。
    monkeypatch.setattr(searxng_module, "httpx", httpx)
    assert instance_reachable("no-scheme.example") is False


@pytest.mark.parametrize(
    ("found", "available"),
    [
        (lambda command: "/usr/bin/npx" if command == "npx" else None, True),
        (lambda command: "npx.cmd" if command == "npx.cmd" else None, True),
        (
            lambda command: (
                "/usr/local/bin/open-websearch" if command == "open-websearch" else None
            ),
            True,
        ),
        (lambda _command: None, False),
    ],
)
def test_launcher_available_looks_for_the_command_or_npx(monkeypatch, found, available):
    monkeypatch.setattr(websearch_module.shutil, "which", found)
    assert launcher_available() is available


# ---------- 首屏视图 ----------


def test_view_describes_every_provider_without_key_material(tmp_path):
    rig = Rig(
        tmp_path,
        {"TAVILY_API_KEY": "synthetic-secret-value"},
        search=local_search(providers=["tavily", "open_websearch"]),
    )
    view = rig.service.view()
    assert (view.enabled, view.transport) == (True, "http")
    assert (view.search_providers, view.fetch_providers) == (
        ["tavily", "open_websearch"],
        ["open_websearch"],
    )
    rows = rig.by_id(view)
    assert list(rows) == [
        "open_websearch",
        "anysearch",
        "parallel_mcp",
        "searxng",
        "tavily",
        "exa",
        "you",
        "zhihu",
        "zhihu_global",
    ]
    tavily = rows["tavily"]
    assert (tavily.label, tavily.kind, tavily.credential_name, tavily.key_required) == (
        "Tavily",
        "cloud",
        "TAVILY_API_KEY",
        True,
    )
    assert (tavily.has_key, tavily.auth_mode) == (True, "key")
    assert (tavily.configured, tavily.unconfigured, tavily.fetch, tavily.fetch_reason) == (
        True,
        "",
        True,
        "",
    )
    assert (tavily.paused, tavily.pause_reason, tavily.resume_at) == (False, "", None)
    assert (tavily.quota_supported, tavily.quota) == (False, None)
    assert (tavily.usage.month, tavily.usage.search, tavily.usage.fetch) == (rig.month, 0, 0)
    assert (rows["exa"].has_key, rows["exa"].auth_mode, rows["exa"].key_required) == (
        False,
        "anonymous",
        True,
    )
    anysearch = rows["anysearch"]
    assert (anysearch.key_required, anysearch.has_key, anysearch.credential_name) == (
        False,
        False,
        "ANYSEARCH_API_KEY",
    )
    daemon = rows["open_websearch"]
    assert (daemon.label, daemon.kind, daemon.credential_name, daemon.key_required) == (
        "open-websearch",
        "local",
        "",
        False,
    )
    assert (daemon.auth_mode, daemon.fetch, daemon.fetch_reason) == ("local", True, "")
    assert (daemon.configured, daemon.unconfigured) == (False, "daemon")
    searxng = rows["searxng"]
    assert (searxng.label, searxng.kind, searxng.auth_mode) == ("SearXNG", "self_hosted", "local")
    assert (searxng.fetch, searxng.fetch_reason) == (False, "unsupported")
    assert (searxng.configured, searxng.unconfigured) == (False, "instance_url")
    assert rows["you"].credential_name == "YDC_API_KEY"
    # 接口客户端用英文展示名；视图里绝不出现 Key 本身。
    assert all(row.label.isascii() for row in rows.values())
    assert "synthetic-secret-value" not in repr(view)


def test_view_reports_transport_pause_usage_and_cached_quota(tmp_path):
    rig = Rig(
        tmp_path,
        ALL_KEYS,
        search=local_search(providers=["anysearch"], transport="mcp"),
        fetch=("anysearch", "open_websearch"),
    )
    rig.pauses.note_error(
        "exa", ProviderError("exa", "quota", "NO_MORE_CREDITS", pause_reason="NO_MORE_CREDITS")
    )
    rig.usage.note("exa", "search")
    rig.usage.note("tavily", "fetch")
    source = Source("tavily", QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW))
    rig.quotas.register(source)
    rig.quotas.note_headers("anysearch", {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "7"})
    rows = rig.by_id()
    daemon = rows["open_websearch"]
    assert (daemon.fetch, daemon.fetch_reason) == (False, "mcp_transport")
    exa = rows["exa"]
    assert (exa.paused, exa.pause_reason, exa.resume_at) == (True, "NO_MORE_CREDITS", None)
    assert (exa.usage.search, exa.usage.fetch, rows["tavily"].usage.fetch) == (1, 0, 1)
    anysearch = rows["anysearch"]
    assert (anysearch.quota_supported, anysearch.quota.source, anysearch.quota.remaining) == (
        False,
        "headers",
        7,
    )
    assert (rows["tavily"].quota_supported, rows["tavily"].quota) == (True, None)
    assert source.calls == 0  # 首屏只读缓存，从不访问上游


def test_headers_never_overwrite_fresh_upstream_quota_and_back_it_up_after_expiry(tmp_path):
    rig = Rig(tmp_path, ALL_KEYS)
    upstream = QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW)
    rig.quotas.register(Source("tavily", upstream))
    assert rig.quotas.refresh("tavily") == (True, upstream)
    rig.quotas.note_headers("tavily", {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "7"})
    assert rig.quotas.current("tavily") is upstream
    rig.now = NOW + CACHE_TTL + 1
    fallback = rig.quotas.current("tavily")
    assert fallback is not None and (fallback.source, fallback.remaining) == ("headers", 7)


def test_changing_or_removing_a_key_clears_the_cached_quota(tmp_path):
    rig = Rig(tmp_path, ALL_KEYS)
    rig.quotas.register(
        Source("tavily", QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW))
    )
    rig.quotas.refresh("tavily")
    rig.quotas.note_headers("tavily", {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "7"})
    assert rig.by_id()["tavily"].quota is not None
    rig.service.set_key("tavily", "synthetic-new-key")
    assert rig.by_id()["tavily"].quota is None
    rig.quotas.refresh("tavily")
    rig.quotas.note_headers("tavily", {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "7"})
    rig.service.remove_key("tavily")
    assert rig.by_id()["tavily"].quota is None


def test_removing_a_shared_key_drops_the_whole_group_from_routing(tmp_path):
    # 知乎站内与全网共用同一凭据：删 Key 要整组移出路由，避免留下无 Key 的 zhihu_global。
    keys = {**ALL_KEYS, "ZHIHU_ACCESS_SECRET": "synthetic-zhihu"}
    search = local_search(providers=["zhihu", "zhihu_global", "tavily"])
    rig = Rig(tmp_path, keys, search=search, fetch=())

    rig.service.remove_key("zhihu")

    assert "ZHIHU_ACCESS_SECRET" not in rig.keys
    assert rig.config.search.providers == ["tavily"]


# ---------- 路由保存与恢复默认 ----------


def test_apply_validates_before_saving_and_publishes_new_routing_objects(tmp_path):
    rig = Rig(tmp_path, ALL_KEYS, fetch=("tavily",))
    old_search, old_fetch = rig.config.search, rig.config.fetch
    update = rig.service.apply(True, [" anysearch", "tavily", "anysearch"], ["tavily"])
    assert rig.saved == [SearchRouting(True, ["anysearch", "tavily"], ["tavily"])]
    assert (rig.config.search.providers, rig.config.fetch.providers) == (
        ["anysearch", "tavily"],
        ["tavily"],
    )
    # 进行中的回合仍持有开始时的对象：保存只替换 config 上的对象，不改动旧的。
    assert (old_search.providers, old_fetch.providers) == (["open_websearch"], ["tavily"])
    assert (update.view.search_providers, update.warm_daemon) == (["anysearch", "tavily"], False)
    with pytest.raises(SearchSettingsError) as caught:
        rig.service.apply(True, ["tavily"], ["searxng"])
    assert caught.value.reason == "fetch_unsupported"
    assert len(rig.saved) == 1 and rig.config.search.providers == ["anysearch", "tavily"]


def test_apply_rejects_enabling_an_unready_service_but_keeps_a_routed_one(probes, tmp_path):
    rig = Rig(tmp_path, ALL_KEYS, search=local_search(providers=["tavily"]), fetch=())
    with pytest.raises(SearchSettingsError) as caught:
        rig.service.apply(True, ["tavily", "searxng"], [])
    assert (caught.value.reason, caught.value.provider) == ("instance_url", "searxng")
    with pytest.raises(SearchSettingsError) as caught:
        rig.service.apply(True, ["tavily", "open_websearch"], [])
    assert (caught.value.reason, caught.value.provider) == ("daemon", "open_websearch")
    assert rig.saved == [] and probes.calls == ["instance", "daemon"]
    # 已经在路由里的本地服务即使当前不可用，也允许保留或关闭。
    routed = Rig(tmp_path / "routed", ALL_KEYS)
    assert routed.service.apply(True, ["tavily"], ["open_websearch"]).view.fetch_providers == (
        ["open_websearch"]
    )
    # 服务就绪后即可启用；保存前的重新探测会写回缓存，返回的视图立即按就绪展示。
    rig.service.view()
    calls = len(probes.calls)
    probes.daemon = True
    update = rig.service.apply(True, ["tavily", "open_websearch"], ["open_websearch"])
    assert rig.saved[-1] == SearchRouting(True, ["tavily", "open_websearch"], ["open_websearch"])
    assert rig.by_id(update.view)["open_websearch"].configured is True
    assert probes.calls[calls:] == ["daemon"]


def test_view_reuses_probe_results_but_saving_probes_again(probes, tmp_path):
    rig = Rig(tmp_path, ALL_KEYS, search=local_search(providers=["tavily"]), fetch=())
    rig.service.view()
    rig.service.view()
    assert probes.calls == ["daemon", "instance"]
    rig.now += PROBE_TTL / 2
    rig.service.view()
    assert probes.calls == ["daemon", "instance"]
    rig.now += PROBE_TTL
    rig.service.view()
    assert probes.calls == ["daemon", "instance", "daemon", "instance"]


def test_apply_offers_to_warm_daemon_only_when_it_newly_enters_routing(probes, tmp_path):
    probes.daemon = True
    rig = Rig(
        tmp_path, ALL_KEYS, search=local_search(auto_start=True, providers=["tavily"]), fetch=()
    )
    assert rig.service.apply(True, ["tavily"], []).warm_daemon is False
    assert rig.service.apply(True, ["tavily", "open_websearch"], ["open_websearch"]).warm_daemon
    assert not rig.service.apply(True, ["tavily", "open_websearch"], ["open_websearch"]).warm_daemon
    rig.service.apply(False, ["tavily"], [])
    assert rig.service.apply(True, ["tavily", "open_websearch"], []).warm_daemon
    # MCP (stdio) 传输不使用 HTTP daemon。
    rig.config.search.transport = "mcp"
    rig.service.apply(True, ["tavily"], [])
    assert rig.service.apply(True, ["tavily", "open_websearch"], []).warm_daemon is False


def test_reset_removes_local_overrides_and_returns_to_default_routing(tmp_path):
    rig = Rig(
        tmp_path,
        ALL_KEYS,
        search=local_search(enabled=False, providers=["tavily"]),
        fetch=("tavily",),
    )
    update = rig.service.reset()
    defaults = default_routing()
    assert rig.saved == [None]
    assert (
        rig.config.search.enabled,
        rig.config.search.providers,
        rig.config.fetch.providers,
    ) == (defaults.enabled, defaults.search_providers, defaults.fetch_providers)
    assert (update.view.enabled, update.view.search_providers) == (
        defaults.enabled,
        defaults.search_providers,
    )


def test_apply_reports_config_and_request_faults_as_domain_errors(tmp_path):
    rig = Rig(tmp_path, ALL_KEYS, fetch=())
    with pytest.raises(SearchSettingsError) as caught:
        rig.service.apply("yes", ["tavily"], [])
    assert caught.value.reason == "invalid_enabled"

    def unwritable(*_args) -> None:
        raise ConfigError("config.toml is read-only")

    rig.service.save_routing = unwritable
    with pytest.raises(SearchSettingsError) as caught:
        rig.service.apply(True, ["tavily"], [])
    assert (caught.value.reason, caught.value.detail) == (
        "config_unwritable",
        "config.toml is read-only",
    )
