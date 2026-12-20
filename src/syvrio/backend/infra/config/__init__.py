from __future__ import annotations

import math
import os
import re
import sqlite3
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from threading import Lock

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.database import database_path
from syvrio.backend.infra.persistence.files import atomic_write
from syvrio.backend.infra.persistence.paths import default_config_dir, runtime_path
from syvrio.backend.infra.persistence.settings import read_all_settings, write_settings

from ..security.credentials import KEYRING_SERVICE as KEYRING_SERVICE
from ..security.credentials import credential_revision as credential_revision
from ..security.credentials import stored_key
from .files import (
    DYNAMIC_KEYS,
    ENTRY_FILENAME,
    MEMORY_SECTIONS,
    ConfigError,
    ConfigFiles,
    ConfigWriteError,
    file_for,
    merge,
    package_defaults,
    resolve_entry,
)
from .files import (
    toml_literal as toml_literal,
)
from .routing import SearchRouting as SearchRouting
from .routing import _check as _check_search_routing
from .routing import clear_search_routing, default_routing, write_search_routing
from .routing import default_searxng_url as default_searxng_url

DEFAULTS = package_defaults()
DEFAULT_BASE_URL = DEFAULTS["llm"]["base_url"]
DEFAULT_MODEL = DEFAULTS["llm"]["model"]
DEFAULT_API_KEY_ENV = DEFAULTS["llm"]["api_key_env"]
QIANWEN_BASE_URL = "https://maas.qianwenaiapi.com/compatible-mode/v1"
QIANWEN_API_KEY_ENV = "QIANWEN_API_KEY"
MIN_CONTEXT_WINDOW = 50_000
CONTEXT_WINDOW_PRESETS = (MIN_CONTEXT_WINDOW, 100_000, 200_000, 400_000, 600_000)


def context_window_options(maximum: int | None) -> list[int]:
    return [size for size in CONTEXT_WINDOW_PRESETS if not maximum or size <= maximum] or [
        MIN_CONTEXT_WINDOW
    ]


DEFAULT_CONTEXT_WINDOW = DEFAULTS["chat"]["context_window"]
DEFAULT_EMBEDDING_MODEL = DEFAULTS["retrieval"]["embedding"]["model"]
DEFAULT_EMBEDDING_BASE_URL = DEFAULTS["retrieval"]["embedding"]["base_url"]
SPARK_THINKING_MODES = ("auto", "disabled", "enabled")
CONFIG_FILENAME = ENTRY_FILENAME
RECENT_MODEL_LIMIT = 6
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@dataclass(slots=True)
class LLMConfig:
    provider: str = DEFAULTS["llm"]["provider"]
    base_url: str = DEFAULTS["llm"]["base_url"]
    model: str = DEFAULTS["llm"]["model"]
    api_key_env: str = DEFAULTS["llm"]["api_key_env"]
    reasoning_effort: str | None = DEFAULTS["llm"]["reasoning_effort"] or None
    num_retries: int = DEFAULTS["llm"]["num_retries"]
    temperature: float | None = None
    timeout: float = DEFAULTS["llm"]["timeout"]
    spark_thinking: str = DEFAULTS["llm"]["spark_thinking"]
    provider_urls: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULTS["llm"]["provider_urls"])
    )
    recent_models: list[tuple[str, str]] = field(
        default_factory=lambda: list(DEFAULTS["llm"]["recent_models"])
    )

    def recent_model_ids(self) -> list[tuple[str, str]]:
        models = [(self.provider, self.model), *self.recent_models]
        return list(
            dict.fromkeys(
                (provider, model)
                for provider, model in models
                if provider.strip() and model.strip()
            )
        )[:RECENT_MODEL_LIMIT]

    @property
    def is_spark(self) -> bool:
        return self.provider.strip().lower() == "spark"

    @property
    def uses_qianwen_api(self) -> bool:
        return (
            self.provider.strip().lower() == "qianwen"
            and self.base_url.rstrip("/") == QIANWEN_BASE_URL
        )

    def litellm_model(self) -> str:
        provider = (self.provider or "").strip().lower()
        model = (self.model or "").strip()
        # 这些接口遵循 OpenAI 的传输协议，包括带命名空间的模型 ID。
        if provider in (
            "",
            "custom",
            "local",
            "openai-compatible",
            "siliconflow",
            "spark",
            "qianwen",
            "sensenova",
        ):
            return model if model.startswith("openai/") else f"openai/{model}"
        if model.startswith(f"{provider}/"):
            return model
        return f"{provider}/{model}"

    def requires_api_key(self) -> bool:
        """本地模型可以匿名访问，远程模型使用凭据库保存的密钥。"""
        return (self.provider or "").strip().lower() not in {"ollama", "local", "lmstudio"}

    def api_key(self) -> str | None:
        return read_api_key(self.api_key_env) or None


@dataclass(slots=True)
class ChatConfig:
    context_window: int = DEFAULTS["chat"]["context_window"]
    reserve_output_tokens: int = DEFAULTS["chat"]["reserve_output_tokens"]
    compact_threshold: float = DEFAULTS["chat"]["compact_threshold"]
    max_tool_steps: int = DEFAULTS["chat"]["max_tool_steps"]
    tool_timeout: float = DEFAULTS["chat"]["tool_timeout"]
    auto_recall: int = DEFAULTS["recall"]["auto_recall"]
    recall_rewrite: bool = DEFAULTS["recall"]["recall_rewrite"]
    recall_context_turns: int = DEFAULTS["recall"]["recall_context_turns"]
    auto_reflect: bool = DEFAULTS["dream"]["auto_reflect"]
    dream_auto_interval_hours: float = DEFAULTS["dream"]["dream_auto_interval_hours"]
    extract_on_exit: bool = DEFAULTS["distillation"]["extract_on_exit"]
    cue_limit: int = DEFAULTS["recall"]["cue_limit"]
    rewrite_timeout: float = DEFAULTS["recall"]["rewrite_timeout"]
    recall_limit: int = DEFAULTS["distillation"]["recall_limit"]
    default_budget: int = DEFAULTS["dream"]["default_budget"]


@dataclass(slots=True)
class EmbeddingConfig:
    backend: str = DEFAULTS["retrieval"]["embedding"]["backend"]
    model: str = DEFAULTS["retrieval"]["embedding"]["model"]
    provider: str = DEFAULTS["retrieval"]["embedding"]["provider"]
    base_url: str = DEFAULTS["retrieval"]["embedding"]["base_url"]
    api_key_env: str = DEFAULTS["retrieval"]["embedding"]["api_key_env"]
    query_prefix: str = DEFAULTS["retrieval"]["embedding"]["query_prefix"]


@dataclass(slots=True)
class RetrievalConfig:
    default_limit: int = DEFAULTS["retrieval"]["default_limit"]
    method: str = DEFAULTS["retrieval"]["method"]
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)


@dataclass(slots=True)
class SearchConfig:
    enabled: bool = DEFAULTS["search_routing"]["enabled"]
    providers: list[str] = field(
        default_factory=lambda: list(DEFAULTS["search_routing"]["providers"])
    )
    base_url: str = DEFAULTS["search"]["base_url"]
    timeout: float = DEFAULTS["search"]["timeout"]
    max_results: int = DEFAULTS["search"]["max_results"]
    cache_ttl: int = DEFAULTS["search"]["cache_ttl"]
    transport: str = DEFAULTS["search"]["transport"]
    auto_start: bool = DEFAULTS["search"]["auto_start"]
    # 上游搜索引擎；空列表表示沿用 daemon 的 DEFAULT_SEARCH_ENGINE（默认 bing）。
    engines: list[str] = field(default_factory=lambda: list(DEFAULTS["search"]["engines"]))
    fetch_timeout: float = DEFAULTS["search"]["fetch_timeout"]
    # 首选引擎空结果或失败时的免费候补引擎序列（仍经 open-websearch）。
    fallback_engines: list[str] = field(
        default_factory=lambda: list(DEFAULTS["search"]["fallback_engines"])
    )
    # 每次自动搜索最多尝试的上游引擎数（含首选）；显式指定引擎时不回退。
    max_engines: int = DEFAULTS["search"]["max_engines"]
    # 显式 search_engine 数组允许的最大引擎数；0 表示不限制。
    max_search_engines: int = DEFAULTS["search"]["max_search_engines"]
    # 一次搜索所有引擎回退共享的超时预算，秒；超出即停止候补。
    timeout_budget: float = DEFAULTS["search"]["timeout_budget"]
    # 一次搜索跨所有 provider 共享的请求次数上限；超出即返回当前最佳候选。
    max_requests: int = DEFAULTS["search"]["max_requests"]
    # AnySearch 的检索区域与语言；匿名和 Key 模式共用。
    anysearch_zone: str = DEFAULTS["search"]["anysearch_zone"]
    anysearch_language: str = DEFAULTS["search"]["anysearch_language"]
    # 自托管 SearXNG 实例；与 open-websearch 的 base_url 相互独立。
    searxng_base_url: str = DEFAULTS["search"]["searxng_base_url"]
    searxng_timeout: float = DEFAULTS["search"]["searxng_timeout"]


def read_api_key(name: str) -> str:
    """按条目名读取系统凭据库中的密钥。"""
    return (stored_key(name) or "").strip()


@dataclass(slots=True)
class FetchConfig:
    # 网页抓取的 provider 顺序；与 search.providers 相互独立。
    providers: list[str] = field(
        default_factory=lambda: list(DEFAULTS["search_routing"]["fetch_providers"])
    )


@dataclass(slots=True)
class WebShareConfig:
    domain: str = DEFAULTS["web_share"]["domain"]
    github_user_id: str = DEFAULTS["web_share"]["github_user_id"]


@dataclass(slots=True)
class BackgroundConfig:
    min_request_interval: float = DEFAULTS["background"]["min_request_interval"]


@dataclass(slots=True)
class DistillationConfig:
    enabled: bool = DEFAULTS["distillation"]["enabled"]
    context_window: int = DEFAULTS["distillation"]["context_window"]
    chunk_max_chars: int = DEFAULTS["distillation"]["chunk_max_chars"]


@dataclass(slots=True)
class MaintenanceConfig:
    enabled: bool = DEFAULTS["maintenance"]["enabled"]
    context_window: int = DEFAULTS["maintenance"]["context_window"]
    max_shortlist: int = DEFAULTS["maintenance"]["max_shortlist"]
    interval_hours: float = DEFAULTS["maintenance"]["interval_hours"]


@dataclass(slots=True)
class DreamConfig:
    context_window: int = DEFAULTS["dream"]["context_window"]
    profile_batch_items: int = DEFAULTS["dream"]["profile_batch_items"]
    profile_batch_tokens: int = DEFAULTS["dream"]["profile_batch_tokens"]
    infer_batch_items: int = DEFAULTS["dream"]["infer_batch_items"]
    infer_batch_tokens: int = DEFAULTS["dream"]["infer_batch_tokens"]
    resume_interval_hours: float = DEFAULTS["dream"]["resume_interval_hours"]


@dataclass(slots=True)
class BackupConfig:
    enabled: bool = DEFAULTS["backup"]["enabled"]
    interval_days: int = DEFAULTS["backup"]["interval_days"]
    time: str = DEFAULTS["backup"]["time"]
    keep: int = DEFAULTS["backup"]["keep"]


@dataclass(slots=True)
class UpdateConfig:
    channel: str = DEFAULTS["update"]["channel"]
    service: str = DEFAULTS["update"]["service"]
    port: int = DEFAULTS["update"]["port"]
    python: str = DEFAULTS["update"]["python"]
    uv: str = DEFAULTS["update"]["uv"]


@dataclass(slots=True)
class Config:
    vault: Path
    llm: LLMConfig = field(default_factory=LLMConfig)
    chat: ChatConfig = field(default_factory=ChatConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    fetch: FetchConfig = field(default_factory=FetchConfig)
    runtime: str = DEFAULTS["runtime"]
    web_share: WebShareConfig = field(default_factory=WebShareConfig, kw_only=True)
    backup: BackupConfig = field(default_factory=BackupConfig, kw_only=True)
    update: UpdateConfig = field(default_factory=UpdateConfig, kw_only=True)
    background: BackgroundConfig = field(default_factory=BackgroundConfig, kw_only=True)
    distillation: DistillationConfig = field(default_factory=DistillationConfig, kw_only=True)
    maintenance: MaintenanceConfig = field(default_factory=MaintenanceConfig, kw_only=True)
    dream: DreamConfig = field(default_factory=DreamConfig, kw_only=True)
    _baseline: dict | None = field(default=None, repr=False, compare=False, kw_only=True)
    _allow_create: bool = field(default=False, repr=False, compare=False, kw_only=True)
    _update_lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)

    def paths(self, config_file: Path | None = None) -> SyvrioPaths:
        return SyvrioPaths(
            self.vault,
            runtime_path(self.runtime),
            resolve_config_path(config_file),
        )


def default_config_path() -> Path:
    env_path = os.environ.get("SYVRIO_CONFIG")
    if env_path:
        return resolve_entry(env_path)
    return default_config_dir() / CONFIG_FILENAME


def default_vault_path() -> Path:
    env_vault = os.environ.get("SYVRIO_VAULT")
    if env_vault:
        return Path(env_vault).expanduser()
    return Path(DEFAULTS["vault"]).expanduser()


def _validate_types(data: dict, defaults: dict, prefix: str = "") -> None:
    if prefix == "llm":
        # 可选字段只参与类型校验，不注入到运行时默认配置。
        defaults = {**defaults, "temperature": 0.0}
    # 自定义厂商端点允许动态名称，其余键由默认配置描述。
    if prefix != "llm.provider_urls":
        for key in data.keys() - defaults.keys():
            name = f"{prefix}.{key}" if prefix else key
            raise ConfigError(f"未知配置字段 {name}。")
    for key, default in defaults.items():
        if key not in data:
            continue
        name = f"{prefix}.{key}" if prefix else key
        value = data[key]
        if isinstance(default, dict):
            if not isinstance(value, dict):
                raise ConfigError(f"配置字段 {name} 必须是表（section）。")
            _validate_types(value, default, name)
        elif isinstance(default, list):
            if name == "llm.recent_models":
                if not isinstance(value, list) or any(
                    not isinstance(pair, list)
                    or len(pair) != 2
                    or any(not isinstance(part, str) or not part.strip() for part in pair)
                    for pair in value
                ):
                    raise ConfigError(
                        "配置字段 llm.recent_models 必须是 [供应商, 模型] 字符串对的数组。"
                    )
                continue
            if not isinstance(value, list):
                raise ConfigError(f"配置字段 {name} 必须是字符串数组。")
            for index, item in enumerate(value):
                if not isinstance(item, str):
                    raise ConfigError(f"配置字段 {name}[{index}] 必须是字符串。")
        elif isinstance(default, bool):
            if type(value) is not bool:
                raise ConfigError(f"配置字段 {name} 必须是布尔值（true/false）。")
        elif isinstance(default, int):
            if type(value) is not int:
                raise ConfigError(f"配置字段 {name} 必须是整数。")
        elif isinstance(default, float):
            if type(value) not in (int, float):
                raise ConfigError(f"配置字段 {name} 必须是数值。")
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise ConfigError(f"配置字段 {name} 必须是有限数值。")
        elif not isinstance(value, str):
            # vault 在默认对象中是 Path；reasoning_effort 的默认值为 None。
            raise ConfigError(f"配置字段 {name} 必须是字符串。")


def _validate_range(
    data: dict, name: str, *, positive: bool = False, unit_interval: bool = False
) -> None:
    value = data
    for key in name.split("."):
        if key not in value:
            return
        value = value[key]
    if unit_interval:
        if not 0 <= value <= 1:
            raise ConfigError(f"配置字段 {name} 必须在 0 到 1 之间（含边界）。")
    elif positive:
        if value <= 0:
            raise ConfigError(f"配置字段 {name} 必须大于 0。")
    elif value < 0:
        raise ConfigError(f"配置字段 {name} 必须大于或等于 0。")


def _validate_config(data: dict) -> None:
    _validate_types(data, DEFAULTS)
    if any(
        not isinstance(url, str) or not url.strip()
        for url in data.get("llm", {}).get("provider_urls", {}).values()
    ):
        raise ConfigError("配置字段 llm.provider_urls 的值必须是非空字符串。")
    if data.get("llm", {}).get("spark_thinking", "") not in ("", *SPARK_THINKING_MODES):
        raise ConfigError("配置字段 llm.spark_thinking 必须为空或为 enabled、auto、disabled。")
    for name in (
        "llm.timeout",
        "chat.max_tool_steps",
        "chat.tool_timeout",
        "search.timeout",
        "search.max_results",
        "search.fetch_timeout",
        "recall.rewrite_timeout",
        "retrieval.default_limit",
        "distillation.context_window",
        "distillation.chunk_max_chars",
        "distillation.recall_limit",
        "maintenance.context_window",
        "maintenance.max_shortlist",
        "maintenance.interval_hours",
        "dream.context_window",
        "dream.profile_batch_items",
        "dream.profile_batch_tokens",
        "dream.infer_batch_items",
        "dream.infer_batch_tokens",
        "dream.dream_auto_interval_hours",
        "dream.resume_interval_hours",
        "search.max_engines",
        "search.timeout_budget",
        "search.max_requests",
        "backup.interval_days",
        "backup.keep",
        "update.port",
    ):
        _validate_range(data, name, positive=True)
    for name in (
        "llm.num_retries",
        "llm.temperature",
        "chat.reserve_output_tokens",
        "recall.auto_recall",
        "recall.recall_context_turns",
        "search.cache_ttl",
        "search.max_search_engines",
        "recall.cue_limit",
        "background.min_request_interval",
        "dream.default_budget",
    ):
        _validate_range(data, name)
    _validate_range(data, "chat.compact_threshold", unit_interval=True)
    if data.get("dream", {}).get("default_budget", 0) > 20:
        raise ConfigError("dream.default_budget 必须在 0 到 20 之间。")
    backup_time = data.get("backup", {}).get("time")
    if backup_time is not None and not _TIME_RE.match(backup_time):
        raise ConfigError("配置字段 backup.time 必须是 24 小时制 HH:MM（例如 04:00）。")
    update_port = data.get("update", {}).get("port")
    if update_port is not None and update_port > 65535:
        raise ConfigError("配置字段 update.port 必须在 1 到 65535 之间。")


def _settings_data(config: Config) -> dict:
    data = {
        name: asdict(getattr(config, name))
        for name in ("llm", "chat", "search", "retrieval", "web_share", "backup", "update")
    }
    data.update(vault=config.vault.as_posix(), runtime=config.runtime)
    llm = data["llm"]
    llm["reasoning_effort"] = llm["reasoning_effort"] or ""
    if llm["temperature"] is None:
        llm.pop("temperature")
    llm["recent_models"] = [list(pair) for pair in llm["recent_models"]]
    search = data["search"]
    data["search_routing"] = {
        "enabled": search.pop("enabled"),
        "providers": search.pop("providers"),
        "fetch_providers": list(config.fetch.providers),
    }
    for section, names in MEMORY_SECTIONS.items():
        data[section] = {name: data["chat"].pop(name) for name in names}
    data["background"].update(asdict(config.background))
    data["distillation"].update(asdict(config.distillation))
    data["maintenance"].update(asdict(config.maintenance))
    data["dream"].update(asdict(config.dream))
    return data


def _static_part(data: dict) -> dict:
    return {k: v for k, v in data.items() if k not in DYNAMIC_KEYS}


def _dynamic_part(data: dict) -> dict:
    return {k: v for k, v in data.items() if k in DYNAMIC_KEYS}


def _options(cls, data: dict) -> dict:
    return {f.name: data[f.name] for f in fields(cls) if f.name in data}


def _validate_static(overrides: dict, paths: ConfigFiles) -> None:
    for key, value in overrides.items():
        try:
            _validate_config({key: value})
        except ConfigError as exc:
            raise ConfigError(f"{paths.paths[file_for(key)]} ({key}): {exc}") from exc


def _validate_dynamic(overrides: dict, db_label: Path) -> None:
    for key, value in overrides.items():
        if key not in DYNAMIC_KEYS:
            continue
        try:
            _validate_config({key: value})
        except ConfigError as exc:
            raise ConfigError(f"{db_label} ({key}): {exc}") from exc


def _build(
    static_overrides: dict,
    dynamic_overrides: dict,
    defaults: dict,
    paths: ConfigFiles,
    db_label: Path,
) -> Config:
    _validate_static(static_overrides, paths)
    known_dynamic = {k: v for k, v in dynamic_overrides.items() if k in DYNAMIC_KEYS}
    _validate_dynamic(known_dynamic, db_label)
    overrides = {**static_overrides, **known_dynamic}
    data = merge(defaults, overrides)
    llm = _options(LLMConfig, data["llm"])
    if llm["provider"] == "qianwen":
        configured = known_dynamic.get("llm", {})
        llm["base_url"] = configured.get("base_url", QIANWEN_BASE_URL)
        llm["api_key_env"] = configured.get("api_key_env", QIANWEN_API_KEY_ENV)
    llm["base_url"] = llm["provider_urls"].get(llm["provider"], llm["base_url"])
    llm["reasoning_effort"] = llm["reasoning_effort"].strip() or None
    llm["recent_models"] = [tuple(pair) for pair in llm["recent_models"]]
    chat = dict(data["chat"])
    for section, names in MEMORY_SECTIONS.items():
        chat.update({name: data[section][name] for name in names})
    chat["context_window"] = max(MIN_CONTEXT_WINDOW, chat["context_window"])
    retrieval = _options(RetrievalConfig, data["retrieval"])
    retrieval["embedding"] = EmbeddingConfig(**_options(EmbeddingConfig, retrieval["embedding"]))
    search = _options(SearchConfig, data["search"])
    routing = data["search_routing"]
    search["enabled"] = routing["enabled"]
    search["providers"] = routing["providers"]
    for key in ("engines", "fallback_engines", "providers"):
        values = [s for s in search[key] if s.strip()]
        if key != "providers":
            values = list(dict.fromkeys(s.strip() for s in values))
        fallback = (
            defaults["search_routing"]["providers"]
            if key == "providers"
            else defaults["search"][key]
        )
        search[key] = values or fallback
    config = Config(
        vault=Path(
            static_overrides.get("vault") or os.environ.get("SYVRIO_VAULT") or defaults["vault"]
        ).expanduser(),
        runtime=data["runtime"],
        llm=LLMConfig(**llm),
        chat=ChatConfig(**_options(ChatConfig, chat)),
        background=BackgroundConfig(**_options(BackgroundConfig, data["background"])),
        distillation=DistillationConfig(**_options(DistillationConfig, data["distillation"])),
        maintenance=MaintenanceConfig(**_options(MaintenanceConfig, data["maintenance"])),
        dream=DreamConfig(**_options(DreamConfig, data["dream"])),
        retrieval=RetrievalConfig(**retrieval),
        search=SearchConfig(**search),
        web_share=WebShareConfig(**_options(WebShareConfig, data["web_share"])),
        backup=BackupConfig(**_options(BackupConfig, data["backup"])),
        update=UpdateConfig(**_options(UpdateConfig, data["update"])),
        fetch=FetchConfig(providers=[p for p in routing["fetch_providers"] if p.strip()]),
    )
    config._baseline = _settings_data(config)
    return config


def load_config(path: Path | str | None = None) -> Config:
    entry = resolve_config_path(path)
    layout = ConfigFiles(entry)
    defaults = package_defaults()
    required = path is not None or bool(os.environ.get("SYVRIO_CONFIG"))
    if required and not entry.exists() and not layout.journal.exists():
        raise ConfigError(f"指定的入口配置文件不存在：{entry}")
    with layout.lock:
        static_overrides = layout.read()
        if required and not entry.exists():
            raise ConfigError(f"指定的入口配置文件不存在：{entry}")
        _validate_static(static_overrides, layout)
        vault = Path(
            static_overrides.get("vault") or os.environ.get("SYVRIO_VAULT") or defaults["vault"]
        ).expanduser()
        runtime = static_overrides.get("runtime", defaults["runtime"])
        syvrio_paths = SyvrioPaths(vault, runtime_path(runtime), entry)
        try:
            dynamic_overrides = read_all_settings(syvrio_paths)
        except sqlite3.Error as exc:
            raise ConfigError(f"无法读取主库 settings 表：{exc}") from exc
    return _build(
        static_overrides, dynamic_overrides, defaults, layout, database_path(syvrio_paths)
    )


def load_uninitialized_config(path: Path | str, vault: Path, runtime: str = "") -> Config:
    """在入口 TOML 尚未落盘时，结合目标 Vault 主库中已有动态设置构造带基线的 Config。"""
    entry = resolve_entry(path)
    layout = ConfigFiles(entry)
    defaults = package_defaults()
    effective_runtime = runtime or defaults["runtime"]
    syvrio_paths = SyvrioPaths(vault.expanduser(), runtime_path(effective_runtime), entry)
    with layout.lock:
        try:
            dynamic_overrides = read_all_settings(syvrio_paths)
        except sqlite3.Error as exc:
            raise ConfigError(f"无法读取主库 settings 表：{exc}") from exc
    static_overrides: dict = {"vault": vault.expanduser().as_posix()}
    if runtime:
        static_overrides["runtime"] = runtime
    config = _build(
        static_overrides, dynamic_overrides, defaults, layout, database_path(syvrio_paths)
    )
    config._allow_create = True
    return config


def _apply_changes(local: dict, before: dict, after: dict, defaults: dict) -> None:
    """只更新本次调用编辑过的字段，保留并发写入的其他字段。"""
    for key in before.keys() | after.keys():
        if key in before and key in after and before[key] == after[key]:
            continue
        value = after.get(key)
        if isinstance(value, dict) and isinstance(before.get(key), dict):
            child = local.setdefault(key, {})
            _apply_changes(child, before[key], value, defaults.get(key, {}))
            if not child:
                local.pop(key, None)
        elif key not in after or value == defaults.get(key):
            local.pop(key, None)
        else:
            local[key] = value


def _save_dynamic_settings(
    entry: Path,
    syvrio_paths: SyvrioPaths,
    before: dict,
    after: dict,
    defaults: dict,
    *,
    keys: Iterable[str] | None = None,
) -> None:
    target_keys = tuple(DYNAMIC_KEYS if keys is None else keys)
    if not target_keys:
        return
    with ConfigFiles(entry).lock:
        try:
            existing = {
                k: v for k, v in read_all_settings(syvrio_paths).items() if k in DYNAMIC_KEYS
            }
        except sqlite3.Error as exc:
            raise ConfigWriteError(f"无法读取主库 settings 表：{exc}") from exc
        updates: dict[str, dict] = {}
        deletes: list[str] = []
        for section in target_keys:
            if before.get(section) == after.get(section):
                continue
            if section == "search_routing":
                routing_data = after["search_routing"]
                _check_search_routing(
                    SearchRouting(
                        routing_data["enabled"],
                        list(routing_data["providers"]),
                        list(routing_data["fetch_providers"]),
                    )
                )
                if routing_data == defaults["search_routing"]:
                    deletes.append(section)
                else:
                    updates[section] = deepcopy(routing_data)
                continue
            stored = deepcopy(existing.get(section, {}))
            if not isinstance(stored, dict):
                stored = {}
            _apply_changes(
                stored, before.get(section, {}), after.get(section, {}), defaults[section]
            )
            if stored:
                updates[section] = stored
            else:
                deletes.append(section)
        try:
            write_settings(syvrio_paths, updates=updates, deletes=deletes)
        except sqlite3.Error as exc:
            raise ConfigWriteError(f"无法将动态设置写入主库 settings 表：{exc}") from exc


def _snapshot_static_files(layout: ConfigFiles) -> dict[Path, bytes | None]:
    return {path: path.read_bytes() if path.exists() else None for path in layout.paths.values()}


def _restore_static_files(snapshot: dict[Path, bytes | None]) -> None:
    for path, content in snapshot.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write(path, content)


def write_config(path: Path, config: Config) -> None:
    entry = resolve_entry(path)
    layout = ConfigFiles(entry)
    defaults = package_defaults()
    current = _settings_data(config)
    syvrio_paths = config.paths(entry)
    db_path = database_path(syvrio_paths)
    with layout.lock:
        local_static = layout.read()
        if config._baseline is None:
            # 无基线（如新构造的 Config）：静态部分相对已有 TOML+默认值求差，
            # 动态部分仅相对内置默认值求差，避免把默认字段误判为“显式清空主库已有设置”。
            before_static = _static_part(
                _settings_data(_build(local_static, {}, defaults, layout, db_path))
            )
            before_dyn = _dynamic_part(_settings_data(_build({}, {}, defaults, layout, db_path)))
            before = {**before_static, **before_dyn}
            _apply_changes(local_static, before_static, _static_part(current), defaults)
            local_static["vault"] = config.vault.as_posix()
        else:
            if not entry.exists() and not config._allow_create:
                raise ConfigError(f"指定的入口配置文件不存在：{entry}")
            before = config._baseline
            _apply_changes(local_static, _static_part(before), _static_part(current), defaults)
            if not entry.exists():
                local_static["vault"] = config.vault.as_posix()
        _build(local_static, _dynamic_part(current), defaults, layout, db_path)
        routing_data = current["search_routing"]
        if before.get("search_routing") != routing_data:
            _check_search_routing(
                SearchRouting(
                    routing_data["enabled"],
                    list(routing_data["providers"]),
                    list(routing_data["fetch_providers"]),
                )
            )
        static_snapshot = _snapshot_static_files(layout)
        layout.write(local_static, initialize=not entry.exists())
        try:
            _save_dynamic_settings(
                entry, syvrio_paths, _dynamic_part(before), _dynamic_part(current), defaults
            )
        except Exception as exc:
            try:
                _restore_static_files(static_snapshot)
            except OSError as rollback_exc:
                raise ConfigError(
                    f"静态配置已写入但主库动态设置保存失败（{exc}），且回滚静态配置失败（{rollback_exc}）。"
                ) from exc
            raise
        if config._baseline is None:
            # 保留未在本轮修改的主库现有设置到新基线。
            try:
                latest_dyn = {
                    k: v for k, v in read_all_settings(syvrio_paths).items() if k in DYNAMIC_KEYS
                }
            except sqlite3.Error as exc:
                raise ConfigError(f"无法读取主库 settings 表：{exc}") from exc
            config._baseline = _settings_data(
                _build(local_static, latest_dyn, defaults, layout, db_path)
            )
        else:
            config._baseline = current
        config._allow_create = False


def update_config(
    path: Path | None,
    config: Config,
    *,
    llm: LLMConfig | None = None,
    context_window: int | None = None,
    web_share: WebShareConfig | None = None,
) -> None:
    """将动态设置（模型、上下文预算、分享配置）写入主库 settings 表并原位发布，不改写 TOML 文件。

    path 为 None 时仅在内存中发布（供无持久化路径的单元测试使用）。
    """
    # 同一实例按保存顺序发布，防止较早的快照恢复已更新的设置或基线。
    with config._update_lock:
        pending = replace(
            config,
            llm=config.llm if llm is None else llm,
            chat=config.chat
            if context_window is None
            else replace(config.chat, context_window=context_window),
            web_share=config.web_share if web_share is None else web_share,
        )
        changed_keys: list[str] = []
        if llm is not None:
            changed_keys.append("llm")
        if context_window is not None:
            changed_keys.append("chat")
        if web_share is not None:
            changed_keys.append("web_share")
        after = _settings_data(pending)
        if changed_keys:
            _validate_config({key: after[key] for key in changed_keys})
        if path is not None and changed_keys:
            entry = resolve_entry(path)
            defaults = package_defaults()
            syvrio_paths = pending.paths(entry)
            layout = ConfigFiles(entry)
            with layout.lock:
                if config._baseline is None:
                    try:
                        existing_dyn = {
                            k: v
                            for k, v in read_all_settings(syvrio_paths).items()
                            if k in DYNAMIC_KEYS
                        }
                    except sqlite3.Error as exc:
                        raise ConfigWriteError(f"无法读取主库 settings 表：{exc}") from exc
                    base_snapshot = _settings_data(
                        _build(
                            {},
                            existing_dyn,
                            defaults,
                            layout,
                            database_path(syvrio_paths),
                        )
                    )
                    before_dyn = _dynamic_part(base_snapshot)
                else:
                    base_snapshot = config._baseline
                    before_dyn = _dynamic_part(config._baseline)
                _save_dynamic_settings(
                    entry,
                    syvrio_paths,
                    before_dyn,
                    _dynamic_part(after),
                    defaults,
                    keys=changed_keys,
                )
            if config._baseline is None:
                config._baseline = base_snapshot
            for key in changed_keys:
                config._baseline[key] = after[key]
        # 已启动的会话共用 ChatConfig 引用，保存成功后原位发布预算变更。
        config.llm = pending.llm
        config.chat.context_window = pending.chat.context_window
        config.web_share = pending.web_share


def update_search_routing(path: Path | None, config: Config, routing: SearchRouting | None) -> None:
    """保存联网搜索路由到主库 settings 表并原位发布；routing 为 None 时移除覆盖，回到默认路由。

    保存后替换 config.search 与 config.fetch 对象：进行中的回合仍持有开始时的对象，
    新回合读到最新路由。全程不修改 TOML 文件；path 为 None 时仅在内存中发布。
    """
    with config._update_lock:
        if routing is None:
            routing = default_routing()
            if path is not None:
                entry = resolve_entry(path)
                with ConfigFiles(entry).lock:
                    clear_search_routing(config.paths(entry))
        else:
            _check_search_routing(routing)
            if path is not None:
                entry = resolve_entry(path)
                with ConfigFiles(entry).lock:
                    write_search_routing(config.paths(entry), routing)
        pending = replace(
            config,
            search=replace(
                config.search,
                enabled=routing.enabled,
                providers=list(routing.search_providers),
            ),
            fetch=replace(config.fetch, providers=list(routing.fetch_providers)),
        )
        if path is not None and config._baseline is not None:
            config._baseline["search_routing"] = _settings_data(pending)["search_routing"]
        config.search = pending.search
        config.fetch = pending.fetch


def write_example_config(path: Path, vault: Path) -> None:
    write_config(path, Config(vault=vault))


def resolve_config_path(config_path: Path | str | None) -> Path:
    if config_path is not None:
        return resolve_entry(config_path)
    return default_config_path()
