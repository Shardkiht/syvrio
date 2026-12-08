"""常驻记忆任务使用的结构化模型调用。"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date
from threading import Lock

from pydantic import BaseModel

from syvrio.backend.modules.memory.models import (
    Assessment,
    ProfileSummaryResponse,
    ReflectionResponse,
    Shortlist,
    Title,
)

from ....infra.config import Config
from ....infra.llm.catalog import (
    cached_reasoning_levels,
    effective_context_window,
    limit_output_tokens,
    model_metadata,
    provider_reasoning_levels,
    supported_params,
)
from ....infra.llm.client import complete
from ....infra.security.secrets import contains_secret
from ....shared.errors import SyvrioError
from ....shared.tokens import estimate_tokens
from ..service.temporal import resolve_relative

MAX_DREAM_OUTPUT_TOKENS = 16_000
MESSAGE_OVERHEAD = 64
TITLE_CONTEXT_WINDOW = 8_192

_PACING_LOCK = Lock()
_LAST_CALL_AT = 0.0


def _pace_background_request(interval: float) -> None:
    """后台任务共享最小请求间隔，避免连续批次触发供应商 RPM/TPM 限流。"""
    global _LAST_CALL_AT
    if interval <= 0:
        return
    with _PACING_LOCK:
        now = time.monotonic()
        wait = _LAST_CALL_AT + interval - now
        if _LAST_CALL_AT > 0 and wait > 0:
            time.sleep(wait)
            now = time.monotonic()
        _LAST_CALL_AT = now


def encode_payload(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class _RequestBudget:
    window: int
    output: int
    minimum_output: int

    @classmethod
    def for_task(cls, settings: Config, schema: type[BaseModel]) -> _RequestBudget:
        if schema in (ProfileSummaryResponse, ReflectionResponse):
            task_window = settings.dream.context_window
        elif schema in (Assessment, Shortlist):
            task_window = settings.maintenance.context_window
        elif schema is Title:
            task_window = min(TITLE_CONTEXT_WINDOW, settings.maintenance.context_window)
        else:
            task_window = settings.distillation.context_window
        window = effective_context_window(settings.llm, task_window)
        output = (
            4000
            if schema in (ProfileSummaryResponse, ReflectionResponse) or settings.llm.is_spark
            else 1800
        )
        return cls(window, output, 2048 if settings.llm.is_spark else 256)

    def available_output(self, prompt: str, content: str) -> int:
        return self.window - estimate_tokens(prompt + content) - MESSAGE_OVERHEAD

    @property
    def reserved_output(self) -> int:
        return max(self.minimum_output, min(self.output, self.window // 4))

    def fits(self, prompt: str, payload: dict) -> bool:
        return self.available_output(prompt, encode_payload(payload)) >= self.reserved_output


def fitting_parts(text: str, fits: Callable[[str], bool]) -> Iterator[str]:
    """按完整请求的预算切分原文，优先在行末断开，每个字符都进入一个片段。"""
    start = 0
    while start < len(text):
        # 指数扩展探测范围，避免每个请求都重新编码整份剩余资料。
        low = 0
        high = min(2048, len(text) - start)
        while fits(text[start : start + high]):
            low = high
            if start + high == len(text):
                yield text[start:]
                return
            high = min(high * 2, len(text) - start)
        while low + 1 < high:
            middle = (low + high) // 2
            if fits(text[start : start + middle]):
                low = middle
            else:
                high = middle
        if not low:
            raise ValueError("Model context is too small for the background prompt and metadata.")
        end = start + low
        newline = text.rfind("\n", start, end)
        if newline >= start and fits(text[start : newline + 1]):
            end = newline + 1
        yield text[start:end]
        start = end


def dream_output_ceiling(config) -> int:
    metadata = model_metadata(config.litellm_model())
    return limit_output_tokens(metadata, MAX_DREAM_OUTPUT_TOKENS)


FAST_REASONING_LEVELS = ("none", "disabled", "minimal", "low")


def fast_reasoning_effort(config) -> str:
    """后台短任务不需要思考：已知档位时取最省的，未知时按参数支持情况决定。"""
    if config.is_spark:
        # 星火由 spark_thinking 控制思考，reasoning_effort 会被适配层丢弃。
        return ""
    levels = cached_reasoning_levels(config)
    if levels is not None:
        return next((level for level in FAST_REASONING_LEVELS if level in levels), "")
    return "none" if "reasoning_effort" in supported_params(config.litellm_model()) else ""


class DreamOutputTruncated(SyvrioError):
    def __init__(self, used_limit: int, next_limit: int):
        super().__init__("The model reached its output limit before finishing this Dream batch.")
        self.used_limit = used_limit
        self.next_limit = next_limit


def source_calendar(source: dict, text: str) -> dict:
    local = source.get("original_local_date")
    if not local:
        return {}
    day = date.fromisoformat(local)
    terms = (
        "前天",
        "昨天",
        "今天",
        "现在",
        "明天",
        "后天",
        "去年",
        "今年",
        "明年",
        "上个月",
        "这个月",
        "本月",
        "下个月",
    )
    return {
        "original_local_date": local,
        "relative_dates": {
            term: value for term in terms if term in text and (value := resolve_relative(term, day))
        },
    }


def ask(
    settings: Config,
    prompt: str,
    payload: dict,
    schema: type[BaseModel],
    *,
    output_limit: int | None = None,
    api_key: str | None = None,
    fast: bool = False,
):
    config = replace(settings.llm, num_retries=0)
    if fast:
        # 适配层分别用 reasoning_effort 与 spark_thinking 控制两类思考。
        config.reasoning_effort = fast_reasoning_effort(config)
        config.spark_thinking = "disabled"
    content = encode_payload(payload)
    limits = _RequestBudget.for_task(settings, schema)
    dream = schema in (ProfileSummaryResponse, ReflectionResponse)
    available = limits.available_output(prompt, content)
    if dream:
        available = min(available, dream_output_ceiling(config))
        if (
            output_limit
            and not config.is_spark
            and config.reasoning_effort
            not in {
                "low",
                "minimal",
                "none",
                "disabled",
            }
        ):
            if "low" in (provider_reasoning_levels(config) or ()):
                config.reasoning_effort = "low"
    budget = min(output_limit or limits.output, available)
    if budget < limits.minimum_output:
        raise ValueError("Background task exceeds the model context window.")
    _pace_background_request(settings.background.min_request_interval)
    response = complete(
        config,
        [{"role": "system", "content": prompt}, {"role": "user", "content": content}],
        response_format={"type": "json_object"},
        max_tokens=budget,
        api_key=api_key,
    )
    choice = response.choices[0]
    if dream and getattr(choice, "finish_reason", None) == "length":
        # 模型可能在生成 JSON 前就将输出额度全部用于思考。
        raise DreamOutputTruncated(budget, min(budget * 4, available))
    text = (choice.message.content or "").strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2].removesuffix("```").strip()
    if contains_secret(text):
        raise ValueError("Background response contains credentials.")
    return schema.model_validate_json(text)
