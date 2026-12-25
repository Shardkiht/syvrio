"""通用后台结构化 LLM 调用引擎：请求节流、预算切分、截断检测、JSON 校验修复与可选工具调用。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from threading import Lock
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from syvrio.backend.infra.base.errors import SyvrioError
from syvrio.backend.infra.base.tokens import estimate_tokens

from ..config import Config
from ..security.secrets import contains_secret
from .catalog import effective_context_window, provider_reasoning_levels
from .client import complete

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)

MESSAGE_OVERHEAD = 64
_INPUT_RESERVE_OUTPUT = 4_000
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
FAST_REASONING_LEVELS = ("none", "disabled", "minimal", "low")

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
class RequestBudget:
    window: int
    reserve: int
    minimum_output: int = 256

    @classmethod
    def for_window(
        cls,
        settings: Config,
        task_window: int,
        *,
        window_fn: Callable[[object, int], int] | None = None,
    ) -> RequestBudget:
        window = (window_fn or effective_context_window)(settings.llm, task_window)
        reserve = max(256, min(_INPUT_RESERVE_OUTPUT, window // 4))
        return cls(window, reserve)

    def available_output(self, prompt: str, content: str) -> int:
        return self.window - estimate_tokens(prompt + content) - MESSAGE_OVERHEAD

    @property
    def reserved_output(self) -> int:
        return self.reserve

    def fits(self, prompt: str, payload: dict) -> bool:
        return self.available_output(prompt, encode_payload(payload)) >= self.reserved_output


def fitting_parts(text: str, fits: Callable[[str], bool]) -> Iterator[str]:
    """按完整请求的预算切分原文，优先在行末断开，每个字符都进入一个片段。"""
    start = 0
    while start < len(text):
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


def fast_reasoning_effort(config, *, api_key: str | None = None) -> str:
    """标题等短任务在厂商明确声明可用低档位时降/关思考，未知时不猜档位。"""
    if config.is_spark:
        # 星火由 spark_thinking 控制思考，reasoning_effort 会被适配层丢弃。
        return ""
    levels = provider_reasoning_levels(config, api_key=api_key)
    if levels is not None:
        return next((level for level in FAST_REASONING_LEVELS if level in levels), "")
    return ""


class BackgroundOutputTruncated(SyvrioError):
    """后台模型在生成完整 JSON 前达到输出上限或返回空正文。"""


class DreamOutputTruncated(BackgroundOutputTruncated):
    def __init__(self, detail: str = ""):
        message = "The model reached its output limit before finishing this Dream batch."
        if detail:
            message = f"{message} ({detail})"
        super().__init__(message)


def _usage_detail(choice, response) -> str:
    parts = []
    finish_reason = getattr(choice, "finish_reason", None)
    if finish_reason:
        parts.append(f"finish_reason={finish_reason}")
    usage = getattr(response, "usage", None)
    if usage is not None:
        completion = (
            usage.get("completion_tokens")
            if isinstance(usage, dict)
            else getattr(usage, "completion_tokens", None)
        )
        if completion is not None:
            parts.append(f"completion_tokens={completion}")
        details = (
            usage.get("completion_tokens_details")
            if isinstance(usage, dict)
            else getattr(usage, "completion_tokens_details", None)
        )
        if details is not None:
            reasoning = (
                details.get("reasoning_tokens")
                if isinstance(details, dict)
                else getattr(details, "reasoning_tokens", None)
            )
            if reasoning is not None:
                parts.append(f"reasoning_tokens={reasoning}")
    return ", ".join(parts)


def _extract_json_object(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return ""
    fenced = [block for m in _FENCED_JSON_RE.finditer(stripped) if (block := m.group(1).strip())]
    candidates = [*fenced, stripped]
    decoder = json.JSONDecoder()
    for candidate in candidates:
        pos = 0
        while (start := candidate.find("{", pos)) != -1:
            try:
                value, end = decoder.raw_decode(candidate, start)
            except json.JSONDecodeError:
                pos = start + 1
                continue
            if isinstance(value, dict):
                return candidate[start:end]
            pos = end
    return fenced[0] if fenced else stripped


def _validation_error_summary(exc: ValidationError) -> str:
    items = []
    for err in exc.errors()[:5]:
        loc = ".".join(str(part) for part in err.get("loc", ()))
        msg = str(err.get("msg", ""))
        items.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(items)[:600]


def _is_reasoning_effort_error(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) not in {None, 400, 422}:
        return False
    message = str(exc).lower()
    return "reasoning_effort" in message or (
        "reasoning" in message
        and any(
            token in message for token in ("invalid", "unsupported", "must be", "allowed", "accept")
        )
    )


def _extract_usage_tokens(response) -> tuple[int, int]:
    usage = (
        response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
    )
    if usage is None:
        return 0, 0
    if isinstance(usage, dict):
        prompt = usage.get("prompt_tokens", 0)
        completion = usage.get("completion_tokens", 0)
    else:
        prompt = getattr(usage, "prompt_tokens", 0)
        completion = getattr(usage, "completion_tokens", 0)
    return max(0, int(prompt or 0)), max(0, int(completion or 0))


def _call_complete(
    settings: Config,
    config,
    messages: list[dict],
    api_key: str | None,
    *,
    fast: bool,
    tools: list[dict] | None = None,
    json_mode: bool = True,
    complete_fn: Callable[..., object] | None = None,
    on_usage: Callable[[int, int], None] | None = None,
):
    call = complete_fn or complete
    kwargs: dict = {"api_key": api_key}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    if tools:
        kwargs["tools"] = tools
    _pace_background_request(settings.background.min_request_interval)
    try:
        response = call(config, messages, **kwargs)
    except Exception as exc:
        if fast and config.reasoning_effort and _is_reasoning_effort_error(exc):
            # 某些端点不接受推断出的低思考档位时，去掉该参数重试一次。
            config.reasoning_effort = ""
            _pace_background_request(settings.background.min_request_interval)
            response = call(config, messages, **kwargs)
        else:
            raise
    if on_usage is not None:
        on_usage(*_extract_usage_tokens(response))
    return response


def _read_choice_text(response, *, dream: bool) -> str:
    choice = response.choices[0]
    if getattr(choice, "finish_reason", None) == "length":
        detail = _usage_detail(choice, response)
        if dream:
            raise DreamOutputTruncated(detail)
        suffix = f" ({detail})" if detail else ""
        raise BackgroundOutputTruncated(
            f"The model reached its output limit before finishing the response.{suffix}"
        )
    message = getattr(choice, "message", None)
    text = (getattr(message, "content", None) or "").strip()
    if contains_secret(text):
        raise ValueError("Background response contains credentials.")
    return text


def _extract_tool_calls(response) -> list[dict]:
    choice = response.choices[0]
    message = getattr(choice, "message", None)
    raw_calls = getattr(message, "tool_calls", None) or []
    calls: list[dict] = []
    for index, call in enumerate(raw_calls):
        if isinstance(call, dict):
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            arguments = fn.get("arguments") or "{}"
            call_id = str(call.get("id") or f"call_{index}")
        else:
            fn = getattr(call, "function", None)
            name = str(getattr(fn, "name", "") or "")
            arguments = getattr(fn, "arguments", None) or "{}"
            call_id = str(getattr(call, "id", "") or f"call_{index}")
        if name:
            calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": arguments
                        if isinstance(arguments, str)
                        else json.dumps(arguments, ensure_ascii=False),
                    },
                }
            )
    return calls


def ask_structured(
    settings: Config,
    prompt: str,
    payload: dict,
    schema: type[_SchemaT],
    *,
    task_window: int,
    api_key: str | None = None,
    fast: bool = False,
    dream: bool = False,
    tools: list[dict] | None = None,
    tool_executor: Callable[[str, dict], str] | None = None,
    max_tool_rounds: int = 3,
    complete_fn: Callable[..., object] | None = None,
    window_fn: Callable[[object, int], int] | None = None,
    on_usage: Callable[[int, int], None] | None = None,
) -> _SchemaT:
    """执行后台结构化 JSON 调用；可选支持有限轮次的只读工具核实。"""
    config = replace(settings.llm, num_retries=0)
    if fast:
        # 仅标题等短任务按厂商声明降/关思考，其余后台任务保持默认思考强度。
        config.reasoning_effort = fast_reasoning_effort(config, api_key=api_key)
        config.spark_thinking = "disabled"
    content = encode_payload(payload)
    limits = RequestBudget.for_window(settings, task_window, window_fn=window_fn)
    if limits.available_output(prompt, content) < limits.minimum_output:
        raise ValueError("Background task exceeds the model context window.")

    messages: list[dict] = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": content},
    ]

    active_tools = list(tools) if (tools and tool_executor and max_tool_rounds > 0) else None
    if active_tools:
        # 带工具模式先允许多轮只读核实；模型不再发起工具调用时直接读取其最终回复，
        # 或在达到轮次上限后切回纯 JSON 模式收尾。
        response = None
        for _ in range(max_tool_rounds):
            response = _call_complete(
                settings,
                config,
                messages,
                api_key,
                fast=fast,
                tools=active_tools,
                json_mode=False,
                complete_fn=complete_fn,
                on_usage=on_usage,
            )
            calls = _extract_tool_calls(response)
            if not calls:
                break
            assistant_text = (getattr(response.choices[0].message, "content", None) or "").strip()
            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_text or None,
                    "tool_calls": calls,
                }
            )
            for call in calls:
                name = call["function"]["name"]
                raw_args = call["function"]["arguments"]
                try:
                    parsed = json.loads(raw_args) if raw_args else {}
                    if not isinstance(parsed, dict):
                        parsed = {}
                except json.JSONDecodeError:
                    parsed = {}
                try:
                    result_text = tool_executor(name, parsed)
                except Exception as exc:  # noqa: BLE001
                    result_text = json.dumps(
                        {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                        ensure_ascii=False,
                    )
                if contains_secret(result_text):
                    result_text = json.dumps(
                        {"ok": False, "error": "Tool output redacted."}, ensure_ascii=False
                    )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": name,
                        "content": result_text,
                    }
                )
        else:
            # 达到最大工具轮次，要求模型基于已核实的证据输出最终 JSON。
            messages.append(
                {
                    "role": "user",
                    "content": "核实轮次已达上限，请直接基于已有证据输出最终合法 JSON 对象。",
                }
            )
            response = _call_complete(
                settings,
                config,
                messages,
                api_key,
                fast=fast,
                json_mode=True,
                complete_fn=complete_fn,
                on_usage=on_usage,
            )
        assert response is not None
    else:
        response = _call_complete(
            settings,
            config,
            messages,
            api_key,
            fast=fast,
            complete_fn=complete_fn,
            on_usage=on_usage,
        )

    text = _read_choice_text(response, dream=dream)
    if not text:
        response = _call_complete(
            settings,
            config,
            messages,
            api_key,
            fast=fast,
            complete_fn=complete_fn,
            on_usage=on_usage,
        )
        text = _read_choice_text(response, dream=dream)
        if not text:
            detail = _usage_detail(response.choices[0], response)
            suffix = f" ({detail})" if detail else ""
            raise BackgroundOutputTruncated(f"The model returned an empty response.{suffix}")
    try:
        return schema.model_validate_json(_extract_json_object(text))
    except ValidationError as exc:
        instruction = (
            "你的上一次回复未通过 JSON 结构校验，请只输出修正后的合法 JSON 对象，不要包含额外说明。\n"
            f"校验错误：{_validation_error_summary(exc)}"
        )
        if limits.available_output(prompt, content + text + instruction) >= limits.minimum_output:
            repair_messages = [
                *messages,
                {"role": "assistant", "content": text},
                {"role": "user", "content": instruction},
            ]
        else:
            repair_messages = [
                {"role": "system", "content": prompt},
                {"role": "user", "content": f"{content}\n\n{instruction}"},
            ]
        repaired_response = _call_complete(
            settings,
            config,
            repair_messages,
            api_key,
            fast=fast,
            complete_fn=complete_fn,
            on_usage=on_usage,
        )
        repaired_text = _read_choice_text(repaired_response, dream=dream)
        if not repaired_text:
            detail = _usage_detail(repaired_response.choices[0], repaired_response)
            suffix = f" ({detail})" if detail else ""
            raise BackgroundOutputTruncated(
                f"The model returned an empty response.{suffix}"
            ) from exc
        return schema.model_validate_json(_extract_json_object(repaired_text))
