"""SettingsManager：不访问真实 Keyring/API。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import httpx
import pytest

from syvrio.backend.infra.config import Config, LLMConfig, RetrievalConfig, load_config
from syvrio.backend.infra.llm import fetch_provider_models
from syvrio.backend.infra.llm import settings as settings_module
from syvrio.backend.infra.llm.catalog import effective_context_window
from syvrio.backend.infra.llm.settings import SettingsManager
from syvrio.backend.infra.persistence.settings import read_setting, write_setting
from syvrio.backend.modules.memory import MemoryService

pytestmark = pytest.mark.config


class DummyRuntime:
    def __init__(self, service):
        self.service = service
        self.reloads = 0

    @property
    def model_label(self):
        return f"{self.service.config.llm.provider}/{self.service.config.llm.model}"

    def reload_llm(self, config=None):
        self.reloads += 1


def build(tmp_path):
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(provider="deepseek", model="deepseek-flash"),
        retrieval=RetrievalConfig(method="keyword"),
    )
    service = MemoryService(config)
    service.initialize_files()
    runtime = DummyRuntime(service)
    return (
        service,
        runtime,
        SettingsManager(service.config, runtime, config_path=service.config_path),
    )


def test_model_options_only_show_discovered_models(tmp_path):
    service, runtime, settings = build(tmp_path)

    options = settings.model_options(["deepseek-flash"])

    assert options[0].current
    assert options[0].provider == "deepseek"
    assert {option.model for option in options} == {"deepseek-flash"}
    with pytest.raises(TypeError):
        SettingsManager(service.config, runtime)  # type: ignore[call-arg]


def _entry_for(tmp_path, service):
    entry = tmp_path / "service.toml"
    entry.write_text(f'vault = "{service.config.vault.as_posix()}"\n', encoding="utf-8")
    return entry


def test_qianwen_catalog_and_chat_use_dedicated_credentials_on_the_wire(
    tmp_path, monkeypatch, isolate_llm_credentials
):
    from syvrio.backend.infra.llm.client import LiteLLMChatModel

    service, _, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    isolate_llm_credentials["QIANWEN_API_KEY"] = "synthetic-qianwen"
    model_id = "qwen3.8-max"
    bodies = []
    base = "https://maas.qianwenaiapi.com/compatible-mode/v1"

    def transport(_transport, request):
        assert request.headers["authorization"] == "Bearer synthetic-qianwen"
        if request.method == "GET":
            assert str(request.url) == base + "/models"
            return httpx.Response(
                200, json={"object": "list", "data": [{"id": model_id, "object": "model"}]}
            )
        assert str(request.url) == base + "/chat/completions"
        body = json.loads(request.content)
        bodies.append(body)
        common = {"id": "chatcmpl-test", "created": 1, "model": model_id}
        if body.get("stream"):
            chunk = {
                **common,
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": "Done"},
                        "finish_reason": "stop",
                    }
                ],
            }
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
            )
        message = {
            "role": "assistant",
            "content": "",
            "reasoning_content": "synthetic reasoning",
            "tool_calls": [
                {
                    "id": "lookup",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": "{}"},
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                **common,
                "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
            },
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
    options, unavailable = settings.search_models(model_id, refresh=True)
    assert [(item.provider, item.model) for item in options] == [("qianwen", model_id)]
    assert not unavailable
    assert settings.apply_model("qianwen", model_id).ok
    config = load_config(service.config_path).llm
    assert (config.provider, config.base_url, config.api_key_env) == (
        "qianwen",
        base,
        "QIANWEN_API_KEY",
    )
    chat = LiteLLMChatModel(config)
    messages = [{"role": "user", "content": "Test"}]
    tools = [
        {
            "type": "function",
            "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}},
        }
    ]
    first = chat.chat(messages, tools)
    assert first.tool_calls[0].name == "lookup" and first.reasoning_source
    messages.extend(
        [
            {
                "role": "assistant",
                "content": first.content,
                "reasoning_content": first.reasoning_content,
                "reasoning_source": first.reasoning_source,
                "tool_calls": [
                    {
                        "id": "lookup",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "lookup", "content": "Synthetic result"},
        ]
    )
    deltas = []
    assert chat.chat(messages, tools, on_delta=deltas.append).content == "Done"
    assert deltas == ["Done"]
    assert [body["model"] for body in bodies] == [model_id, model_id]
    assert bodies[1]["messages"][1]["reasoning_content"] == "synthetic reasoning"
    assert bodies[1]["messages"][2]["tool_call_id"] == "lookup"
    assert not service.config_path.with_name("models.toml").exists()
    assert "synthetic-qianwen" not in json.dumps(read_setting(service.paths, "llm"))


def test_qianwen_config_does_not_reuse_another_provider_key(tmp_path, isolate_llm_credentials):
    isolate_llm_credentials["DASHSCOPE_API_KEY"] = "synthetic-bailian"
    path = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    path.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    write_setting(
        Config(vault=vault).paths(path), "llm", {"provider": "qianwen", "model": "vendor/model"}
    )
    llm = load_config(path).llm
    assert llm.base_url == "https://maas.qianwenaiapi.com/compatible-mode/v1"
    assert llm.api_key_env == "QIANWEN_API_KEY" and llm.api_key() is None
    assert llm.litellm_model() == "openai/vendor/model"


def test_qianwen_glm_efforts_use_catalog_or_platform_defaults(monkeypatch):
    from syvrio.backend.infra.llm import catalog as llm_catalog

    model = "glm-5.3"
    config = LLMConfig(
        provider="qianwen", model=model, base_url="https://maas.qianwenaiapi.com/compatible-mode/v1"
    )
    catalog = {model: llm_catalog.CatalogModel()}
    monkeypatch.setattr(llm_catalog, "_provider_catalog", lambda *args, **kwargs: catalog)
    assert llm_catalog.provider_reasoning_levels(config) == ("low", "high", "max")
    catalog[model] = llm_catalog.CatalogModel(("high",))
    assert llm_catalog.provider_reasoning_levels(config) == ("high",)
    catalog.clear()
    config.base_url = "https://other.invalid/v1"
    assert llm_catalog.provider_reasoning_levels(config) is None


def test_discover_models_for_inactive_provider_at_saved_endpoint(
    tmp_path, monkeypatch, isolate_llm_credentials
):
    from syvrio.backend.infra.config import load_config

    service, runtime, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    isolate_llm_credentials["DEEPSEEK_API_KEY"] = "synthetic-deepseek-key"
    isolate_llm_credentials["DASHSCOPE_API_KEY"] = "synthetic-workspace-key"
    endpoint = "https://workspace.example.invalid/compatible-mode/v1"
    assert settings.set_provider_endpoint("dashscope", endpoint).ok
    assert service.config.llm.provider == "deepseek" and runtime.reloads == 0
    assert load_config(service.config_path).llm.provider_urls == {"dashscope": endpoint}

    seen = {}

    def fetch(source, *, api_key, refresh=False, include_all=False):
        assert api_key == isolate_llm_credentials[source.api_key_env]
        seen[source.provider] = (source.base_url, source.api_key_env, refresh)
        return ["deepseek-v4.1-flash-1017"] if source.provider == "dashscope" else []

    monkeypatch.setattr("syvrio.backend.infra.llm.fetch_provider_models", fetch)
    options = settings.model_options(settings.model_catalog(refresh=True), capabilities=False)
    assert seen["dashscope"] == (endpoint, "DASHSCOPE_API_KEY", True)
    assert set(seen) == {"deepseek", "dashscope"}
    assert [(option.provider, option.model) for option in options] == [
        ("dashscope", "deepseek-v4.1-flash-1017")
    ]
    assert settings.apply_model(options[0].provider, options[0].model).ok
    assert service.config.llm.base_url == endpoint
    assert settings.apply_model("deepseek", "deepseek-flash").ok
    assert settings.apply_model("dashscope", "deepseek-v4.1-flash-1017").ok
    assert service.config.llm.base_url == endpoint


def test_model_catalog_resolves_each_credential_once_and_observes_rotation(tmp_path, monkeypatch):
    from syvrio.backend.infra import config
    from syvrio.backend.infra.llm import catalog as llm_catalog

    _, _, settings = build(tmp_path)
    settings.config.llm.provider = "custom"
    settings.config.llm.api_key_env = "DEEPSEEK_API_KEY"
    names = []
    value = "synthetic-first"

    def read(name):
        names.append(name)
        return value if name == "DEEPSEEK_API_KEY" else ""

    monkeypatch.setattr(config, "stored_key", read)
    monkeypatch.setattr(llm_catalog, "_MODEL_CACHE", {})
    monkeypatch.setattr(
        llm_catalog,
        "_fetch_provider_models_uncached",
        lambda cfg, timeout, key: {key: llm_catalog.CatalogModel()},
    )
    for cached in (False, True):
        names.clear()
        result = settings.model_catalog(cached_only=cached)
        assert result == {"custom": [value], "deepseek": [value]}
        assert len(names) == len(set(names)) and "DEEPSEEK_API_KEY" in names
    value = "synthetic-rotated"
    assert settings.model_catalog(cached_only=True) == {"custom": [], "deepseek": []}
    assert settings.model_catalog() == {"custom": [value], "deepseek": [value]}


@pytest.mark.parametrize("provider", ["custom", "spark"])
def test_active_endpoint_is_used_by_chat_and_survives_restart(
    tmp_path, monkeypatch, isolate_llm_credentials, provider
):
    from syvrio.backend.infra.llm import LiteLLMChatModel

    service, runtime, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    old, new = "https://old.example.invalid/v1", "https://new.example.invalid/v1"
    config = LLMConfig(provider=provider, base_url=old, api_key_env="SYNTHETIC_ENDPOINT_TEST_KEY")
    service.config.llm = config
    isolate_llm_credentials[config.api_key_env] = "synthetic-key"
    requests = []

    def completion(**request):
        requests.append(request["api_base"])
        return [{"choices": [{"delta": {"content": "ok"}}]}]

    monkeypatch.setattr(
        "syvrio.backend.infra.llm.client._litellm",
        lambda: SimpleNamespace(completion=completion),
    )
    running = LiteLLMChatModel(config)
    assert settings.set_provider_endpoint(provider, new + "/").ok
    assert runtime.reloads == 1
    assert not service.config_path.with_name("models.toml").exists()
    written = read_setting(service.paths, "llm")
    assert written["base_url"] == written["provider_urls"][provider] == new
    saved = load_config(service.config_path).llm
    assert settings.provider_endpoint(provider) == new
    assert saved.base_url == saved.provider_urls[provider] == new
    assert saved.api_key_env == config.api_key_env
    for model in (running, LiteLLMChatModel(service.config.llm), LiteLLMChatModel(saved)):
        reply = model.chat([{"role": "user", "content": "test"}], [], on_delta=lambda _: None)
        assert reply.content == "ok"
    assert requests == [old, new, new]


def test_reset_provider_endpoint_restores_preset_default(tmp_path):
    service, runtime, settings = build(tmp_path)
    default_url = settings.provider_default_endpoint("deepseek")
    assert default_url == "https://api.deepseek.com/v1"
    custom_url = "https://proxy.example.invalid/v1"
    assert settings.set_provider_endpoint("deepseek", custom_url).ok
    assert settings.provider_endpoint("deepseek") == custom_url

    result = settings.reset_provider_endpoint("deepseek")
    assert result.ok
    assert result.config_changed
    assert settings.provider_endpoint("deepseek") == default_url
    assert runtime.reloads == 2
    saved = load_config(service.config_path).llm
    assert saved.base_url == default_url
    assert "deepseek" not in saved.provider_urls

    # custom 供应商没有内置默认地址，重置应明确拒绝。
    no_default = settings.reset_provider_endpoint("custom")
    assert not no_default.ok
    assert settings.provider_default_endpoint("custom") == ""


def test_older_config_uses_saved_provider_endpoint_for_chat(tmp_path):
    path = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    path.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    write_setting(
        Config(vault=vault).paths(path),
        "llm",
        {
            "provider": "custom",
            "base_url": "https://old.example.invalid/v1",
            "provider_urls": {"custom": "https://new.example.invalid/v1"},
        },
    )
    assert load_config(path).llm.base_url == "https://new.example.invalid/v1"


def test_update_provider_key_keyring_failure_is_reported(tmp_path, monkeypatch):
    service, runtime, settings = build(tmp_path)
    monkeypatch.setattr(settings_module, "save_api_key", lambda env, key: False)

    result = settings.update_provider_key("spark", "sk-synthetic")

    assert result.ok is False
    assert "Could not save" in result.message


def test_provider_key_lifecycle_ignores_environment(tmp_path, monkeypatch, isolate_llm_credentials):
    _, _, settings = build(tmp_path)
    monkeypatch.setenv("SPARK_API_KEY", "synthetic-environment-value")

    def spark():
        return next(row for row in settings.provider_options() if row.key == "spark")

    assert not spark().configured
    assert settings.set_provider_key("spark", "first-saved-value").ok
    assert spark().configured and spark().can_remove_key
    assert settings.update_provider_key("spark", "updated-value").ok
    assert isolate_llm_credentials["SPARK_API_KEY"] == "updated-value"
    assert settings.remove_provider_key("spark").ok
    assert not spark().configured and not spark().can_remove_key
    assert "SPARK_API_KEY" not in isolate_llm_credentials
    assert not settings.remove_provider_key("spark").ok


def test_amd_provider_options_key_and_endpoint_roundtrip(tmp_path, isolate_llm_credentials):
    service, runtime, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)

    option = next(row for row in settings.provider_options() if row.key == "amd")
    assert option.label == "AMD Radeon Cloud"
    assert option.configured is False and option.current is False
    assert settings.provider_endpoint("amd") == "https://developer.amd.com.cn/radeon/api/v1"

    assert settings.set_provider_key("amd", "synthetic-amd").ok
    assert isolate_llm_credentials["AMD_API_KEY"] == "synthetic-amd"
    option = next(row for row in settings.provider_options() if row.key == "amd")
    assert option.configured is True and option.can_remove_key is True

    endpoint = "https://amd.example.invalid/v1"
    assert settings.set_provider_endpoint("amd", endpoint).ok
    assert settings.provider_endpoint("amd") == endpoint
    assert service.config.llm.provider == "deepseek"

    applied = settings.apply_model("amd", "DeepSeek-V4.1-Flash")
    assert applied.ok
    assert service.config.llm.provider == "amd"
    assert service.config.llm.base_url == endpoint
    assert service.config.llm.api_key_env == "AMD_API_KEY"
    assert service.config.llm.litellm_model() == "openai/DeepSeek-V4.1-Flash"
    assert runtime.reloads == 1
    saved = load_config(service.config_path).llm
    assert saved.provider == "amd"
    assert saved.base_url == endpoint
    assert saved.api_key_env == "AMD_API_KEY"


def test_apply_model_reloads_runtime_and_persists(tmp_path):
    service, runtime, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)

    result = settings.apply_model("deepseek", "deepseek-v4-pro")

    assert result.ok is True
    assert runtime.reloads == 1
    assert service.config.llm.model == "deepseek-v4-pro"
    assert read_setting(service.paths, "llm")["model"] == "deepseek-v4-pro"
    assert load_config(service.config_path).llm.model == "deepseek-v4-pro"


def test_failed_save_keeps_the_current_model_and_context(tmp_path, monkeypatch):
    service, runtime, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    current = service.config.llm
    window = service.config.chat.context_window
    monkeypatch.setattr("syvrio.backend.infra.llm.model_metadata", lambda *_: {})

    def fail_write(*args, **kwargs):
        raise OSError("write failed")

    monkeypatch.setattr("syvrio.backend.infra.config.write_settings", fail_write)
    with pytest.raises(OSError, match="write failed"):
        settings.apply_model("deepseek", "new-model")
    with pytest.raises(OSError, match="write failed"):
        settings.apply_context(75_000)
    for provider in (current.provider, "spark"):
        with pytest.raises(OSError, match="write failed"):
            settings.set_provider_endpoint(provider, "https://new.example.invalid/v1")
    assert service.config.llm is current
    assert service.config.chat.context_window == window
    assert runtime.reloads == 0


def test_switch_model_preserves_chat_configuration(tmp_path, monkeypatch):
    from dataclasses import replace

    from syvrio.backend.infra.config import write_config

    service, _, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    chat = replace(
        service.config.chat,
        max_tool_steps=12,
        compact_threshold=0.75,
        context_window=120_000,
    )
    service.config.chat = chat
    write_config(service.config_path, service.config)
    monkeypatch.setattr("syvrio.backend.infra.llm.model_metadata", lambda *_: {})
    assert settings.apply_model("deepseek", "synthetic-model").ok
    saved = load_config(service.config_path)
    assert saved.chat == chat
    write_config(service.config_path, saved)
    assert load_config(service.config_path) == saved


def test_recent_models_survive_reload_and_prioritize_matching_catalog_entries(
    tmp_path, isolate_llm_credentials
):
    service, _, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    isolate_llm_credentials["DEEPSEEK_API_KEY"] = "synthetic-key"
    isolate_llm_credentials["DASHSCOPE_API_KEY"] = "synthetic-key"
    for model in ("oldest", "unlisted", "shared", "two", "three", "four"):
        assert settings.apply_model("deepseek", model).ok
    assert settings.apply_model("dashscope", "shared").ok
    assert settings.apply_model("deepseek", "two").ok

    service.config.llm = load_config(service.config_path).llm
    assert service.config.llm.recent_models == [
        ("deepseek", "two"),
        ("dashscope", "shared"),
        ("deepseek", "four"),
        ("deepseek", "three"),
        ("deepseek", "shared"),
        ("deepseek", "unlisted"),
    ]
    options = settings.model_options(
        {
            "deepseek": ["oldest", "shared", "two", "three", "four", "shared"],
            "dashscope": ["shared"],
        },
        capabilities=False,
    )
    assert [
        (row.provider, row.provider_label, row.model, row.recent, row.current) for row in options
    ] == [
        ("deepseek", "DeepSeek", "two", True, True),
        ("dashscope", "百炼", "shared", True, False),
        ("deepseek", "DeepSeek", "four", True, False),
        ("deepseek", "DeepSeek", "three", True, False),
        ("deepseek", "DeepSeek", "shared", True, False),
        ("deepseek", "DeepSeek", "oldest", False, False),
    ]
    fallback = settings.model_choices({"dashscope": ["shared"]})
    assert (
        fallback[0].provider,
        fallback[0].provider_label,
        fallback[0].model,
        fallback[0].current,
        fallback[0].recent,
    ) == (
        "deepseek",
        "DeepSeek",
        "two",
        True,
        True,
    )


def test_apply_model_without_key_does_not_switch(tmp_path):
    service, runtime, settings = build(tmp_path)
    before = service.config.llm

    result = settings.apply_model("spark", "spark-x2.6")

    assert result.ok is False
    assert "no API key" in result.message
    assert service.config.llm is before
    assert runtime.reloads == 0


def test_switching_to_a_small_model_preserves_preferred_context(tmp_path, monkeypatch):
    service, runtime, settings = build(tmp_path)
    service.config.chat.context_window = 64_000
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.model_metadata", lambda *_: {"max_input_tokens": 8000}
    )
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.catalog.model_metadata",
        lambda *_: {"max_input_tokens": 8000},
    )

    result = settings.apply_model("deepseek", "deepseek-v4-pro")

    assert result.ok is True
    assert settings.context_window == 64_000
    assert effective_context_window(service.config.llm, settings.context_window) == 8_000


def test_context_options_and_apply_limits(tmp_path, monkeypatch):
    service, runtime, settings = build(tmp_path)
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.model_metadata", lambda *_: {"max_input_tokens": 32_000}
    )
    assert settings.context_options() == [50_000]

    invalid = settings.apply_context(49_999)
    assert invalid.ok is False and "50,000" in invalid.message
    assert settings.apply_context(50_000).ok

    capped = settings.apply_context(64_000)
    assert capped.ok is True
    assert service.config.chat.context_window == 64_000
    assert "32K" in capped.message


def test_context_presets_skip_model_overflow_without_promoting_custom_values(tmp_path, monkeypatch):
    service, runtime, settings = build(tmp_path)
    service.config.chat.context_window = 250_000
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.model_metadata", lambda *_: {"max_input_tokens": 500_000}
    )
    assert settings.context_options() == [50_000, 100_000, 200_000, 400_000]
    monkeypatch.setattr("syvrio.backend.infra.llm.model_metadata", lambda *_: {})
    assert settings.context_options() == [50_000, 100_000, 200_000, 400_000, 600_000]


def test_reasoning_options_follow_model_support(tmp_path, monkeypatch):
    service, runtime, settings = build(tmp_path)
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.catalog.supported_params",
        lambda *_: ("reasoning_effort",),
    )
    assert [value for value, _ in settings.reasoning_options()] == ["", "low", "medium", "high"]

    monkeypatch.setattr("syvrio.backend.infra.llm.catalog.supported_params", lambda *_: ())
    assert settings.reasoning_options() == []


def test_thinking_levels_use_provider_model_metadata_before_presets(
    tmp_path, monkeypatch, isolate_llm_credentials
):
    service, runtime, settings = build(tmp_path)
    requests = []
    status = 200
    rows = [
        ("deep-model", {"effort": {"supported_levels": ["low", "high", "max"]}}),
        ("router-model", {"reasoning": {"supported_efforts": ["xhigh", "high"]}}),
        ("no-metadata", {}),
        ("invalid", {"effort": {"supported_levels": ["high", {}]}}),
        ("vendor-feature", {"type": "embedding"}),
        ("vendor-speech", {"mode": "audio_speech"}),
        ("conflicting-chat", {"mode": "audio_speech", "type": "chat"}),
        ("text-embedding-3-small", {}),
        ("BAAI/bge-m3", {}),
        ("qwen3-tts-flash", {}),
        ("whisper-1", {}),
        ("gpt-4o-transcribe", {}),
        ("known-specialized-model", {}),
        ("qwen-omni-latest", {"mode": "chat", "type": "multimodal"}),
        ("qwen2-audio-instruct", {}),
        ("custom-tts-chat-alias", {"type": "chat-completion"}),
    ]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path)
            body = json.dumps(
                {
                    "object": "list",
                    "data": [
                        {
                            "object": "model",
                            "id": model,
                            "created": 0,
                            "owned_by": "fixture",
                            **fields,
                        }
                        for model, fields in rows
                    ],
                }
            ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            isolate_llm_credentials["SYVRIO_TEST_CATALOG_KEY"] = "fixture"
            llm = LLMConfig(
                provider="custom",
                model="deep-model",
                api_key_env="SYVRIO_TEST_CATALOG_KEY",
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
            )
            service.config.llm = llm
            from syvrio.backend.infra.llm import client

            monkeypatch.setitem(
                client._litellm().model_cost, "openai/known-specialized-model", {"mode": "rerank"}
            )
            monkeypatch.setattr("syvrio.backend.infra.llm.catalog.supported_params", lambda _: ())
            with ThreadPoolExecutor(max_workers=2) as pool:
                listing = pool.submit(fetch_provider_models, llm)
                options = settings.reasoning_options()
            expected_models = [
                "deep-model",
                "router-model",
                "no-metadata",
                "invalid",
                "conflicting-chat",
                "text-embedding-3-small",
                "BAAI/bge-m3",
                "qwen3-tts-flash",
                "whisper-1",
                "gpt-4o-transcribe",
                "known-specialized-model",
                "qwen-omni-latest",
                "qwen2-audio-instruct",
                "custom-tts-chat-alias",
            ]
            assert listing.result() == expected_models
            assert [option.model for option in settings.search_models()[0]] == expected_models
            assert settings.search_models("vendor-speech")[0] == []
            assert fetch_provider_models(llm, include_all=True) == [model for model, _ in rows]
            for kind, expected in (
                ("embedding", ["vendor-feature"]),
                ("audio", ["vendor-speech"]),
                ("multimodal", ["qwen-omni-latest"]),
                ("chat", ["conflicting-chat", "custom-tts-chat-alias"]),
            ):
                items, unavailable = settings.search_models(model_type=kind)
                assert [item.model for item in items] == expected
                assert unavailable == []
            unknown, _ = settings.search_models("tts", model_type="unknown")
            assert [item.model for item in unknown] == ["qwen3-tts-flash"]
            assert [
                option.model
                for option in settings.search_models("vendor-speech", include_all=True)[0]
            ] == ["vendor-speech"]
            assert [value for value, _ in options] == ["", "low", "high", "max"]
            assert settings.apply_reasoning("max").ok
            assert not settings.apply_reasoning("medium").ok
            assert runtime.model_label == "custom/deep-model"
            assert service.config.llm.reasoning_effort == "max"
            service.config.llm.model = "router-model"
            assert [value for value, _ in settings.reasoning_options()] == ["", "high", "xhigh"]
            monkeypatch.setattr(
                "syvrio.backend.infra.llm.catalog.supported_params",
                lambda _: ("reasoning_effort",),
            )
            for model in ("no-metadata", "invalid", "unlisted"):
                service.config.llm.model = model
                assert [value for value, _ in settings.reasoning_options()] == [
                    "",
                    "low",
                    "medium",
                    "high",
                ]
            assert requests == ["/v1/models"]
            status = 503
            assert fetch_provider_models(llm, refresh=True) == []
            service.config.llm.model = "deep-model"
            assert [value for value, _ in settings.reasoning_options()] == [
                "",
                "low",
                "medium",
                "high",
            ]
            assert requests == ["/v1/models"] * 2
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize(
    ("declared", "options", "selected"),
    [
        (["enabled", "experimental/v2"], ["enabled"], "enabled"),
        (["experimental"], [], ""),
        ([], [], ""),
        (None, ["auto", "disabled", "enabled"], "disabled"),
    ],
)
def test_spark_switch_respects_declared_modes(tmp_path, monkeypatch, declared, options, selected):
    from syvrio.backend.infra.llm import catalog as llm_catalog
    from syvrio.backend.infra.llm import client

    service, _, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    service.config.llm = LLMConfig(provider="spark", model="old", spark_thinking="disabled")
    levels = llm_catalog._advertised_levels({"thinking": {"supported_types": declared}}, spark=True)
    monkeypatch.setattr(
        llm_catalog,
        "_provider_catalog",
        lambda *args, **kwargs: {"new": llm_catalog.CatalogModel(levels)},
    )

    assert settings.apply_model("spark", "new").ok
    assert [value for value, _ in settings.reasoning_options()] == options
    assert settings.reasoning_selection() == ("Thinking mode", selected)
    saved = load_config(service.config_path).llm
    request = {}
    client._adapt_spark_params(saved, request)
    assert request == ({"extra_body": {"thinking": {"type": selected}}} if selected else {})


def test_spark_thinking_modes_persist_without_overwriting_reasoning_effort(tmp_path):
    service, _, settings = build(tmp_path)
    service.config_path = settings.config_path = _entry_for(tmp_path, service)
    llm = service.config.llm
    llm.provider = "spark"
    llm.model = "spark-x2.6"
    llm.reasoning_effort = "medium"
    assert settings.reasoning_selection() == ("Thinking mode", "")
    assert [value for value, _ in settings.reasoning_options()] == ["auto", "disabled", "enabled"]
    assert not settings.apply_reasoning("high").ok
    assert settings.apply_reasoning("auto").ok
    assert settings.reasoning_selection() == ("Thinking mode", "auto")
    saved = load_config(service.config_path).llm
    assert saved.spark_thinking == "auto"
    assert saved.reasoning_effort == "medium"


def test_apply_model_updates_config_and_runtime(tmp_path, service):
    from syvrio.backend.infra.llm.client import LiteLLMChatModel
    from syvrio.backend.modules.chat.service.runtime import AgentRuntime
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    service.initialize_files()
    runtime = AgentRuntime(
        service, LiteLLMChatModel(service.config.llm), SessionStore(service.paths)
    )
    settings = SettingsManager(service.config, runtime, config_path=service.config_path)
    config_path = _entry_for(tmp_path, service)
    service.config_path = settings.config_path = config_path

    result = settings.apply_model("deepseek", "deepseek-v4-pro")
    assert result.ok

    assert "deepseek/deepseek-v4-pro" in result.message
    assert service.config.llm.model == "deepseek-v4-pro"
    assert runtime.model_label == "deepseek/deepseek-v4-pro"
    assert read_setting(service.paths, "llm")["model"] == "deepseek-v4-pro"
    assert not config_path.with_name("models.toml").exists()


def test_model_options_lists_current_first_when_api_returns_it(service):
    options = SettingsManager(service.config, None, config_path=service.config_path).model_options(
        ["future-model", "deepseek-chat"]
    )
    assert [option.model for option in options] == ["deepseek-chat", "future-model"]
    assert options[0].current


def test_model_options_do_not_inject_unlisted_current_model(service):
    options = SettingsManager(service.config, None, config_path=service.config_path).model_options(
        ["future-model"]
    )
    assert [(option.model, option.current) for option in options] == [("future-model", False)]


def test_model_options_can_skip_metadata_for_fast_open(service, monkeypatch):
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.model_metadata",
        lambda *_: pytest.fail("快速开屏不应读取模型元数据"),
    )
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.supported_params",
        lambda *_: pytest.fail("快速开屏不应读取模型能力"),
    )

    options = SettingsManager(service.config, None, config_path=service.config_path).model_options(
        ["deepseek-chat"], capabilities=False
    )

    assert options[0].current
    assert "(" not in options[0].label


def test_provider_options_mark_current_and_unconfigured(service):
    options = SettingsManager(
        service.config, None, config_path=service.config_path
    ).provider_options()
    by_key = {option.key: option for option in options}

    assert by_key["deepseek"].current
    siliconflow = by_key["siliconflow"]
    assert siliconflow.label == "SiliconFlow"
    assert not siliconflow.current and not siliconflow.configured


def test_configure_provider_saves_key_without_guessing_model(tmp_path, monkeypatch):
    import sys
    import types

    service, _, settings = build(tmp_path)
    config_path = tmp_path / "syvrio.toml"
    service.config_path = settings.config_path = config_path
    keys: dict[str, str] = {}
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service_name, name: keys.get(name)
    fake.set_password = lambda service_name, name, value: keys.__setitem__(name, value)
    monkeypatch.setitem(sys.modules, "keyring", fake)

    result = settings.set_provider_key("siliconflow", "sk-test")
    assert result.ok

    assert "SiliconFlow" in result.message
    assert keys["SILICONFLOW_API_KEY"] == "sk-test"
    assert service.config.llm.provider == "deepseek"
    assert service.config.llm.model == "deepseek-flash"
    assert not config_path.exists()


def test_configure_provider_keeps_state_when_keyring_fails(tmp_path, monkeypatch):
    import sys
    import types

    service, _, settings = build(tmp_path)
    config_path = tmp_path / "syvrio.toml"
    service.config_path = settings.config_path = config_path
    fake = types.ModuleType("keyring")

    def locked(service_name, name):
        return None

    def fail(service_name, name, value):
        raise RuntimeError("keyring locked")

    fake.get_password = locked
    fake.set_password = fail
    monkeypatch.setitem(sys.modules, "keyring", fake)

    result = settings.set_provider_key("siliconflow", "sk-test")
    assert not result.ok

    assert result.message == "Could not save the API key to system credentials."
    assert service.config.llm.provider == "deepseek"
    assert not config_path.exists()


def test_update_provider_key_keeps_current_model(tmp_path, monkeypatch):
    import sys
    import types

    service, runtime, settings = build(tmp_path)
    keys: dict[str, str] = {}
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service_name, name: keys.get(name)
    fake.set_password = lambda service_name, name, value: keys.__setitem__(name, value)
    monkeypatch.setitem(sys.modules, "keyring", fake)

    result = settings.update_provider_key("siliconflow", "sk-updated")
    assert result.ok

    assert "API key updated" in result.message
    assert keys["SILICONFLOW_API_KEY"] == "sk-updated"
    assert service.config.llm.provider == "deepseek"
    assert runtime.model_label.startswith("deepseek/")


def test_provider_keys_respect_current_credential_name(tmp_path, isolate_llm_credentials):
    service, _, settings = build(tmp_path)
    service.config.llm.api_key_env = "SPARK_API_KEY"
    assert settings.update_provider_key("deepseek", "updated").ok
    assert isolate_llm_credentials == {"SPARK_API_KEY": "updated"}

    options = {row.key: row for row in settings.provider_options()}
    for provider in ("deepseek", "spark"):
        assert options[provider].configured
        assert not options[provider].can_remove_key
        result = settings.remove_provider_key(provider)
        assert not result.ok and "current model" in result.message
    assert service.config.llm.api_key() == "updated"


def test_apply_reasoning_updates_config_hot(tmp_path, monkeypatch, service):
    config_path = _entry_for(tmp_path, service)
    service.config_path = config_path
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.catalog.supported_params",
        lambda model: ("reasoning_effort",),
    )

    settings = SettingsManager(service.config, None, config_path=service.config_path)
    assert settings.reasoning_options()
    result = settings.apply_reasoning("high")
    assert result.ok

    assert "high" in result.message
    assert service.config.llm.reasoning_effort == "high"
    assert read_setting(service.paths, "llm")["reasoning_effort"] == "high"
    assert not config_path.with_name("models.toml").exists()


def test_reasoning_options_empty_when_unsupported(service, monkeypatch):
    monkeypatch.setattr("syvrio.backend.infra.llm.catalog.supported_params", lambda model: ())
    assert (
        SettingsManager(service.config, None, config_path=service.config_path).reasoning_options()
        == []
    )


def test_context_options_and_apply(tmp_path, monkeypatch, service):
    config_path = _entry_for(tmp_path, service)
    service.config_path = config_path

    monkeypatch.setattr("syvrio.backend.infra.llm.model_metadata", lambda *_: {})
    settings = SettingsManager(service.config, None, config_path=service.config_path)
    options = settings.context_options()
    assert options == [50_000, 100_000, 200_000, 400_000, 600_000]
    assert "60K" in settings.apply_context(60000).message
    assert service.config.chat.context_window == 60000
    assert read_setting(service.paths, "chat")["context_window"] == 60000
    assert "at least" in settings.apply_context(1000).message


@pytest.mark.parametrize("provider", ["custom", "deepseek", "spark"])
def test_model_change_preserves_same_provider_endpoint_and_credentials(
    tmp_path, monkeypatch, provider
):
    config_path = tmp_path / "service.toml"
    config_path.write_text(f'vault = "{(tmp_path / "vault").as_posix()}"\n', encoding="utf-8")
    config = Config(
        vault=tmp_path / "vault",
        retrieval=RetrievalConfig(method="keyword"),
        llm=LLMConfig(
            provider=provider,
            model="synthetic-old",
            base_url="https://provider.example.invalid/v1",
            api_key_env="SYNTHETIC_CUSTOM_KEY",
        ),
    )
    service = MemoryService(config, config_path=config_path)
    reloaded = []
    runtime = SimpleNamespace(reload_llm=reloaded.append, model_label=f"{provider}/synthetic-new")
    monkeypatch.setattr("syvrio.backend.infra.llm.model_metadata", lambda model: {})
    monkeypatch.setattr("syvrio.backend.infra.llm.catalog.supported_params", lambda model: ())
    assert (
        SettingsManager(service.config, runtime, config_path=service.config_path)
        .apply_model(provider, "synthetic-new")
        .ok
    )
    saved = load_config(config_path)
    assert saved.llm.model == "synthetic-new"
    assert saved.llm.base_url == "https://provider.example.invalid/v1"
    assert saved.llm.api_key_env == "SYNTHETIC_CUSTOM_KEY"
    assert reloaded == [config]


def test_settings_results_expose_codes_and_params(tmp_path, isolate_llm_credentials):
    service, runtime, settings = build(tmp_path)
    missing = settings.apply_model("qianwen", "qwen3.8-max")
    assert not missing.ok and missing.code == "provider_key_missing"
    assert missing.params == {"provider": "qianwen"}
    assert "Settings -> Providers" in missing.message

    invalid = settings.apply_reasoning("bogus")
    assert not invalid.ok and invalid.code == "invalid_reasoning"
    assert "allowed" in invalid.params

    small = settings.apply_context(1)
    assert not small.ok and small.code == "context_too_small"
    assert small.params["min"] == str(settings_module.MIN_CONTEXT_WINDOW)

    switched = settings.apply_model("deepseek", "deepseek-v4-pro")
    assert switched.ok and switched.code == "model_switched"
    assert set(switched.params) == {"model", "context", "reasoning"}

    allowed_value = settings.reasoning_options()[-1][0]
    reasoning = settings.apply_reasoning(allowed_value)
    assert reasoning.ok and reasoning.code == "reasoning_changed"
    assert set(reasoning.params) == {"label", "value"}

    unchanged = settings.apply_context(settings.context_window)
    assert unchanged.ok and unchanged.code == "context_unchanged"
    assert "context" in unchanged.params
