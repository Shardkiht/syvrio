"""联网搜索设置的 HTTP 接口：临时 Vault、模拟模型，不出网。"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from syvrio.backend.entries.http.api_channel import APIChannel as WebBackend
from syvrio.backend.infra.config import (
    ChatConfig,
    Config,
    FetchConfig,
    LLMConfig,
    RetrievalConfig,
    SearchConfig,
    default_routing,
    load_config,
    read_api_key,
)
from syvrio.backend.infra.llm import LiteLLMChatModel
from syvrio.backend.infra.llm.models import AssistantTurn
from syvrio.backend.modules.memory.background import distillation
from syvrio.backend.modules.memory.service.core import MemoryService
from syvrio.backend.modules.search.models import (
    ProviderError,
    ProviderErrorKind,
    QuotaSnapshot,
)
from syvrio.backend.modules.search.service.quota import QuotaSnapshots
from tests.support.resident_api import create_app
from tests.support.search_settings import NOW, Probes, Source, guard_network, local_search

pytestmark = pytest.mark.web

BASE_URL = "http://127.0.0.1:8746"
SETTINGS = "/api/search/settings"
ROUTING = "/api/search/routing"
PROVIDER_IDS = [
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
# 入口配置里带有注释：保存路由写主库 settings 表，不改动静态 TOML 文件。
CONFIG = """\
# 开发环境配置
vault = "{vault}"
runtime = "{runtime}"

[backup]
enabled = false  # 不自动备份
"""


@pytest.fixture(autouse=True)
def offline(monkeypatch) -> None:
    guard_network(monkeypatch)


@pytest.fixture(autouse=True)
def probes(monkeypatch) -> Probes:
    # 默认当作本机既没有 SearXNG 实例，也没有 open-websearch daemon。
    return Probes(monkeypatch)


def start(
    tmp_path, monkeypatch, *, search: SearchConfig | None = None, fetch: list[str] | None = None
) -> WebBackend:
    """启动只路由 open-websearch 的临时后端；本机服务探测与 daemon 启动都不真实执行。"""
    monkeypatch.setattr("syvrio.backend.infra.llm.catalog.model_metadata", lambda _: {})
    monkeypatch.setattr(distillation, "ask", lambda *args: distillation.Result(memories=[]))
    # 路由保存后的后台探活不得真的去拉起本机 daemon。
    monkeypatch.setattr(
        "syvrio.backend.bootstrap.application.composition.warm_search_daemon",
        Mock(return_value=None),
    )
    path = tmp_path / "service.toml"
    # TOML 基本字符串里反斜杠是转义符；用 POSIX 形式写入，Windows 路径才不会解析失败。
    path.write_text(
        CONFIG.format(
            vault=(tmp_path / "vault").as_posix(), runtime=(tmp_path / "runtime").as_posix()
        ),
        encoding="utf-8",
    )
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(
            provider="custom", model="fake", api_key_env="SYVRIO_WEB_TEST_KEY", base_url=""
        ),
        chat=ChatConfig(
            auto_recall=0, recall_rewrite=False, extract_on_exit=False, max_tool_steps=4
        ),
        retrieval=RetrievalConfig(method="keyword"),
        search=search or local_search(),
        fetch=FetchConfig(providers=["open_websearch"] if fetch is None else fetch),
    )
    service = MemoryService(config, config_path=path)
    service.initialize_files()
    owner = WebBackend(service=service)
    owner.warm_search_later = Mock()
    owner.startup()
    return owner


@pytest.fixture
def backend(tmp_path, monkeypatch):
    owner = start(tmp_path, monkeypatch)
    yield owner
    owner.shutdown()


@pytest.fixture
def client(backend):
    return TestClient(create_app(backend, autostart=False), base_url=BASE_URL)


def provider(view: dict, name: str) -> dict:
    return next(item for item in view["providers"] if item["id"] == name)


def error(response) -> tuple[int, str]:
    body = response.json()
    assert set(body["error"]) == {"code", "message"}, body
    return response.status_code, body["error"]["code"]


# ---------- 读取 ----------


def test_the_view_describes_every_provider_and_never_carries_key_material(client):
    saved = client.put("/api/search/providers/tavily/key", json={"api_key": "synthetic-secret"})
    assert "synthetic-secret" not in saved.text

    response = client.get(SETTINGS)

    assert response.status_code == 200
    view = response.json()
    assert [item["id"] for item in view["providers"]] == PROVIDER_IDS
    assert (view["enabled"], view["transport"]) == (True, "http")
    assert (view["search_providers"], view["fetch_providers"]) == (["open_websearch"],) * 2
    tavily = provider(view, "tavily")
    assert (tavily["kind"], tavily["has_key"], tavily["auth_mode"], tavily["key_required"]) == (
        "cloud",
        True,
        "key",
        True,
    )
    # 云端供应商恒为已配置；本地服务要看运行条件。
    assert (tavily["configured"], tavily["unconfigured"]) == (True, "")
    local = provider(view, "open_websearch")
    assert (local["kind"], local["auth_mode"], local["has_key"], local["credential_name"]) == (
        "local",
        "local",
        False,
        "",
    )
    assert (local["configured"], local["unconfigured"]) == (False, "daemon")
    searxng = provider(view, "searxng")
    assert (searxng["kind"], searxng["fetch"], searxng["fetch_reason"]) == (
        "self_hosted",
        False,
        "unsupported",
    )
    # 默认地址上没有实例应答时如实报告未配置。
    assert (searxng["configured"], searxng["unconfigured"]) == (False, "instance_url")
    assert set(tavily["usage"]) == {"month", "search", "fetch"}
    assert "synthetic-secret" not in response.text


def test_reading_settings_never_contacts_a_quota_endpoint(client, backend, monkeypatch):
    quotas = QuotaSnapshots(clock=lambda: NOW)
    source = Source("exa", QuotaSnapshot("exa", 1000, 896, None, "", "upstream", NOW))
    quotas.register(source)
    monkeypatch.setattr(backend.app_service.search_settings, "quotas", quotas)

    view = client.get(SETTINGS).json()
    view = client.get(SETTINGS).json()

    assert source.calls == 0
    assert (provider(view, "exa")["quota_supported"], provider(view, "exa")["quota"]) == (
        True,
        None,
    )
    # 没有登记官方接口的供应商如实报告「不支持」。
    assert provider(view, "tavily")["quota_supported"] is False


def test_explicit_refresh_calls_only_the_registered_official_endpoint(client, backend, monkeypatch):
    quotas = QuotaSnapshots(clock=lambda: NOW)
    source = Source("exa", QuotaSnapshot("exa", 1000, 896, None, "", "upstream", NOW))
    quotas.register(source)
    monkeypatch.setattr(backend.app_service.search_settings, "quotas", quotas)

    refreshed = client.post("/api/search/providers/exa/quota/refresh").json()
    unsupported = client.post("/api/search/providers/tavily/quota/refresh").json()

    assert (refreshed["supported"], refreshed["provider"]["id"]) == (True, "exa")
    assert (refreshed["quota"]["remaining"], refreshed["quota"]["source"]) == (896, "upstream")
    assert (unsupported["supported"], unsupported["quota"], source.calls) == (False, None, 1)


def test_the_view_reports_this_month_s_local_request_counts(client, backend):
    usage = backend.app_service.search_settings.usage
    usage.note("tavily", "search")
    usage.note("tavily", "search")
    usage.note("exa", "fetch")

    view = client.get(SETTINGS).json()

    assert provider(view, "tavily")["usage"]["search"] == 2
    assert provider(view, "tavily")["usage"]["month"]
    assert provider(view, "exa")["usage"]["fetch"] == 1
    assert (provider(view, "exa")["usage"]["search"], provider(view, "you")["usage"]["fetch"]) == (
        0,
        0,
    )


# ---------- 路由 ----------


def test_saving_routing_keeps_comments_and_publishes_the_new_routing(client, backend):
    body = {
        "enabled": True,
        "search_providers": ["open_websearch", " open_websearch "],
        "fetch_providers": [],
    }

    response = client.patch(ROUTING, json=body)

    assert response.status_code == 200, response.text
    view = response.json()
    # 重复与空白项被规整掉；auto_start 关闭时不需要后台探活。
    assert (view["search_providers"], view["fetch_providers"], view["warm_daemon"]) == (
        ["open_websearch"],
        [],
        False,
    )
    text = backend.service.config_path.read_text(encoding="utf-8")
    for kept in ("# 开发环境配置", "# 不自动备份", "enabled = false"):
        assert kept in text
    assert "[search]" not in text and "[fetch]" not in text
    reloaded = load_config(backend.service.config_path)
    assert (reloaded.search.enabled, reloaded.search.providers, reloaded.fetch.providers) == (
        True,
        ["open_websearch"],
        [],
    )
    # 保存后原位发布：常驻后端不重启就读到新路由。
    assert backend.service.config.fetch.providers == []


def test_reset_removes_local_overrides_and_returns_to_the_default_routing(client, backend):
    changed = {"enabled": True, "search_providers": ["open_websearch"], "fetch_providers": []}
    assert client.patch(ROUTING, json=changed).status_code == 200

    response = client.post(f"{ROUTING}/reset")

    assert response.status_code == 200, response.text
    defaults = default_routing()
    view = response.json()
    assert (view["enabled"], view["search_providers"], view["fetch_providers"]) == (
        defaults.enabled,
        list(defaults.search_providers),
        list(defaults.fetch_providers),
    )
    assert load_config(backend.service.config_path).fetch.providers == list(
        defaults.fetch_providers
    )
    assert "# 开发环境配置" in backend.service.config_path.read_text(encoding="utf-8")


def test_a_local_service_that_is_not_ready_cannot_be_newly_enabled(tmp_path, monkeypatch, probes):
    # 路由里只有云端供应商：本地服务都是被「新启用」的。
    owner = start(
        tmp_path,
        monkeypatch,
        search=local_search(providers=["anysearch"]),
        fetch=["anysearch"],
    )

    def routing(names: list[str]) -> dict:
        return {"enabled": True, "search_providers": ["anysearch", *names], "fetch_providers": []}

    try:
        client = TestClient(create_app(owner, autostart=False), base_url=BASE_URL)
        for names in (["open_websearch"], ["searxng"]):
            assert error(client.patch(ROUTING, json=routing(names))) == (
                422,
                "search_invalid_routing",
            )
        # 服务就绪后可以启用，保存后的视图不会把它又报成未配置。
        probes.daemon = probes.instance = True
        response = client.patch(ROUTING, json=routing(["open_websearch", "searxng"]))
        assert response.status_code == 200, response.text
        view = response.json()
        assert view["search_providers"] == ["anysearch", "open_websearch", "searxng"]
        for name in ("open_websearch", "searxng"):
            assert (provider(view, name)["configured"], provider(view, name)["unconfigured"]) == (
                True,
                "",
            )
    finally:
        owner.shutdown()


def test_enabling_the_daemon_with_auto_start_offers_a_background_warmup(
    tmp_path, monkeypatch, probes
):
    owner = start(tmp_path, monkeypatch, search=local_search(enabled=False, auto_start=True))
    try:
        client = TestClient(create_app(owner, autostart=False), base_url=BASE_URL)
        probes.daemon = True
        body = {"enabled": True, "search_providers": ["open_websearch"], "fetch_providers": []}

        first = client.patch(ROUTING, json=body).json()
        again = client.patch(ROUTING, json=body).json()

        # 只在 daemon 第一次进入路由时提示后台探活，由装配方决定是否启动。
        assert (first["warm_daemon"], again["warm_daemon"]) == (True, False)
        owner.warm_search_later.assert_called_once_with()
    finally:
        owner.shutdown()


# ---------- Key、暂停、额度 ----------


def test_keys_travel_only_through_the_credential_store(client):
    saved = client.put("/api/search/providers/tavily/key", json={"api_key": "  synthetic  "})

    assert (saved.status_code, saved.json()["warm_daemon"]) == (200, False)
    assert read_api_key("TAVILY_API_KEY") == "synthetic"
    # 响应里只有 has_key 布尔量，Key 本身不出现。
    assert "synthetic" not in saved.text
    assert provider(saved.json(), "tavily")["auth_mode"] == "key"

    removed = client.delete("/api/search/providers/tavily/key")

    assert removed.status_code == 200
    assert not read_api_key("TAVILY_API_KEY")
    assert provider(removed.json(), "tavily")["auth_mode"] == "anonymous"


def test_removing_a_required_key_takes_its_provider_out_of_routing(client, backend):
    body = {
        "enabled": True,
        "search_providers": ["tavily", "open_websearch"],
        "fetch_providers": [],
    }
    client.put("/api/search/providers/tavily/key", json={"api_key": "synthetic"})
    assert client.patch(ROUTING, json=body).status_code == 200

    removed = client.delete("/api/search/providers/tavily/key")

    assert removed.status_code == 200, removed.text
    assert removed.json()["search_providers"] == ["open_websearch"]
    assert load_config(backend.service.config_path).search.providers == ["open_websearch"]
    assert client.get(SETTINGS).json()["search_providers"] == ["open_websearch"]


def test_resume_clears_a_quota_pause(client, backend):
    pauses = backend.app_service.search_settings.pauses
    pauses.note_error(
        "tavily",
        ProviderError(
            "tavily", ProviderErrorKind.QUOTA, "exhausted", pause_reason="plan_usage_limit"
        ),
    )
    paused = provider(client.get(SETTINGS).json(), "tavily")
    assert (paused["paused"], paused["pause_reason"]) == (True, "plan_usage_limit")

    resumed = client.post("/api/search/providers/tavily/resume")

    assert (resumed.status_code, resumed.json()["warm_daemon"]) == (200, False)
    assert provider(resumed.json(), "tavily")["paused"] is False


# ---------- 错误映射 ----------


@pytest.mark.parametrize(
    ("method", "url", "body", "status", "code"),
    [
        ("post", "/api/search/providers/nope/quota/refresh", None, 404, "search_unknown_provider"),
        ("post", "/api/search/providers/nope/resume", None, 404, "search_unknown_provider"),
        # 本地与自托管供应商没有 Key 可管。
        (
            "put",
            "/api/search/providers/open_websearch/key",
            {"api_key": "synthetic"},
            400,
            "search_key_not_supported",
        ),
        ("delete", "/api/search/providers/searxng/key", None, 400, "search_key_not_supported"),
        # 必需 Key 缺失时不能启用云端供应商。
        (
            "patch",
            ROUTING,
            {
                "enabled": True,
                "search_providers": ["open_websearch", "tavily"],
                "fetch_providers": [],
            },
            422,
            "search_key_required",
        ),
        (
            "patch",
            ROUTING,
            {"enabled": True, "search_providers": [], "fetch_providers": ["open_websearch"]},
            422,
            "search_invalid_routing",
        ),
        # SearXNG 没有抓取能力。
        (
            "patch",
            ROUTING,
            {
                "enabled": True,
                "search_providers": ["open_websearch"],
                "fetch_providers": ["searxng"],
            },
            422,
            "search_invalid_routing",
        ),
        ("put", "/api/search/providers/tavily/key", {"api_key": "   "}, 422, "search_invalid_key"),
    ],
)
def test_rejections_are_mapped_to_stable_error_codes(client, method, url, body, status, code):
    # Client.delete() 不接受 json=，带请求体的 DELETE 走通用 request()。
    response = client.request(method.upper(), url, json=body)
    assert error(response) == (status, code)
    assert response.json()["error"]["message"]
    # 被拒绝的保存不落盘。
    assert client.get(SETTINGS).json()["search_providers"] == ["open_websearch"]


def test_error_messages_name_the_provider_or_the_limit_but_nothing_else(client):
    unknown = client.post("/api/search/providers/nope/resume").json()["error"]["message"]
    assert "nope" in unknown
    rejected = client.put("/api/search/providers/tavily/key", json={"api_key": "   "}).json()[
        "error"
    ]["message"]
    assert "4096" in rejected


def test_faults_are_reported_without_leaking_their_details(client, backend, monkeypatch):
    settings = backend.app_service.search_settings
    quotas = QuotaSnapshots(clock=lambda: NOW)
    quotas.register(Source("exa", error=RuntimeError("synthetic upstream detail")))
    monkeypatch.setattr(settings, "quotas", quotas)

    quota = client.post("/api/search/providers/exa/quota/refresh")

    assert error(quota) == (502, "search_quota_unavailable")
    assert quota.json()["error"]["message"] == "Quota for exa could not be read. Try again later."
    assert "synthetic upstream detail" not in quota.text


def test_an_unwritable_config_leaves_the_routing_untouched(client, backend, monkeypatch):
    settings = backend.app_service.search_settings

    def unwritable(*_args):
        raise OSError("synthetic private path")

    monkeypatch.setattr(settings, "save_routing", unwritable)
    body = {"enabled": True, "search_providers": ["open_websearch"], "fetch_providers": []}

    response = client.patch(ROUTING, json=body)

    assert error(response) == (422, "search_config_unwritable")
    assert "synthetic private path" not in response.text
    assert backend.service.config.fetch.providers == ["open_websearch"]


def test_an_unavailable_credential_store_is_reported_as_unavailable(client, backend, monkeypatch):
    monkeypatch.setattr(backend.app_service.search_settings, "save_key", Mock(return_value=False))

    response = client.put("/api/search/providers/tavily/key", json={"api_key": "synthetic"})

    assert error(response) == (503, "search_credential_store")
    assert not read_api_key("TAVILY_API_KEY")


# ---------- 常驻进程里的生效方式 ----------


def test_the_resident_router_and_tool_settings_follow_routing_and_credentials(
    client, backend, probes
):
    operations, _service = backend.local_operations()
    first = operations._router()
    assert [name for name in first.order if name in first.registry] == ["open_websearch"]

    # 换 Key 改变凭据版本：路由与工具规格都要重建，无需重启。
    before = backend._runtime._tool_settings()
    client.put("/api/search/providers/tavily/key", json={"api_key": "synthetic"})
    assert backend._runtime._tool_settings() != before
    second = operations._router()
    assert second is not first

    probes.instance = True
    routed = {
        "enabled": True,
        "search_providers": ["open_websearch", "searxng"],
        "fetch_providers": [],
    }
    assert client.patch(ROUTING, json=routed).status_code == 200
    third = operations._router()
    assert third is not second
    assert [name for name in third.order if name in third.registry] == ["open_websearch", "searxng"]


class GateModel(LiteLLMChatModel):
    """进入生成就停住，并记下每一轮交给模型的搜索供应商候选。"""

    def __init__(self) -> None:
        super().__init__(LLMConfig())
        self.entered = threading.Event()
        self.release = threading.Event()
        self.offered: list[list[str]] = []

    def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
        for item in tools or []:
            spec = item.get("function", item)
            if spec.get("name") == "search":
                self.offered.append(spec["parameters"]["properties"]["providers"]["items"]["enum"])
        self.entered.set()
        assert self.release.wait(timeout=10), "test model was never released"
        return AssistantTurn(content="done")


def chat(client, message: str, session_id: str | None = None) -> None:
    body = {"message": message, "session_id": session_id}
    with client.stream("POST", "/api/chat", json=body) as response:
        if response.status_code != 200:
            response.read()  # 流式响应须先读完才能取 text，否则断言信息会变成 ResponseNotRead
        assert response.status_code == 200, response.text
        for _line in response.iter_lines():
            pass


def test_a_running_turn_keeps_the_routing_it_started_with(client, backend):
    model = GateModel()
    backend._runtime.model = model
    with ThreadPoolExecutor(1) as worker:
        turn = worker.submit(chat, client, "first message")
        assert model.entered.wait(timeout=10)
        assert model.offered == [["open_websearch"]]

        # 回合进行中换 Key、改路由。
        client.put("/api/search/providers/tavily/key", json={"api_key": "synthetic"})
        routed = {
            "enabled": True,
            "search_providers": ["open_websearch", "tavily"],
            "fetch_providers": [],
        }
        assert client.patch(ROUTING, json=routed).status_code == 200

        model.release.set()
        turn.result(timeout=10)

    # 新回合读到最新路由。
    # 真实客户端在已有会话中继续发送时会带上当前会话 ID。
    chat(client, "second message", backend._conversation.current_id)
    assert model.offered == [["open_websearch"], ["open_websearch", "tavily"]]


def test_http_layer_distinguishes_config_write_error_from_validation_error(client, monkeypatch):
    from syvrio.backend.infra.config import ConfigError, ConfigWriteError
    from syvrio.backend.infra.observability import diagnostics

    assert "web.config_error" in diagnostics._EVENTS

    def raise_write(*args, **kwargs):
        raise ConfigWriteError("readonly database")

    monkeypatch.setattr("syvrio.backend.infra.llm.settings.update_config", raise_write)
    write_resp = client.post(
        "/api/settings/providers/deepseek",
        json={"action": "set_endpoint", "endpoint": "https://example.invalid/v1"},
    )
    assert write_resp.status_code == 422
    assert write_resp.json()["error"]["code"] == "config_unwritable"
    assert "Vault database" in write_resp.json()["error"]["message"]

    def raise_invalid(*args, **kwargs):
        raise ConfigError("missing service.toml")

    monkeypatch.setattr("syvrio.backend.infra.llm.settings.update_config", raise_invalid)
    invalid_resp = client.post(
        "/api/settings/providers/deepseek",
        json={"action": "set_endpoint", "endpoint": "https://example.invalid/v1"},
    )
    assert invalid_resp.status_code == 422
    assert invalid_resp.json()["error"]["code"] == "invalid_request"
    assert invalid_resp.json()["error"]["message"] == "Configuration is invalid."
