"""模型元数据、厂商目录发现与缓存，以及思考档位能力解析。"""

from __future__ import annotations

import hashlib
import os
import re
import time
from functools import lru_cache
from threading import Lock

from syvrio.backend.domain.model.llm import CatalogModel, ModelType

from ..config import SPARK_THINKING_MODES, LLMConfig
from .stream import _field

_CHAT_TYPES = {"chat", "multimodal", "unknown"}

ModelCatalog = dict[str, CatalogModel]
_MODEL_CACHE: dict[tuple[str, str, bytes], tuple[float, ModelCatalog]] = {}
_MODEL_FETCH_LOCKS: dict[tuple[str, str, bytes], Lock] = {}
_MODEL_LOCK = Lock()

_CHAT_MODEL_MODES = {"chat", "chat_completion", "chat_completions", "completion", "responses"}
_MODEL_MODES: dict[ModelType, set[str]] = {
    "multimodal": {"multimodal", "multi_modal", "multimodal_chat", "vision_language", "omni"},
    "embedding": {"embedding", "embeddings", "text_embedding"},
    "rerank": {"rerank", "reranker"},
    "audio": {
        "audio_speech",
        "audio_transcription",
        "text_to_speech",
        "speech_to_text",
        "tts",
        "stt",
        "asr",
    },
    "visual": {"image_generation", "image_edit", "video_generation"},
    "other": {"moderation", "guardrail", "vector_store", "evaluation", "search", "ocr"},
}


def _litellm():
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("LITELLM_LOG", "ERROR")
    import litellm

    litellm.suppress_debug_info = True
    litellm.telemetry = False
    return litellm


@lru_cache(maxsize=128)
def model_metadata(model: str) -> dict:
    """读取 LiteLLM 本地模型元数据；未知模型返回空字典。"""
    litellm = _litellm()
    try:
        return dict(litellm.get_model_info(model))
    except Exception:
        return {}


def effective_context_window(llm: LLMConfig, configured: int) -> int:
    """按模型声明的输入容量约束配置的上下文预算。"""
    try:
        maximum = int(model_metadata(llm.litellm_model()).get("max_input_tokens") or 0)
    except (ValueError, TypeError):
        maximum = 0
    return min(configured, maximum) if maximum > 0 else configured


def limit_output_tokens(metadata: dict, requested: int) -> int:
    """按模型声明的生成上限约束本次请求，兼容旧元数据的 max_tokens 字段。"""
    for key in ("max_output_tokens", "max_tokens"):
        try:
            limit = int(metadata.get(key))
        except (TypeError, ValueError):
            continue
        if limit > 0:
            return min(limit, requested)
    return requested


@lru_cache(maxsize=128)
def supported_params(model: str) -> tuple[str, ...]:
    """读取 LiteLLM 认为该模型支持的 OpenAI 参数。"""
    if model.startswith("openai/spark-"):
        return ("tools", "tool_choice", "stream", "max_tokens", "max_completion_tokens")
    # 自定义 OpenAI 兼容端点统一用 openai/ 前缀；LiteLLM 对未知 id 会回退成
    # 通用 OpenAI 参数表，不能据此判断供应商真的支持 reasoning_effort 等能力。
    if model.startswith("openai/") and "/" in model[len("openai/") :]:
        return ()
    litellm = _litellm()
    try:
        return tuple(litellm.get_supported_openai_params(model=model) or ())
    except Exception:
        return ()


def warm_model_metadata(model: str) -> None:
    """预热 LiteLLM 导入与当前模型元数据；纯本地读取，不访问网络或凭据。"""
    try:
        model_metadata(model)
        supported_params(model)
    except Exception:
        # 预热只影响首次打开速度，失败留到实际使用时再报错。
        pass


def fetch_provider_models(
    config: LLMConfig,
    timeout: float = 5.0,
    ttl: float = 12 * 3600,
    refresh: bool = False,
    *,
    api_key: str | None = None,
    include_all: bool = False,
    model_type: ModelType | None = None,
) -> list[str]:
    """向 OpenAI 兼容端点请求真实模型列表；带进程内 12 小时 TTL 缓存。"""
    catalog = _provider_catalog(config, timeout, ttl, refresh, api_key)
    if model_type is not None:
        return [model for model, info in catalog.items() if info.model_type == model_type]
    return [
        model for model, info in catalog.items() if include_all or info.model_type in _CHAT_TYPES
    ]


def provider_reasoning_levels(
    config: LLMConfig, *, api_key: str | None = None
) -> tuple[str, ...] | None:
    """返回当前模型声明的可选档位，未提供列表时返回 None。"""
    entry = _provider_catalog(config, timeout=3.0, api_key=api_key).get(config.model)
    levels = entry.levels if entry else None
    if (
        levels is None
        and config.uses_qianwen_api
        and config.model.removeprefix("openai/") == "glm-5.3"
    ):
        return ("low", "high", "max")
    return levels


def cached_reasoning_levels(
    config: LLMConfig, *, api_key: str | None = None
) -> tuple[str, ...] | None:
    """只在已有目录缓存时返回档位，绝不发起网络请求。"""
    if api_key is None:
        api_key = config.api_key()
    cached = _MODEL_CACHE.get(_model_cache_key(config, api_key))
    if not cached or not cached[1]:
        return None
    entry = cached[1].get(config.model)
    return entry.levels if entry else None


def reasoning_values(config: LLMConfig, *, api_key: str | None = None) -> tuple[str, ...]:
    """各入口共用厂商声明、协议预设和展示顺序。"""
    levels = provider_reasoning_levels(config, api_key=api_key)
    if config.is_spark:
        if levels is None:
            return SPARK_THINKING_MODES
        return tuple(value for value in SPARK_THINKING_MODES if value in levels)
    if levels is None:
        return (
            ("", "low", "medium", "high")
            if "reasoning_effort" in supported_params(config.litellm_model())
            else ()
        )
    if not levels:
        return ()
    order = (
        "auto",
        "",
        "none",
        "disabled",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "ultra",
        "enabled",
    )
    values = ("", *(level for level in levels if level != "default"))
    return tuple(
        sorted(values, key=lambda value: order.index(value) if value in order else len(order))
    )


def _provider_catalog(
    config: LLMConfig,
    timeout: float,
    ttl: float = 12 * 3600,
    refresh: bool = False,
    api_key: str | None = None,
) -> ModelCatalog:
    if api_key is None:
        api_key = config.api_key()
    key = _model_cache_key(config, api_key)
    with _MODEL_LOCK:
        if key not in _MODEL_FETCH_LOCKS:
            _MODEL_FETCH_LOCKS[key] = Lock()
        fetch_lock = _MODEL_FETCH_LOCKS[key]
    with fetch_lock:
        cached = _MODEL_CACHE.get(key)
        if cached and not refresh and time.monotonic() - cached[0] < (ttl if cached[1] else 30):
            return cached[1]
        catalog = _fetch_provider_models_uncached(config, timeout, api_key)
        _MODEL_CACHE[key] = (time.monotonic(), catalog)
        return catalog


def _model_cache_key(config: LLMConfig, api_key: str | None) -> tuple[str, str, bytes]:
    return config.provider, config.base_url, hashlib.sha256((api_key or "").encode()).digest()


def cached_provider_models(
    config: LLMConfig, *, api_key: str | None = None, include_all: bool = False
) -> list[str] | None:
    """返回当前进程里最近一次成功获取的模型列表，不发起网络请求。"""
    if api_key is None:
        api_key = config.api_key()
    cached = _MODEL_CACHE.get(_model_cache_key(config, api_key))
    if not cached or not cached[1]:
        return None
    return [
        model for model, info in cached[1].items() if include_all or info.model_type in _CHAT_TYPES
    ]


def clear_model_cache() -> None:
    _MODEL_CACHE.clear()


def _advertised_levels(model, *, spark: bool) -> tuple[str, ...] | None:
    if spark:
        # 星火通过 thinking.type 控制思考，有别于 reasoning_effort。
        declared = _field(_field(model, "thinking"), "supported_types")
        if not isinstance(declared, list):
            return None
        return tuple(dict.fromkeys(mode for mode in declared if isinstance(mode, str)))
    declared = _field(_field(model, "effort"), "supported_levels")
    if declared is None:
        declared = _field(_field(model, "reasoning"), "supported_efforts")
    if not isinstance(declared, list) or any(
        not isinstance(level, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", level)
        for level in declared
    ):
        return None
    return tuple(dict.fromkeys(declared))


def _catalog_model_type(model) -> ModelType:
    """只用厂商明确声明；对话信息优先，无法区分时保留为未知。"""
    modes = {
        re.sub(r"[- ]+", "_", value.strip().casefold())
        for field_name in ("mode", "type")
        if isinstance(value := _field(model, field_name), str)
    }
    if modes & _MODEL_MODES["multimodal"]:
        return "multimodal"
    if modes & _CHAT_MODEL_MODES:
        return "chat"
    matches = [kind for kind, aliases in _MODEL_MODES.items() if modes & aliases]
    return matches[0] if len(matches) == 1 else "unknown"


def _fetch_provider_models_uncached(
    config: LLMConfig, timeout: float, api_key: str | None
) -> ModelCatalog:
    if not config.base_url or (not api_key and config.requires_api_key()):
        return {}
    try:
        from openai import OpenAI

        with OpenAI(
            api_key=api_key or "local", base_url=config.base_url, timeout=timeout, max_retries=0
        ) as client:
            return {
                model.id: CatalogModel(
                    _advertised_levels(model, spark=config.is_spark),
                    _catalog_model_type(model),
                )
                for model in client.models.list().data
                if isinstance(model.id, str) and model.id.strip()
            }
    except Exception:
        return {}
