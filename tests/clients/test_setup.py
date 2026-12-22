from __future__ import annotations

import sys
import tomllib
import types

import pytest

from syvrio.backend.infra.config import (
    ChatConfig,
    Config,
    ConfigError,
    EmbeddingConfig,
    LLMConfig,
    RetrievalConfig,
    SearchConfig,
    load_config,
    toml_literal,
    write_config,
)
from syvrio.backend.infra.llm.providers import PRESETS, provider_label

pytestmark = pytest.mark.config


@pytest.fixture(autouse=True)
def local_search_services(monkeypatch):
    """向导对本地服务的就绪判断不依赖本机是否装了 Node.js，也不探测本机端口。"""
    from syvrio.backend.modules.search.service import settings as search_settings

    monkeypatch.setattr(search_settings, "daemon_ready", lambda search: True)
    monkeypatch.setattr(search_settings, "instance_reachable", lambda url: False)


def _chunk(**delta):
    """构造只含 delta 的流式分片。"""
    return {"choices": [{"delta": delta}]}


def _reply(content="ok"):
    """LiteLLM 非流式响应的最小形状。"""
    message = types.SimpleNamespace(content=content)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


def _stub_completion(monkeypatch, calls, result=None, **attrs):
    """把 client._litellm 换成记录调用参数的哑对象。"""
    from syvrio.backend.infra.llm import client

    def completion(**kwargs):
        calls.append(kwargs)
        if result is not None:
            return result
        return iter([_chunk(content="ok")]) if kwargs.get("stream") else _reply()

    fake = types.SimpleNamespace(completion=completion, **attrs)
    monkeypatch.setattr(client, "_litellm", lambda: fake)
    return fake


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("deepseek", "deepseek-flash", "deepseek/deepseek-flash"),
        ("siliconflow", "deepseek-ai/DeepSeek-V3", "openai/deepseek-ai/DeepSeek-V3"),
        ("amd", "DeepSeek-V4.1-Flash", "openai/DeepSeek-V4.1-Flash"),
        ("openai", "gpt-4o-mini", "openai/gpt-4o-mini"),
        ("openai", "openai/gpt-4o-mini", "openai/gpt-4o-mini"),
        ("custom", "qwen-max", "openai/qwen-max"),
    ],
)
def test_litellm_model_names(provider, model, expected):
    assert LLMConfig(provider=provider, model=model).litellm_model() == expected


@pytest.mark.parametrize(
    ("provider", "label", "base_url", "env_name", "model"),
    [
        (
            "sensenova",
            "商汤 SenseNova",
            "https://token.sensenova.cn/v1",
            "SENSENOVA_API_KEY",
            "sensenova-6.7-flash-lite",
        ),
        (
            "amd",
            "AMD Radeon Cloud",
            "https://developer.amd.com.cn/radeon/api/v1",
            "AMD_API_KEY",
            "DeepSeek-V4.1-Flash",
        ),
    ],
)
def test_openai_compatible_presets_share_one_wiring(
    tmp_path, monkeypatch, isolate_llm_credentials, provider, label, base_url, env_name, model
):
    from syvrio.backend.infra.llm import client

    preset = next(item for item in PRESETS if item.key == provider)
    assert (preset.label, preset.base_url, preset.api_key_env) == (label, base_url, env_name)
    assert provider_label(provider) == label
    assert {"deepseek", "siliconflow", "dashscope", "sensenova", "amd", "custom"} <= {
        item.key for item in PRESETS
    }
    isolate_llm_credentials[env_name] = f"synthetic-{provider}"
    llm = LLMConfig(provider=provider, base_url=base_url, model=model, api_key_env=env_name)
    path = tmp_path / "service.toml"
    write_config(path, Config(vault=tmp_path / "vault", llm=llm))
    assert load_config(path).llm == llm

    calls: list[dict] = []
    _stub_completion(monkeypatch, calls)
    client.complete(llm, [{"role": "user", "content": "test"}])
    assert calls == [
        {
            "model": f"openai/{model}",
            "messages": [{"role": "user", "content": "test"}],
            "api_key": f"synthetic-{provider}",
            "timeout": llm.timeout,
            "num_retries": llm.num_retries,
            "api_base": base_url,
        }
    ]


@pytest.mark.parametrize("temperature", [None, 0.3])
def test_optional_temperature_roundtrips_and_only_explicit_values_are_sent(
    tmp_path, monkeypatch, isolate_llm_credentials, temperature
):
    from syvrio.backend.infra.llm import client
    from syvrio.backend.infra.persistence.settings import read_setting

    path = tmp_path / "service.toml"
    write_config(
        path,
        Config(
            vault=tmp_path / "vault",
            llm=LLMConfig(
                provider="qianwen",
                model="kimi-k3.1-pro",
                api_key_env="QIANWEN_API_KEY",
                temperature=temperature,
            ),
        ),
    )
    config = load_config(path)
    assert config.llm.temperature == temperature
    # 只有显式值进入主库设置；未设置时保持缺省。
    stored_llm = read_setting(config.paths(path), "llm") or {}
    assert ("temperature" in stored_llm) == (temperature is not None)

    calls: list[dict] = []
    _stub_completion(monkeypatch, calls, completion_cost=lambda **_: 0)
    isolate_llm_credentials["QIANWEN_API_KEY"] = "synthetic-key"
    messages = [{"role": "user", "content": "ping"}]
    client.complete(config.llm, messages)
    client.LiteLLMChatModel(config.llm).chat(messages, [], on_delta=lambda _: None)
    assert len(calls) == 2
    for call in calls:
        assert call.get("temperature") == temperature

    config.llm.temperature = None
    write_config(path, config)
    assert load_config(path).llm.temperature is None
    assert "temperature" not in (read_setting(config.paths(path), "llm") or {})


@pytest.mark.parametrize("mode", ["", "disabled"])
def test_spark_contract_uses_maas_params_and_thinking(mode, monkeypatch, isolate_llm_credentials):
    from syvrio.backend.infra.llm import client
    from syvrio.backend.infra.llm.catalog import supported_params

    preset = next(item for item in PRESETS if item.key == "spark")
    assert (preset.base_url, preset.api_key_env, provider_label("spark")) == (
        "https://maas-api.cn-huabei-1.xf-yun.com/v2",
        "SPARK_API_KEY",
        "讯飞星火",
    )
    # MaaS 不接受 OpenAI 的 reasoning_effort，只提供 thinking 开关。
    assert "reasoning_effort" not in supported_params("openai/spark-x2.6")
    assert "tools" in supported_params("openai/spark-x2.6")

    calls: list[dict] = []
    _stub_completion(monkeypatch, calls)
    isolate_llm_credentials["SPARK_API_KEY"] = "synthetic-key"
    config = LLMConfig(
        provider="spark",
        model="spark-x2.6",
        base_url=preset.base_url,
        api_key_env=preset.api_key_env,
        reasoning_effort="high",
        spark_thinking=mode,
        temperature=0.3,
    )
    tools = [{"type": "function", "function": {"name": "synthetic_tool", "parameters": {}}}]
    client.complete(
        config,
        [{"role": "user", "content": "合成输入"}],
        tools=tools,
        response_format={"type": "json_object"},
        max_tokens=128,
    )
    sent = calls[0]
    assert sent["model"] == "openai/spark-x2.6" and sent["api_base"] == preset.base_url
    assert sent["api_key"] == "synthetic-key"
    assert sent["tools"] == tools and sent["max_completion_tokens"] == 128
    assert not {"temperature", "reasoning_effort", "response_format", "max_tokens"} & sent.keys()
    assert sent.get("extra_body") == ({"thinking": {"type": mode}} if mode else None)
    assert "fallbacks" not in sent


def test_spark_streaming_preserves_deltas_and_usage(monkeypatch, isolate_llm_credentials):
    from syvrio.backend.infra.llm import client

    calls: list[dict] = []
    chunks = [
        _chunk(content="合成"),
        {**_chunk(content="回复"), "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
    ]
    _stub_completion(monkeypatch, calls, result=iter(chunks), completion_cost=lambda **_: 0)
    isolate_llm_credentials["SPARK_API_KEY"] = "synthetic-key"
    config = LLMConfig(
        provider="spark",
        model="spark-x2.6",
        api_key_env="SPARK_API_KEY",
        reasoning_effort="high",
        spark_thinking="disabled",
    )
    deltas: list[str] = []
    result = client.LiteLLMChatModel(config).chat(
        [{"role": "user", "content": "合成输入"}], [], on_delta=deltas.append
    )
    assert result.content == "合成回复" and deltas == ["合成", "回复"]
    assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (3, 2)
    assert calls[0]["stream"] is True
    assert calls[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert not {"temperature", "reasoning_effort", "stream_options"} & calls[0].keys()


def test_streaming_tool_arguments_keep_identity_and_explicit_index_order():
    from syvrio.backend.infra.llm.stream import _StreamAccumulator

    parser = _StreamAccumulator(lambda _: None, None)
    parser.feed(
        _chunk(
            tool_calls=[
                {"index": 1, "id": "second", "function": {"name": "fetch", "arguments": '{"b":'}},
                {"index": 0, "id": "first", "function": {"name": "search", "arguments": {"a": 1}}},
                {"id": "third", "function": {"name": "search", "arguments": '{"c":3}'}},
            ]
        )
    )
    # 后续分片只带 id：必须归并到同一个调用，而不是按位置错配。
    parser.feed(_chunk(tool_calls=[{"id": "second", "function": {"arguments": "2}"}}]))
    assert [(call.id, call.arguments) for call in parser.finish().tool_calls] == [
        ("first", {"a": 1}),
        ("second", {"b": 2}),
        ("third", {"c": 3}),
    ]


@pytest.mark.parametrize("arguments", ["{", "null"])
def test_streaming_rejects_invalid_tool_arguments(arguments):
    from syvrio.backend.infra.llm.stream import ChatModelError, _StreamAccumulator

    parser = _StreamAccumulator(lambda _: None, None)
    parser.feed(
        _chunk(
            tool_calls=[{"id": "synthetic", "function": {"name": "search", "arguments": arguments}}]
        )
    )
    with pytest.raises(ChatModelError, match="arguments"):
        parser.finish()


def test_write_config_roundtrip_covers_all_sections(tmp_path):
    path = tmp_path / "service.toml"
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(
            provider="siliconflow",
            base_url="https://api.siliconflow.cn/v1",
            model="deepseek-ai/DeepSeek-V3",
            api_key_env="SILICONFLOW_API_KEY",
            reasoning_effort="medium",
            num_retries=1,
        ),
        chat=ChatConfig(context_window=65001, recall_rewrite=False, recall_context_turns=4),
        retrieval=RetrievalConfig(
            method="vector",
            embedding=EmbeddingConfig(
                backend="api",
                model="BAAI/bge-m3",
                provider="dashscope",
                base_url="https://dashscope.example/v1",
                api_key_env="DASHSCOPE_API_KEY",
            ),
        ),
        search=SearchConfig(
            enabled=False,
            providers=["open_websearch"],
            transport="mcp",
            engines=["baidu", "sogou"],
            fallback_engines=["duckduckgo"],
            max_requests=7,
            cache_ttl=0,
        ),
    )

    write_config(path, config)
    assert "fallbacks" not in path.read_text(encoding="utf-8")
    loaded = load_config(path)

    assert (loaded.llm, loaded.chat, loaded.retrieval, loaded.search) == (
        config.llm,
        config.chat,
        config.retrieval,
        config.search,
    )
    assert loaded.vault == config.vault
    assert not (tmp_path / "syvrio.toml.tmp").exists()


@pytest.mark.parametrize(
    ("configured", "expected"),
    [(None, 200_000), (-1, 50_000), (4000, 50_000), (50_001, 50_001)],
)
def test_load_context_uses_config_only_above_floor(tmp_path, configured, expected):
    from syvrio.backend.infra.persistence.settings import write_setting

    path = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    path.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    if configured is not None:
        write_setting(Config(vault=vault).paths(path), "chat", {"context_window": configured})
    assert load_config(path).chat.context_window == expected


def test_load_config_reports_invalid_toml(tmp_path):
    path = tmp_path / "service.toml"
    path.write_text("[backup\nenabled = true\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="TOML 语法错误"):
        load_config(path)


def test_load_config_rejects_wrong_types_and_ranges(tmp_path):
    from syvrio.backend.infra.persistence.settings import delete_setting, write_setting

    entry = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    entry.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    paths = Config(vault=vault).paths(entry)
    search = entry.with_name("search.toml")
    for content, message in [
        ("[search]\nmax_requests = 0\n", "必须大于 0"),
        ("[search]\nmax_requests = 1.5\n", "必须是整数"),
        ('[search]\nmax_requests = "nine"\n', "必须是整数"),
    ]:
        search.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError, match=message):
            load_config(entry)
    search.write_text("", encoding="utf-8")
    for key, payload, message in [
        ("chat", {"context_window": "big"}, "必须是整数"),
        ("chat", {"compact_threshold": 1.5}, "必须在 0 到 1 之间"),
        ("search_routing", {"enabled": "yes"}, "必须是布尔值"),
        ("search_routing", {"providers": [1, 2]}, "必须是字符串"),
        ("llm", {"spark_thinking": "high"}, "llm.spark_thinking"),
    ]:
        write_setting(paths, key, payload)
        with pytest.raises(ConfigError, match=message):
            load_config(entry)
        delete_setting(paths, key)


def test_write_config_escapes_special_characters(tmp_path):
    quoted = 'vault "quoted" \\ path\x7f'
    static_path = tmp_path / "static.toml"
    write_config(
        static_path,
        Config(
            vault=tmp_path / quoted,
            retrieval=RetrievalConfig(embedding=EmbeddingConfig(query_prefix=f"prefix {quoted}")),
        ),
    )
    loaded = load_config(static_path)
    assert loaded.vault == tmp_path / quoted
    assert loaded.retrieval.embedding.query_prefix == f"prefix {quoted}"

    write_config(
        tmp_path / "service.toml",
        Config(vault=tmp_path / "vault", llm=LLMConfig(model='model "quoted" \\ \x7f')),
    )
    assert load_config(tmp_path / "service.toml").llm.model == 'model "quoted" \\ \x7f'
    value = '中文 "quote" \\ backslash \x7f'
    assert tomllib.loads(f"value = {toml_literal(value)}")["value"] == value


def test_load_config_defaults_to_hybrid_local_and_ready_search(tmp_path):
    loaded = load_config(tmp_path / "service.toml")

    assert loaded.retrieval.method == "hybrid"
    assert loaded.retrieval.embedding.backend == "local"
    assert loaded.retrieval.embedding.model == "BAAI/bge-small-zh-v1.5"
    assert loaded.search.auto_start is True
    assert loaded.search.engines == ["bing"]
    assert loaded.search.fetch_timeout == 45.0


def test_vault_precedence_config_then_env(tmp_path, monkeypatch):
    path = tmp_path / "syvrio.toml"
    configured = tmp_path / "configured"
    path.write_text(f'vault = "{configured.as_posix()}"\n', encoding="utf-8")
    monkeypatch.setenv("SYVRIO_VAULT", str(tmp_path / "from-env"))

    # 与测试隔离口径一致：显式配置的 vault 优先，环境变量只补默认值。
    assert load_config(path).vault == configured

    path.write_text("", encoding="utf-8")
    assert load_config(path).vault == tmp_path / "from-env"


def test_resolve_config_path_uses_env_or_home_config(tmp_path, monkeypatch):
    from pathlib import Path

    from syvrio.backend.infra.config import resolve_config_path

    (tmp_path / "syvrio.toml").write_text("vault = 'local'\n", encoding="utf-8")
    env_path = tmp_path / "isolated.toml"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SYVRIO_CONFIG", raising=False)
    assert resolve_config_path(None) == tmp_path / "syvrio" / "config" / "service.toml"

    monkeypatch.setenv("SYVRIO_CONFIG", str(env_path))
    assert resolve_config_path(None) == env_path


@pytest.mark.parametrize("provider", ["openai", "ollama"])
def test_model_requests_never_use_environment_credentials(
    monkeypatch, isolate_llm_credentials, provider
):
    from syvrio.backend.infra.llm import client

    monkeypatch.setenv("OPENAI_API_KEY", "environment-only")
    config = LLMConfig(provider=provider, api_key_env="OPENAI_API_KEY")
    # 环境变量永远不算凭据：读 key 只查凭据库。
    assert config.api_key() is None
    received = []

    def completion(**kwargs):
        received.append(kwargs["api_key"])
        return iter([]) if kwargs.get("stream") else _reply()

    def embedding(**kwargs):
        received.append(kwargs["api_key"])
        return {"data": [{"embedding": [0.1]}]}

    monkeypatch.setattr(
        client,
        "_litellm",
        lambda: types.SimpleNamespace(completion=completion, embedding=embedding),
    )
    model = client.LiteLLMChatModel(config)
    requests = [
        lambda: model.chat([], []),
        lambda: model.chat([], [], on_delta=lambda _: None),
        lambda: client.embed_texts(config, ["example"]),
    ]
    if provider == "openai":
        for request in requests:
            with pytest.raises(client.ChatModelError, match="API key"):
                request()
        assert not received
        isolate_llm_credentials["OPENAI_API_KEY"] = "stored"
    for request in requests:
        request()
    assert received == ["stored" if provider == "openai" else "local"] * len(requests)


def test_provider_model_cache_serves_reads_and_respects_refresh_and_key(monkeypatch):
    from syvrio.backend.infra.llm import catalog as llm_catalog

    config = LLMConfig()
    calls = []
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    monkeypatch.setattr(
        llm_catalog,
        "_fetch_provider_models_uncached",
        lambda cfg, timeout, api_key: calls.append(1) or {"model-a": llm_catalog.CatalogModel()},
    )
    llm_catalog.clear_model_cache()
    try:
        # 只读接口不触发请求；fetch 命中缓存，refresh 与换 key 才重新拉取。
        assert llm_catalog.cached_provider_models(config) is None
        assert llm_catalog.fetch_provider_models(config) == ["model-a"]
        assert llm_catalog.fetch_provider_models(config) == ["model-a"]
        assert llm_catalog.cached_provider_models(config) == ["model-a"]
        assert len(calls) == 1

        assert llm_catalog.fetch_provider_models(config, refresh=True) == ["model-a"]
        assert len(calls) == 2

        monkeypatch.setattr(LLMConfig, "api_key", lambda self: "different-workspace-key")
        assert llm_catalog.cached_provider_models(config) is None
        assert llm_catalog.fetch_provider_models(config) == ["model-a"]
        assert len(calls) == 3
    finally:
        llm_catalog.clear_model_cache()


def test_supported_params_depend_on_the_model_family():
    from syvrio.backend.infra.llm import model_metadata, supported_params

    info = model_metadata("openai/gpt-4o-mini")
    assert info.get("max_input_tokens", 0) > 0
    assert "reasoning_effort" in supported_params("openai/gpt-4o-mini")
    # 硅基流动等自定义端点用 openai/ 前缀；未知 id 不能套用通用 OpenAI 参数表。
    assert supported_params("openai/deepseek-ai/DeepSeek-V4.1-Flash") == ()


@pytest.mark.parametrize("before_first", [True, False])
def test_cancellable_transport_closes_without_waiting_for_tokens(
    monkeypatch, before_first, isolate_llm_credentials
):
    import asyncio
    from threading import Event
    from types import SimpleNamespace

    from syvrio.backend.infra.llm import client

    cancel = Event()
    closed = []

    async def chunks():
        try:
            yield _chunk(content="partial")
            cancel.set()
            await asyncio.sleep(60)
        finally:
            closed.append("stream")

    async def completion(**kwargs):
        if before_first:
            try:
                cancel.set()
                await asyncio.sleep(60)
            finally:
                closed.append("request")
        return chunks()

    fake = SimpleNamespace(acompletion=completion, completion_cost=lambda **kw: 0)
    monkeypatch.setattr(client, "_litellm", lambda: fake)
    isolate_llm_credentials["SPARK_API_KEY"] = "synthetic-key"
    config = LLMConfig(provider="spark", model="spark-x2.6", api_key_env="SPARK_API_KEY")
    deltas = []
    with pytest.raises(client.GenerationCancelled):
        client.LiteLLMChatModel(config).chat([], [], on_delta=deltas.append, cancel=cancel)
    assert closed == (["request"] if before_first else ["stream"])
    assert deltas == ([] if before_first else ["partial"])


def test_cancellable_transport_aggregates_text_usage_and_tool_fragments(
    monkeypatch, isolate_llm_credentials
):
    from threading import Event
    from types import SimpleNamespace

    from syvrio.backend.infra.llm import client

    sent = []

    async def chunks():
        yield _chunk(
            content="hello",
            tool_calls=[
                {"index": 0, "id": "one", "function": {"name": "search", "arguments": '{"query":'}}
            ],
        )
        yield {
            **_chunk(tool_calls=[{"index": 0, "function": {"arguments": '"example"}'}}]),
            "usage": {"prompt_tokens": 4, "completion_tokens": 3},
        }

    async def completion(**kwargs):
        sent.append(kwargs)
        return chunks()

    monkeypatch.setattr(
        client,
        "_litellm",
        lambda: SimpleNamespace(acompletion=completion, completion_cost=lambda **kw: 0),
    )
    isolate_llm_credentials["SPARK_API_KEY"] = "synthetic-key"
    config = LLMConfig(provider="spark", model="spark-x2.6", api_key_env="SPARK_API_KEY")
    deltas = []
    reply = client.LiteLLMChatModel(config).chat([], [], on_delta=deltas.append, cancel=Event())
    assert reply.content == "hello" and deltas == ["hello"]
    assert reply.tool_calls[0].arguments == {"query": "example"}
    assert (reply.usage.prompt_tokens, reply.usage.completion_tokens) == (4, 3)
    assert sent[0]["stream"] is True and "stream_options" not in sent[0]


@pytest.mark.parametrize("outcome", ["done", "shared", "error"])
def test_stream_respects_litellm_transport_ownership(monkeypatch, outcome, isolate_llm_credentials):
    from threading import Event
    from types import SimpleNamespace

    import openai
    from litellm.llms.openai.common_utils import BaseOpenAILLM

    from syvrio.backend.infra.llm import client

    events = []

    class Transport:
        async def aclose(self):
            events.append("transport closed")

    transport = Transport()

    class OwnedClient:
        def __init__(self, **kwargs):
            assert kwargs["http_client"] is transport

    async def stream():
        try:
            yield _chunk(content="ok")
        finally:
            events.append("stream closed")

    async def completion(**kwargs):
        if outcome == "shared":
            assert "client" not in kwargs
        else:
            assert isinstance(kwargs["client"], OwnedClient)
        if outcome == "error":
            raise RuntimeError("synthetic provider failure")
        return stream()

    monkeypatch.setattr(BaseOpenAILLM, "get_async_http_client", lambda: transport)
    monkeypatch.setattr(openai, "AsyncOpenAI", OwnedClient)
    monkeypatch.setattr(
        client,
        "_litellm",
        lambda: SimpleNamespace(
            acompletion=completion, aclient_session=transport if outcome == "shared" else None
        ),
    )
    isolate_llm_credentials["SYVRIO_TEST_STREAM_KEY"] = "synthetic"
    model = client.LiteLLMChatModel(
        LLMConfig(provider="openai", model="gpt-4o-mini", api_key_env="SYVRIO_TEST_STREAM_KEY")
    )

    def run():
        return model.chat(
            [{"role": "user", "content": "synthetic"}], [], on_delta=lambda _: None, cancel=Event()
        )

    if outcome == "error":
        with pytest.raises(RuntimeError, match="synthetic"):
            run()
    else:
        run()

    expected = ["stream closed"] if outcome in {"done", "shared"} else []
    if outcome != "shared":
        expected.append("transport closed")
    assert events == expected


@pytest.mark.parametrize("scenario", ["done", "error", "cancel"])
def test_single_model_stream_releases_real_aiohttp_session(
    monkeypatch, scenario, isolate_llm_credentials
):
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    from litellm import InternalServerError
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

    from syvrio.backend.infra.llm import client

    hits, sessions = [], []
    token, release = Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            hits.append(payload["model"])
            if scenario == "cancel":
                token.set()
                release.wait(timeout=3)
                return
            if scenario == "error":
                self.send_error(500)
                return
            chunk = {
                "id": "synthetic",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": payload["model"],
                "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": None}],
            }
            body = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    factory = AsyncHTTPHandler.create_aiohttp_transport

    def track(*args, **kwargs):
        transport = factory(*args, **kwargs)
        sessions.append(transport)
        return transport

    monkeypatch.setattr(AsyncHTTPHandler, "create_aiohttp_transport", track)
    monkeypatch.setattr(AsyncHTTPHandler, "should_use_aiohttp_transport", lambda: True)
    isolate_llm_credentials["SYVRIO_TEST_STREAM_KEY"] = "synthetic"
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        model = client.LiteLLMChatModel(
            LLMConfig(
                provider="custom",
                model="gpt-4o",
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
                api_key_env="SYVRIO_TEST_STREAM_KEY",
                num_retries=0,
                timeout=5,
            )
        )
        try:

            def run():
                return model.chat(
                    [{"role": "user", "content": "synthetic"}],
                    [],
                    on_delta=lambda _: None,
                    cancel=token,
                )

            if scenario == "cancel":
                with pytest.raises(client.GenerationCancelled):
                    run()
            elif scenario == "error":
                with pytest.raises(InternalServerError):
                    run()
            else:
                assert run().content == "ok"
        finally:
            release.set()
            server.shutdown()

    assert hits == ["gpt-4o"]
    assert sessions and all(transport.client.closed for transport in sessions)


class _FakeChoice:
    def __init__(self, label, value=None):
        self.title = label
        self.value = label if value is None else value


class _FakeQuestion:
    def __init__(self, kind, message, choices=None, **kwargs):
        self.kind = kind
        self.message = message
        self.choices = choices or []
        self.default = kwargs.get("default")


class _FakeQuestionary:
    """questionary 构造器会初始化控制台，测试里整体替换为哑对象。"""

    def Choice(self, label=None, value=None, title=None, **kwargs):
        return _FakeChoice(title if label is None else label, value)

    def select(self, message, choices=None, **kwargs):
        return _FakeQuestion("select", message, choices, **kwargs)

    def password(self, message, **kwargs):
        return _FakeQuestion("password", message, **kwargs)

    def confirm(self, message, default=True, **kwargs):
        return _FakeQuestion("confirm", message, **kwargs)

    def text(self, message, **kwargs):
        return _FakeQuestion("text", message, **kwargs)


def _script_answers(monkeypatch, answers: list):
    """把 providers.ask/questionary 换成按脚本出队的假交互。"""
    from syvrio.cli import setup as providers_module

    queue = list(answers)

    def fake_ask(_question):
        assert queue, "交互脚本耗尽：问题数量与预期不符"
        answer = queue.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(providers_module, "ask", fake_ask)
    monkeypatch.setitem(sys.modules, "questionary", _FakeQuestionary())


def _install_fake_keyring(monkeypatch, store: dict):
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, name: store.get(name)
    fake.set_password = lambda service, name, value: store.__setitem__(name, value)
    fake.delete_password = lambda service, name: store.pop(name, None)
    monkeypatch.setitem(sys.modules, "keyring", fake)


@pytest.mark.parametrize(
    ("provider", "model", "env_name"),
    [
        ("dashscope", "deepseek-v4.1-flash-1017", "DASHSCOPE_API_KEY"),
        ("spark", "spark-x2.6", "SPARK_API_KEY"),
    ],
)
def test_llm_setup_discovers_models_using_the_entered_workspace_and_key(
    tmp_path, monkeypatch, provider, model, env_name
):
    import syvrio.backend.infra.llm
    from syvrio.backend.infra.llm.models import CatalogModel
    from syvrio.cli import setup as providers

    preset = next(item for item in PRESETS if item.key == provider)
    endpoint = "https://workspace.example.invalid/compatible-mode/v1"
    selected = "auto" if provider == "spark" else "max"
    _script_answers(
        monkeypatch,
        ["llm", preset, endpoint, "synthetic-key", model, selected, 32000, False, False],
    )
    keys = {}
    _install_fake_keyring(monkeypatch, keys)
    monkeypatch.setattr(syvrio.backend.infra.llm, "model_metadata", lambda _: {})
    calls = []

    def fetch(source, timeout, api_key):
        assert source.provider == provider and source.base_url == endpoint
        assert api_key == "synthetic-key" and not keys
        calls.append(source.provider)
        return {model: CatalogModel((selected,))}

    monkeypatch.setattr("syvrio.backend.infra.llm.catalog._fetch_provider_models_uncached", fetch)
    choose = providers._choose_reasoning

    def check_options(values, current):
        assert values == ((selected,) if provider == "spark" else ("", selected))
        return choose(values, current)

    monkeypatch.setattr(providers, "_choose_reasoning", check_options)
    path = tmp_path / "service.toml"
    result = providers.run_setup(path)
    assert result["model"] == model
    saved = load_config(path).llm
    assert saved.provider_urls[provider] == endpoint
    assert (saved.spark_thinking if provider == "spark" else saved.reasoning_effort) == selected
    assert result["thinking_selection"] == selected
    assert calls == [provider]
    assert keys == {env_name: "synthetic-key"}
    assert "synthetic-key" not in path.read_text(encoding="utf-8")


def test_setup_uses_only_entered_or_saved_credentials(tmp_path, monkeypatch, capsys):
    from syvrio.backend.infra.llm.models import CatalogModel
    from syvrio.backend.modules.system import SetupSession
    from syvrio.cli import setup as wizard

    preset = next(item for item in PRESETS if item.key == "spark")
    env_name = preset.api_key_env
    path = tmp_path / "service.toml"
    previous = {env_name: "synthetic-stored"}
    _install_fake_keyring(monkeypatch, previous)
    monkeypatch.setenv(env_name, "  synthetic-environment  ")
    keys = []
    model = "spark-synthetic"
    endpoint = "https://fixture.invalid/v1"

    def catalog(source, timeout, api_key):
        keys.append(api_key)
        return {model: CatalogModel(("auto",))}

    def complete(source, *args, **kwargs):
        keys.append(source.api_key())

    monkeypatch.setattr("syvrio.backend.infra.llm.catalog._fetch_provider_models_uncached", catalog)
    monkeypatch.setattr("syvrio.backend.infra.llm.model_metadata", lambda _: {})
    monkeypatch.setattr("syvrio.backend.infra.llm.complete", complete)
    setup = SetupSession(Config(vault=tmp_path / "vault"), path)
    assert setup.set_key(env_name, "synthetic-updated")
    setup.model_list("spark", endpoint, env_name, "synthetic-preview")
    setup.model_limits("spark", endpoint, env_name, model, "synthetic-preview")

    _script_answers(monkeypatch, ["llm", preset, endpoint, "", model, "auto", 50000, True, False])
    result = wizard.run_setup(path)
    assert not result["key_saved"] and result["checked"]
    # 环境变量里的 Key 既不参与调用，也不出现在输出中。
    assert "synthetic-environment" not in capsys.readouterr().out
    assert previous == {env_name: "synthetic-updated"}
    assert keys == ["synthetic-preview", "synthetic-updated", "synthetic-updated"]
    assert setup.remove_key(env_name)
    assert not setup.has_key(env_name)


@pytest.mark.parametrize(
    ("provider", "previous_url", "expected_default"),
    [
        ("openai", "https://api.openai.com/v1", ""),
        ("custom", "https://old.example.invalid/v1", ""),
        ("custom", "https://new.example.invalid/v1/", "CURRENT_KEY"),
    ],
)
def test_custom_wizard_only_defaults_to_current_credentials_for_the_same_endpoint(
    monkeypatch, provider, previous_url, expected_default
):
    from unittest.mock import Mock

    from syvrio.cli import setup as wizard

    custom = next(preset for preset in PRESETS if preset.key == "custom")
    setup = Mock()
    setup.model_settings.return_value = {
        "provider": provider,
        "base_url": previous_url,
        "api_key_env": "CURRENT_KEY",
        "model": "existing-model",
    }
    monkeypatch.setitem(sys.modules, "questionary", _FakeQuestionary())
    endpoint = "https://new.example.invalid/v1"

    def answer(question):
        if question.kind == "select":
            return custom
        if question.message == "Base URL":
            return endpoint
        assert question.default == expected_default
        return question.default or "NEW_ENDPOINT_KEY"

    monkeypatch.setattr(wizard, "ask", answer)
    monkeypatch.setattr(wizard, "_prompt_api_key", lambda _message: "")
    monkeypatch.setattr(wizard, "_choose_model", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        wizard._run_llm_setup(setup)

    setup.model_list.assert_called_once_with(
        "custom", endpoint, expected_default or "NEW_ENDPOINT_KEY", ""
    )
    setup.set_key.assert_not_called()


def test_mcp_fetch_can_be_removed_but_not_reenabled(tmp_path, monkeypatch):
    from syvrio.backend.infra.config import FetchConfig
    from syvrio.backend.modules.search.service.fetch_router import build_fetch_registry
    from syvrio.backend.modules.system import SetupSession
    from syvrio.cli import setup as wizard

    config = Config(
        vault=tmp_path / "vault",
        search=SearchConfig(transport="mcp"),
        fetch=FetchConfig(providers=["open_websearch"]),
    )
    setup = SetupSession(config, tmp_path / "service.toml")
    shown = []

    def select(title, choices):
        if title == "选择厂商":
            return "open_websearch"
        shown.append([choice.value for choice in choices])
        return "fetch" if len(shown) == 1 else "back"

    monkeypatch.setitem(sys.modules, "questionary", _FakeQuestionary())
    monkeypatch.setattr(wizard, "_select", select)
    assert not build_fetch_registry(config.fetch, config.search)
    wizard._configure_search_provider(setup, [])
    assert "fetch" in shown[0] and "fetch" not in shown[1]
    assert not setup.sources("fetch")
    with pytest.raises(ValueError, match="transport"):
        setup.toggle("open_websearch", "fetch")
    config.search.transport = "http"
    assert setup.can_toggle_fetch("open_websearch")
    setup.toggle("open_websearch", "fetch")
    assert "open_websearch" in build_fetch_registry(config.fetch, config.search)


def test_search_setup_saves_key_and_enables_search_and_fetch(tmp_path, monkeypatch):
    from syvrio.cli import setup as providers_module

    config_path = tmp_path / "service.toml"
    config_path.write_text("", encoding="utf-8")
    store: dict = {}
    _install_fake_keyring(monkeypatch, store)
    _script_answers(
        monkeypatch,
        [
            "search",
            "providers",
            "tavily",
            "sk-tavily-placeholder",  # password 输入
            "search",  # 启用 Search
            "fetch",  # 启用 Fetch
            "back",
            "done",
        ],
    )
    result = providers_module.run_setup(config_path)

    # 保存后可直接从同一凭据库读取；TOML 只写非敏感静态配置。
    assert store == {"TAVILY_API_KEY": "sk-tavily-placeholder"}
    assert result["search_providers"] == ["open_websearch", "tavily"]
    assert result["fetch_providers"] == ["open_websearch", "tavily"]
    assert "sk-tavily-placeholder" not in config_path.read_text(encoding="utf-8")
    loaded = load_config(config_path)
    assert loaded.search.providers == ["open_websearch", "tavily"]
    assert loaded.fetch.providers == ["open_websearch", "tavily"]


@pytest.mark.parametrize(
    ("answers", "store_before", "expected_store", "expected_providers", "fragment"),
    [
        (
            ["search", "providers", "anysearch", "", "search", "back", "done"],
            {},
            {},
            ["open_websearch", "anysearch"],
            "匿名模式",
        ),
        (
            ["search", "providers", "anysearch", "", "clear_key", "back", "done"],
            {"ANYSEARCH_API_KEY": "sk-placeholder"},
            {},
            ["open_websearch"],
            None,
        ),
        (
            ["search", "providers", "tavily", "new", "back", "done"],
            {"TAVILY_API_KEY": "old"},
            {"TAVILY_API_KEY": "new"},
            ["open_websearch"],
            None,
        ),
        (
            ["search", "providers", "tavily", "", "search", "back", "done"],
            {},
            {},
            ["open_websearch"],
            "未在凭据库中找到 API Key",
        ),
    ],
)
def test_search_setup_key_lifecycle(
    tmp_path, monkeypatch, answers, store_before, expected_store, expected_providers, fragment
):
    from syvrio.cli import setup as providers_module

    config_path = tmp_path / "service.toml"
    config_path.write_text("", encoding="utf-8")
    store = dict(store_before)
    _install_fake_keyring(monkeypatch, store)
    monkeypatch.delenv("ANYSEARCH_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    _script_answers(monkeypatch, answers)

    result = providers_module.run_setup(config_path)

    assert result["mode"] == "search"
    assert store == expected_store
    assert result["search_providers"] == expected_providers
    assert load_config(config_path).search.providers == expected_providers
    if fragment:
        assert any(fragment in message for message in result["messages"])


def test_search_setup_configures_searxng_without_key(tmp_path, monkeypatch):
    from syvrio.cli import setup as providers_module

    config_path = tmp_path / "service.toml"
    config_path.write_text("", encoding="utf-8")
    _install_fake_keyring(monkeypatch, {})
    _script_answers(
        monkeypatch,
        ["search", "providers", "searxng", "http://127.0.0.1:9999/", "search", "back", "done"],
    )

    result = providers_module.run_setup(config_path)

    assert result["search_providers"] == ["open_websearch", "searxng"]
    data = tomllib.loads((tmp_path / "search.toml").read_text(encoding="utf-8"))
    assert data["search"]["searxng_base_url"] == "http://127.0.0.1:9999"
    assert any("SearXNG 实例地址" in message for message in result["messages"])


def test_setup_refuses_to_enable_local_services_that_are_not_ready(tmp_path, monkeypatch):
    from syvrio.backend.modules.search.service import settings as search_settings
    from syvrio.backend.modules.system import SetupSession

    config = Config(vault=tmp_path / "vault")
    setup = SetupSession(config, tmp_path / "syvrio.toml")
    # SearXNG 仍是默认地址，且该地址上没有实例：不能启用，提示里说明原因。
    assert "searxng" in setup.toggle("searxng", "search")
    assert "searxng" not in setup.sources("search")
    # 默认地址上有实例在应答（例如跑在容器里）即可启用，不需要改配置。
    monkeypatch.setattr(search_settings, "instance_reachable", lambda url: True)
    assert setup.toggle("searxng", "search") == ""
    assert "searxng" in setup.sources("search")

    # open-websearch 的 daemon 不在运行、本机也找不到启动命令：不能启用。
    monkeypatch.setattr(search_settings, "daemon_ready", lambda search: False)
    config.search.providers = ["open_websearch"]
    setup.toggle("open_websearch", "search")
    config.search.providers = []
    assert "open-websearch" in setup.toggle("open_websearch", "search")
    assert not setup.sources("search")

    # 地址改过的 SearXNG 直接算已配置，不去连接。
    config.search.searxng_base_url = "http://10.0.0.5:8888"
    monkeypatch.setattr(search_settings, "instance_reachable", lambda url: pytest.fail("probed"))
    config.search.providers = []
    assert setup.toggle("searxng", "search") == ""


def test_search_setup_adjusts_provider_order(tmp_path, monkeypatch):
    from syvrio.backend.infra.persistence.settings import write_setting
    from syvrio.cli import setup as providers_module

    config_path = tmp_path / "service.toml"
    config_path.write_text("", encoding="utf-8")
    write_setting(
        load_config(config_path).paths(config_path),
        "search_routing",
        {
            "enabled": True,
            "providers": ["open_websearch", "tavily"],
            "fetch_providers": ["open_websearch"],
        },
    )
    _script_answers(monkeypatch, ["search", "search_order", "tavily", -1, None, "done"])

    result = providers_module.run_setup(config_path)
    assert result["search_providers"] == ["tavily", "open_websearch"]
    assert load_config(config_path).search.providers == ["tavily", "open_websearch"]


def test_search_setup_search_and_fetch_independent(tmp_path, monkeypatch):
    from syvrio.cli import setup as providers_module

    config_path = tmp_path / "service.toml"
    config_path.write_text("", encoding="utf-8")
    _install_fake_keyring(monkeypatch, {"EXA_API_KEY": "k"})
    _script_answers(
        monkeypatch,
        [
            "search",
            "providers",
            "exa",
            "",  # 不更新 Key
            "search",  # 只启用 Search
            "back",
            "fetch_order",  # Fetch 保持默认 open_websearch
            None,
            "done",
        ],
    )

    result = providers_module.run_setup(config_path)
    assert result["search_providers"] == ["open_websearch", "exa"]
    assert result["fetch_providers"] == ["open_websearch"]


def test_llm_setup_can_enter_a_model_manually_when_api_discovery_is_unavailable(
    tmp_path, monkeypatch
):
    from syvrio.cli import setup as providers_module

    config_path = tmp_path / "service.toml"
    config_path.write_text("", encoding="utf-8")
    _script_answers(
        monkeypatch,
        [
            "llm",
            next(p for p in providers_module.PRESETS if p.key == "custom"),
            "https://api.example.com/v1",
            "MY_KEY_ENV",
            "",  # API Key 留空，发现不可用，进入独立的手动输入
            "my-model",
            50000,  # context（reasoning 因 custom 无参数而跳过）
            False,  # 不初始化记忆库
        ],
    )
    monkeypatch.setattr("syvrio.backend.infra.llm.catalog.supported_params", lambda _: ())
    monkeypatch.setattr("syvrio.backend.infra.llm.model_metadata", lambda _: {})

    result = providers_module.run_setup(config_path)

    assert result["provider"] == "custom"
    assert result["base_url"] == "https://api.example.com/v1"
    assert result["model"] == "my-model"
    assert result["key_saved"] is False


def test_search_pause_menu_lists_only_paused_providers_and_resumes(tmp_path, monkeypatch, capsys):
    from syvrio.backend.modules.search.models import ProviderError
    from syvrio.backend.modules.search.repo.pauses import ProviderPauses
    from syvrio.cli import setup as module

    config = Config(vault=tmp_path / "vault")
    path = tmp_path / "service.toml"
    pauses = ProviderPauses(config.paths(path))
    pauses.note_error(
        "exa", ProviderError("exa", "quota", "Quota exhausted", pause_reason="balance")
    )
    menus = []
    choices_to_make = iter(["", "exa"])

    def choose(title, choices):
        menus.append([(choice.title, choice.value) for choice in choices])
        return next(choices_to_make)

    monkeypatch.setattr(module, "_select", choose)
    setup = module.SetupSession(config, path)
    module._manage_search_pauses(setup)
    assert set(pauses.active()) == {"exa"}
    module._manage_search_pauses(setup)

    assert len(menus) == 2
    assert [value for _, value in menus[0]] == ["exa", ""]
    assert "balance" in menus[0][0][0]
    assert not pauses.active()
    assert "当前没有暂停的搜索厂商" in capsys.readouterr().out
