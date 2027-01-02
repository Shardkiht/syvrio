"""SettingsManager：不访问真实 Keyring/API。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from syvrio.backend.infra.config import Config, LLMConfig, RetrievalConfig, load_config
from syvrio.backend.infra.llm import settings as settings_module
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


def _entry_for(tmp_path, service):
    entry = tmp_path / "service.toml"
    entry.write_text(f'vault = "{service.config.vault.as_posix()}"\n', encoding="utf-8")
    return entry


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
