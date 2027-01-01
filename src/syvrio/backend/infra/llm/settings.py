"""模型、供应商、推理与上下文设置的技术管理。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import cache
from pathlib import Path

from syvrio.backend.infra.llm.models import (
    ModelOption,
    ModelType,
    ProviderOption,
    ProviderPreset,
    SettingsResult,
)

from ..config import (
    MIN_CONTEXT_WINDOW,
    Config,
    LLMConfig,
    context_window_options,
    read_api_key,
    update_config,
)
from ..formatting import format_tokens
from ..security.credentials import delete_api_key, save_api_key


class SettingsManager:
    def __init__(self, config: Config, runtime, *, config_path: Path | None) -> None:
        self.config = config
        self.config_path = config_path
        self.runtime = runtime

    # ---------- 查询 ----------

    def _model_sources(self) -> dict[str, tuple[LLMConfig, str]]:
        from syvrio.backend.infra.llm.providers import PRESETS, provider_base_url

        current = self.config.llm
        read_key = cache(read_api_key)
        sources = {}
        key = read_key(current.api_key_env)
        if key or not current.requires_api_key():
            sources[current.provider] = (
                replace(current, base_url=self.provider_endpoint(current.provider)),
                key,
            )
        for preset in PRESETS:
            if preset.key in {"custom", current.provider}:
                continue
            if key := read_key(preset.api_key_env):
                source = replace(
                    current,
                    provider=preset.key,
                    base_url=provider_base_url(current, preset),
                    api_key_env=preset.api_key_env,
                )
                sources[preset.key] = (source, key)
        return sources

    def model_catalog(
        self,
        *,
        cached_only: bool = False,
        refresh: bool = False,
        include_all: bool = False,
        model_type: ModelType | None = None,
    ) -> dict[str, list[str]]:
        from syvrio.backend.infra.llm import cached_provider_models, fetch_provider_models

        sources = self._model_sources()
        if cached_only:
            return {
                name: cached_provider_models(source, api_key=key, include_all=include_all) or []
                for name, (source, key) in sources.items()
            }
        if not sources:
            return {}
        type_filter = {} if model_type is None else {"model_type": model_type}
        with ThreadPoolExecutor(
            max_workers=len(sources), thread_name_prefix="syvrio-models"
        ) as pool:
            requests = {
                name: pool.submit(
                    fetch_provider_models,
                    source,
                    refresh=refresh,
                    api_key=key,
                    include_all=include_all,
                    **type_filter,
                )
                for name, (source, key) in sources.items()
            }
            return {key: request.result() for key, request in requests.items()}

    def model_options(
        self,
        fetched: dict[str, list[str]] | list[str] | None = None,
        capabilities: bool = True,
        *,
        include_all: bool = False,
    ) -> list[ModelOption]:
        from syvrio.backend.infra.llm import model_metadata, supported_params
        from syvrio.backend.infra.llm.providers import provider_label

        current = self.config.llm
        catalog = {current.provider: fetched} if isinstance(fetched, list) else fetched
        if catalog is None:
            catalog = self.model_catalog(cached_only=True, include_all=include_all)
        entries = [(provider, model) for provider, models in catalog.items() for model in models]
        recent = {key: index for index, key in enumerate(current.recent_model_ids())}

        seen: set[tuple[str, str]] = set()
        options: list[ModelOption] = []
        for provider, model in entries:
            if (provider, model) in seen:
                continue
            seen.add((provider, model))
            caps: list[str] = []
            if capabilities:
                key = replace(current, provider=provider, model=model).litellm_model()
                info = model_metadata(key)
                max_input = info.get("max_input_tokens")
                if max_input:
                    try:
                        caps.append(format_tokens(int(max_input)))
                    except (TypeError, ValueError):
                        pass
                if "reasoning_effort" in supported_params(key):
                    caps.append("reasoning")
            display_provider = provider_label(provider)
            label = f"{display_provider} · {model}"
            if caps:
                label += f"  ({', '.join(caps)})"
            options.append(
                ModelOption(
                    provider,
                    model,
                    label,
                    current=(provider, model) == (current.provider, current.model),
                    recent=(provider, model) in recent,
                    provider_label=display_provider,
                )
            )
        options.sort(key=lambda option: recent.get((option.provider, option.model), len(recent)))
        return options

    def model_choices(self, catalog: dict[str, list[str]]) -> list[ModelOption]:
        from syvrio.backend.infra.llm.providers import provider_label

        options = self.model_options(catalog, capabilities=False)
        current = self.config.llm
        if not any(option.current for option in options):
            label = f"{current.provider}/{current.model}"
            options.insert(
                0,
                ModelOption(
                    current.provider,
                    current.model,
                    label,
                    current=True,
                    recent=True,
                    provider_label=provider_label(current.provider),
                ),
            )
        return options

    def search_models(
        self,
        query: str = "",
        *,
        refresh: bool = False,
        include_all: bool = False,
        model_type: ModelType | None = None,
    ) -> tuple[list[ModelOption], list[str]]:
        from syvrio.backend.infra.llm import cached_provider_models

        type_filter = {} if model_type is None else {"model_type": model_type}
        catalog = self.model_catalog(refresh=refresh, include_all=include_all, **type_filter)
        options = (
            self.model_choices(catalog)
            if model_type is None
            else self.model_options(catalog, capabilities=False)
        )
        needle = query.strip().casefold()
        matches = [
            option
            for option in options
            if needle in f"{option.provider}/{option.model}".casefold()
            or needle in option.label.casefold()
        ]
        # 目录只有专用模型不是供应商读取失败。
        unavailable = [name for name, models in catalog.items() if not models]
        if unavailable and (not include_all or model_type is not None):
            sources = self._model_sources()
            unavailable = [
                name
                for name in unavailable
                if name not in sources
                or not cached_provider_models(
                    sources[name][0], api_key=sources[name][1], include_all=True
                )
            ]
        return matches, unavailable

    def _credential_name(self, preset: ProviderPreset) -> str:
        current = self.config.llm
        return current.api_key_env if preset.key == current.provider else preset.api_key_env

    def provider_options(self) -> list[ProviderOption]:
        from syvrio.backend.infra.llm.providers import PRESETS, provider_label

        current = self.config.llm
        options = []
        for preset in PRESETS:
            if preset.key == "custom":
                continue
            credential = self._credential_name(preset)
            configured = bool(read_api_key(credential))
            options.append(
                ProviderOption(
                    key=preset.key,
                    label=provider_label(preset.key),
                    configured=configured,
                    current=preset.key == current.provider,
                    can_remove_key=configured and credential != current.api_key_env,
                )
            )
        return options

    def supports_provider(self, provider: str) -> bool:
        return self._preset(provider) is not None

    def reasoning_options(self) -> list[tuple[str, str]]:
        from syvrio.backend.infra.llm import reasoning_values

        return [(value, value or "default") for value in reasoning_values(self.config.llm)]

    def reasoning_selection(self) -> tuple[str, str]:
        llm = self.config.llm
        if llm.is_spark:
            return "Thinking mode", llm.spark_thinking
        return "Reasoning effort", llm.reasoning_effort or ""

    def context_options(self) -> list[int]:
        return context_window_options(self._max_input())

    @property
    def context_window(self) -> int:
        return self.config.chat.context_window

    @property
    def model_label(self) -> str:
        return self.runtime.model_label

    # ---------- 应用 ----------

    def set_provider_key(self, provider: str, api_key: str) -> SettingsResult:
        return self._save_provider_key(provider, api_key, updating=False)

    def update_provider_key(self, provider: str, api_key: str) -> SettingsResult:
        return self._save_provider_key(provider, api_key, updating=True)

    def _save_provider_key(self, provider: str, api_key: str, *, updating: bool) -> SettingsResult:
        from syvrio.backend.infra.llm.providers import provider_label

        preset = self._preset(provider)
        if preset is None:
            return SettingsResult(False, f"Unknown provider: {provider}")
        key = api_key.strip()
        if not key:
            return SettingsResult(False, "API key is empty; nothing changed.")
        if not save_api_key(self._credential_name(preset), key):
            return SettingsResult(False, "Could not save the API key to system credentials.")
        if updating:
            return SettingsResult(True, f"{provider_label(preset.key)} API key updated.")
        return SettingsResult(
            True,
            f"{provider_label(preset.key)} API key saved. Choose an API-listed model to switch.",
        )

    def provider_endpoint(self, provider: str) -> str:
        from syvrio.backend.infra.llm.providers import provider_base_url

        current = self.config.llm
        preset = self._preset(provider)
        return (
            provider_base_url(current, preset)
            if preset
            else current.provider_urls.get(provider, current.base_url)
        )

    def provider_default_endpoint(self, provider: str) -> str:
        preset = self._preset(provider)
        return preset.base_url if preset else ""

    def set_provider_endpoint(self, provider: str, endpoint: str) -> SettingsResult:
        from syvrio.backend.infra.llm.providers import normalize_provider_url, provider_label

        current = self.config.llm
        if provider != current.provider and self._preset(provider) is None:
            return SettingsResult(False, f"Unknown provider: {provider}")
        try:
            endpoint = normalize_provider_url(endpoint)
        except ValueError as exc:
            return SettingsResult(False, str(exc))
        active = provider == current.provider
        llm = replace(
            current,
            base_url=endpoint if active else current.base_url,
            provider_urls={**current.provider_urls, provider: endpoint},
        )
        config = self.config
        update_config(self.config_path, config, llm=llm)
        if active and self.runtime is not None:
            self.runtime.reload_llm(config)
        message = f"{provider_label(provider)} Base URL saved."
        if active:
            message += " Applies next turn."
        return SettingsResult(True, message, True)

    def reset_provider_endpoint(self, provider: str) -> SettingsResult:
        from syvrio.backend.infra.llm.providers import provider_label

        preset = self._preset(provider)
        if preset is None or not preset.base_url:
            return SettingsResult(
                False, f"{provider_label(provider)} does not have a default Base URL."
            )
        current = self.config.llm
        active = provider == current.provider
        urls = {k: v for k, v in current.provider_urls.items() if k != provider}
        llm = replace(
            current,
            base_url=preset.base_url if active else current.base_url,
            provider_urls=urls,
        )
        config = self.config
        update_config(self.config_path, config, llm=llm)
        if active and self.runtime is not None:
            self.runtime.reload_llm(config)
        message = f"{provider_label(provider)} Base URL reset to default."
        if active:
            message += " Applies next turn."
        return SettingsResult(True, message, True)

    def remove_provider_key(self, provider: str) -> SettingsResult:
        from syvrio.backend.infra.llm.providers import provider_label

        preset = self._preset(provider)
        if preset is None:
            return SettingsResult(False, f"Unknown provider: {provider}")
        label = provider_label(preset.key)
        credential = self._credential_name(preset)
        if credential == self.config.llm.api_key_env:
            return SettingsResult(
                False, "The current model uses this API key. Switch models before removing it."
            )
        if not read_api_key(credential):
            return SettingsResult(False, f"{label} has no saved API key.")
        if not delete_api_key(credential):
            return SettingsResult(
                False, f"Could not delete the {label} API key from system credentials."
            )
        return SettingsResult(True, f"{label} API key deleted.")

    def apply_model(self, provider: str, model: str) -> SettingsResult:
        from syvrio.backend.infra.llm import reasoning_values

        current = self.config.llm
        preset = self._preset(provider)
        new_llm = replace(
            current,
            provider=provider,
            model=model,
            base_url=self.provider_endpoint(provider),
            provider_urls={
                **({current.provider: current.base_url} if current.base_url else {}),
                **current.provider_urls,
            },
            api_key_env=preset.api_key_env
            if preset and provider != current.provider
            else current.api_key_env,
            recent_models=current.recent_model_ids(),
        )
        if new_llm.provider != current.provider and not new_llm.api_key():
            return SettingsResult(
                False,
                f"{provider} has no API key yet. Add one under Settings -> Providers, then switch again.",
                code="provider_key_missing",
                params={"provider": provider},
            )

        if new_llm.is_spark:
            if new_llm.spark_thinking:
                modes = reasoning_values(new_llm)
                if new_llm.spark_thinking not in modes:
                    new_llm.spark_thinking = modes[0] if modes else ""
        elif new_llm.reasoning_effort and new_llm.reasoning_effort not in reasoning_values(new_llm):
            new_llm.reasoning_effort = None
        context_window = self.config.chat.context_window

        new_llm.recent_models = new_llm.recent_model_ids()
        self._save_turn_settings(new_llm, context_window)
        reasoning = self.reasoning_selection()[1] or "default"
        return SettingsResult(
            True,
            f"Model switched: {self.runtime.model_label}"
            f" · context {format_tokens(context_window)}"
            f" · reasoning {reasoning} · applies next turn.",
            True,
            code="model_switched",
            params={
                "model": self.runtime.model_label,
                "context": format_tokens(context_window),
                "reasoning": reasoning,
            },
        )

    def apply_reasoning(self, value: str) -> SettingsResult:
        from syvrio.backend.infra.llm import reasoning_values

        llm = self.config.llm
        choices = reasoning_values(llm)
        if value not in choices:
            allowed = ", ".join(option or "default" for option in choices)
            return SettingsResult(
                False,
                f"Allowed thinking options: {allowed or '(none)'}.",
                code="invalid_reasoning",
                params={"allowed": allowed or "(none)"},
            )
        if self.config.llm is not llm:
            return SettingsResult(
                False,
                "The active model changed. Reopen Thinking and try again.",
                code="model_changed",
            )
        if llm.is_spark:
            new_llm = replace(llm, spark_thinking=value)
        else:
            new_llm = replace(llm, reasoning_effort=value or None)
        self._save_turn_settings(new_llm, self.context_window)
        label, current = self.reasoning_selection()
        return SettingsResult(
            True,
            f"{label}: {current or 'default'} · applies next turn.",
            True,
            code="reasoning_changed",
            params={"label": label, "value": current or "default"},
        )

    def apply_context(self, value: int) -> SettingsResult:
        max_input = self._max_input()
        if value < MIN_CONTEXT_WINDOW:
            return SettingsResult(
                False,
                f"Context window must be at least {MIN_CONTEXT_WINDOW:,} tokens.",
                code="context_too_small",
                params={"min": str(MIN_CONTEXT_WINDOW)},
            )
        if max_input and value > max_input:
            note = f"This model can use up to {format_tokens(max_input)} tokens."
        else:
            note = ""
        if value == self.config.chat.context_window:
            return SettingsResult(
                True,
                "Context window unchanged.",
                code="context_unchanged",
                params={"context": format_tokens(value)},
            )
        self._save_turn_settings(self.config.llm, value)
        return SettingsResult(
            True,
            f"Context window set to {format_tokens(value)} · applies next turn. {note}".strip(),
            True,
            code="context_changed",
            params={"context": format_tokens(value), "note": note},
        )

    # ---------- 内部 ----------

    def _save_turn_settings(self, llm: LLMConfig, context_window: int) -> None:
        config = self.config
        model_changed = config.llm is not llm
        update_config(self.config_path, config, llm=llm, context_window=context_window)
        if model_changed and self.runtime is not None:
            self.runtime.reload_llm(config)

    def _preset(self, provider: str):
        from syvrio.backend.infra.llm.providers import PRESETS

        preset = next((item for item in PRESETS if item.key == provider), None)
        return None if preset is None or preset.key == "custom" else preset

    def _max_input(self) -> int | None:
        from syvrio.backend.infra.llm import model_metadata

        max_input = model_metadata(self.config.llm.litellm_model()).get("max_input_tokens")
        try:
            return int(max_input) if max_input else None
        except (TypeError, ValueError):
            return None
