"""模型流式分片累加、思考回传过滤与响应字段解析。"""

from __future__ import annotations

import hashlib
import json
import time
from urllib.parse import urlsplit

from syvrio.backend.infra.base.errors import SyvrioError
from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall, Usage

from ..config import LLMConfig
from ..observability.latency import mark_model


class ChatModelError(SyvrioError, RuntimeError):
    pass


class GenerationCancelled(ChatModelError):
    """用户主动停止了本次生成，不应重试。"""


def _field(value, name: str, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _reasoning_fields(message) -> tuple[str, dict]:
    text = _field(message, "reasoning_content")
    alias = _field(message, "reasoning")
    metadata = {}
    for key, value in (
        ("reasoning", alias),
        ("reasoning_details", _field(message, "reasoning_details")),
        ("thinking_blocks", _field(message, "thinking_blocks")),
    ):
        if isinstance(value, (list, dict)) and value:
            metadata[key] = value
    return (
        text if isinstance(text, str) and text else alias if isinstance(alias, str) else ""
    ), metadata


def _reasoning_route(config: LLMConfig) -> tuple[str, str]:
    """只有已验证支持相应请求格式的接口才能接收会话思考内容。"""
    provider = config.provider.strip().lower()
    endpoint = (config.base_url or "").rstrip("/")
    url = urlsplit(endpoint)
    if provider == "deepseek" and (
        not endpoint or (url.scheme == "https" and url.hostname == "api.deepseek.com")
    ):
        policy = "history"
    elif config.uses_qianwen_api:
        model = config.model.removeprefix("openai/")
        if model in {"qwen4-max", "qwen3.8-max", "qwen3.8-max-0902"}:
            policy = "history"
        elif model == "glm-5.3":
            # GLM 默认清除之前回合的思考内容，但保留当前工具调用链。
            policy = "turn"
        else:
            return "", ""
    elif (
        provider == "dashscope"
        and url.scheme == "https"
        and url.hostname in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"}
        and config.litellm_model() == "dashscope/deepseek-v4.1-flash-1017"
    ):
        # 对兼容接口仅发送当前活动工具调用链的思考内容。
        policy = "turn"
    else:
        return "", ""
    source = hashlib.sha256(
        f"{provider}\n{endpoint}\n{config.litellm_model()}".encode()
    ).hexdigest()
    return source, policy


def chat_history(config: LLMConfig | None, messages: list[dict]) -> tuple[list[dict], str]:
    """预算估算和实际发送共用同一套模型历史重放规则。"""
    source, policy = _reasoning_route(config) if config else ("", "")
    last_user = max(
        (
            i
            for i, msg in enumerate(messages)
            if msg["role"] == "user" and not msg.get("_tool_wrap_up")
        ),
        default=-1,
    )
    private = {
        "reasoning_content",
        "reasoning_source",
        "reasoning",
        "reasoning_details",
        "thinking_blocks",
        "_tool_wrap_up",
    }
    clean = [{k: v for k, v in msg.items() if k not in private} for msg in messages]
    primary = [
        {**msg, "reasoning_content": original["reasoning_content"]}
        if source
        and msg["role"] == "assistant"
        and original.get("reasoning_source") == source
        and original.get("reasoning_content")
        and (policy == "history" or index > last_user)
        else msg
        for index, (msg, original) in enumerate(zip(clean, messages, strict=True))
    ]
    return primary, source


def _usage(response, litellm) -> Usage:
    usage = _field(response, "usage")
    if usage is None:
        return Usage()
    cost = 0.0
    try:
        cost = float(litellm.completion_cost(completion_response=response) or 0.0)
    except Exception:
        cost = 0.0
    return Usage(
        prompt_tokens=int(_field(usage, "prompt_tokens", 0) or 0),
        completion_tokens=int(_field(usage, "completion_tokens", 0) or 0),
        cost_usd=cost,
    )


def _tool_calls(message) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for index, call in enumerate(_field(message, "tool_calls", None) or []):
        function = _field(call, "function")
        raw_arguments = _field(function, "arguments", "{}")
        if isinstance(raw_arguments, str):
            try:
                arguments = json.loads(raw_arguments or "{}")
            except json.JSONDecodeError as exc:
                raise ChatModelError("Tool call returned malformed JSON arguments.") from exc
        else:
            arguments = raw_arguments
        name = _field(function, "name")
        if not isinstance(arguments, dict) or not name:
            raise ChatModelError("Tool call is missing a name or object arguments.")
        calls.append(
            ToolCall(
                id=_field(call, "id") or f"call-{index}",
                name=name,
                arguments=arguments,
            )
        )
    return calls


class _StreamAccumulator:
    def __init__(self, on_delta, litellm, on_reasoning=None, source: str = "") -> None:
        self.on_delta = on_delta
        self.on_reasoning = on_reasoning
        self.source = source
        self.litellm = litellm
        self.content_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.reasoning_fragments: list[dict] = []
        self.reasoning_started: float | None = None
        self.reasoning_seconds: float | None = None
        self.finish_reason: str | None = None
        self.tool_acc: dict[int, dict] = {}
        self.tool_indices: dict[str, int] = {}
        self.usage = Usage()

    def feed(self, chunk) -> None:
        mark_model("first_chunk")
        chunk_usage = _field(chunk, "usage")
        if chunk_usage is not None:
            try:
                cost = float(self.litellm.completion_cost(completion_response=chunk) or 0.0)
            except Exception:
                cost = 0.0
            self.usage = Usage(
                prompt_tokens=int(_field(chunk_usage, "prompt_tokens", 0) or 0),
                completion_tokens=int(_field(chunk_usage, "completion_tokens", 0) or 0),
                cost_usd=cost,
            )
        choices = _field(chunk, "choices") or []
        if not choices:
            return
        self.finish_reason = _field(choices[0], "finish_reason") or self.finish_reason
        delta = _field(choices[0], "delta")
        if delta is None:
            return
        reasoning, metadata = _reasoning_fields(delta)
        if metadata:
            self.reasoning_fragments.append(metadata)
        if reasoning:
            mark_model("first_reasoning")
            if self.reasoning_started is None:
                self.reasoning_started = time.monotonic()
            self.reasoning_parts.append(reasoning)
            if self.on_reasoning is not None:
                self.on_reasoning(reasoning)
        text = _field(delta, "content") or ""
        tool_calls = _field(delta, "tool_calls") or []
        if text.strip() or tool_calls or _field(choices[0], "finish_reason"):
            self._finish_reasoning()
        if text:
            mark_model("first_text")
            self.content_parts.append(text)
            if self.on_delta is not None:
                self.on_delta(text)
        if tool_calls:
            mark_model("first_tool")
        for tc in tool_calls:
            index = _field(tc, "index")
            tc_id = _field(tc, "id")
            if index is None:
                if tc_id:
                    index = self.tool_indices.get(tc_id)
                    if index is None:
                        index = max(self.tool_acc, default=-1) + 1
                elif len(tool_calls) == 1 and len(self.tool_acc) <= 1:
                    index = next(iter(self.tool_acc), 0)
                else:
                    raise ChatModelError("Streaming tool fragment is missing its index and ID.")
            if type(index) is not int or index < 0:
                raise ChatModelError("Streaming tool call has an invalid index.")
            acc = self.tool_acc.setdefault(index, {"id": "", "name": "", "arguments": ""})
            if tc_id:
                if acc["id"] not in ("", tc_id) or self.tool_indices.get(tc_id, index) != index:
                    raise ChatModelError("Streaming tool call changed its identity.")
                acc["id"] = tc_id
                self.tool_indices[tc_id] = index
            function = _field(tc, "function")
            if function is not None:
                name = _field(function, "name")
                if name:
                    acc["name"] = name
                arguments = _field(function, "arguments")
                if arguments is not None and arguments != "":
                    previous = acc["arguments"]
                    if isinstance(arguments, str) and isinstance(previous, str):
                        acc["arguments"] += arguments
                    elif isinstance(arguments, dict) and previous == "":
                        acc["arguments"] = arguments
                    else:
                        raise ChatModelError("Streaming tool call returned inconsistent arguments.")

    def _finish_reasoning(self) -> None:
        if self.reasoning_started is not None and self.reasoning_seconds is None:
            self.reasoning_seconds = time.monotonic() - self.reasoning_started

    def finish(self) -> AssistantTurn:
        if self.tool_acc and self.finish_reason in {"length", "content_filter"}:
            raise ChatModelError("Model stopped before its tool calls completed.")
        tool_calls: list[ToolCall] = []
        for _, acc in sorted(self.tool_acc.items()):
            raw = acc["arguments"]
            try:
                arguments = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            except json.JSONDecodeError as exc:
                raise ChatModelError(
                    "Streaming tool call returned malformed JSON arguments."
                ) from exc
            if not isinstance(arguments, dict) or not acc["name"]:
                raise ChatModelError("Streaming tool call is missing a name or object arguments.")
            tool_calls.append(
                ToolCall(
                    id=acc["id"] or f"call-{len(tool_calls)}", name=acc["name"], arguments=arguments
                )
            )
        self._finish_reasoning()
        return AssistantTurn(
            content="".join(self.content_parts),
            tool_calls=tool_calls,
            usage=self.usage,
            reasoning_content="".join(self.reasoning_parts),
            reasoning_fragments=self.reasoning_fragments,
            reasoning_source=self.source if self.reasoning_parts else "",
            reasoning_seconds=self.reasoning_seconds,
        )
