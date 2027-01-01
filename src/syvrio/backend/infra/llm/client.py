"""统一的 LiteLLM 对话与向量嵌入客户端。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from threading import Event

from syvrio.backend.infra.llm.models import AssistantTurn

from ..config import LLMConfig
from ..observability.latency import mark_model, track_completion
from . import catalog as _catalog
from .catalog import _litellm
from .stream import (
    ChatModelError,
    GenerationCancelled,
    _field,
    _reasoning_fields,
    _StreamAccumulator,
    _tool_calls,
    _usage,
    chat_history,
    llm_error_message,
)


def request_api_key(config: LLMConfig) -> str:
    key = config.api_key()
    if key:
        return key
    if config.requires_api_key():
        raise ChatModelError(llm_error_message("llm_missing_key"), code="llm_missing_key")
    # 匿名本地模型显式传入占位值，避免 SDK 自动读取进程中的供应商密钥。
    return "local"


def complete(
    config: LLMConfig,
    messages: list[dict],
    *,
    tools: list[dict] | None = None,
    response_format: dict | None = None,
    max_tokens: int | None = None,
    api_key: str | None = None,
):
    """统一的 LiteLLM 调用入口；provider/base_url/retry 都由配置决定。"""
    if api_key is None:
        api_key = request_api_key(config)
    litellm = _litellm()
    kwargs: dict = {
        "model": config.litellm_model(),
        "messages": messages,
        "api_key": api_key,
        "timeout": config.timeout,
        "num_retries": config.num_retries,
    }
    if config.temperature is not None:
        kwargs["temperature"] = config.temperature
    if config.base_url:
        kwargs["api_base"] = config.base_url
    if config.reasoning_effort:
        kwargs["reasoning_effort"] = config.reasoning_effort
    if tools:
        kwargs["tools"] = tools
    if response_format:
        kwargs["response_format"] = response_format
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    _adapt_spark_params(config, kwargs)
    mark_model("request")
    with track_completion():
        return litellm.completion(**kwargs)


def _adapt_spark_params(config: LLMConfig, kwargs: dict) -> None:
    if not config.is_spark:
        return
    # MaaS 固定采样参数，thinking 不等于 OpenAI reasoning_effort；JSON 由提示词约束。
    for name in ("temperature", "reasoning_effort", "response_format", "stream_options"):
        kwargs.pop(name, None)
    if config.spark_thinking:
        kwargs["extra_body"] = {"thinking": {"type": config.spark_thinking}}
    if "max_tokens" in kwargs:
        kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")


def embed_texts(config: LLMConfig, texts: list[str], batch_size: int = 32) -> list[list[float]]:
    """调用 embedding 接口；返回顺序与输入一致。"""
    if not texts:
        return []
    api_key = request_api_key(config)
    litellm = _litellm()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        kwargs: dict = {
            "model": config.litellm_model(),
            "input": batch,
            "api_key": api_key,
            "timeout": config.timeout,
            "num_retries": config.num_retries,
        }
        if config.base_url:
            kwargs["api_base"] = config.base_url
        response = litellm.embedding(**kwargs)
        items = _field(response, "data") or []
        vectors.extend(
            [float(value) for value in _field(item, "embedding") or []] for item in items
        )
    return vectors


class LiteLLMEmbedder:
    """API 后端 Embedder；满足 retrieval.Embedder 协议，不反向依赖 retrieval。"""

    def __init__(self, config: LLMConfig, batch_size: int = 32, *, query_prefix: str = ""):
        self.config = config
        self.batch_size = batch_size
        self.query_prefix = query_prefix

    @property
    def model_id(self) -> str:
        return self.config.litellm_model()

    @property
    def cache_id(self) -> str:
        # 同名远程模型的向量空间可能不同；不把凭据或地址明文写入缓存。
        identity = (self.config.provider, self.config.base_url, self.model_id)
        return "api:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return embed_texts(self.config, list(texts), batch_size=self.batch_size)

    def embed_query(self, text: str) -> list[float]:
        query = (
            f"{self.query_prefix}{text}"
            if self.query_prefix and not text.startswith(self.query_prefix)
            else text
        )
        return self.embed([query])[0]


class LiteLLMChatModel:
    def __init__(self, config: LLMConfig):
        self.config = config

    def chat(
        self,
        messages: list[dict],
        tools: list[dict],
        on_delta: Callable[[str], None] | None = None,
        cancel: Event | None = None,
        *,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> AssistantTurn:
        litellm = _litellm()
        primary, source = chat_history(self.config, messages)
        if any(isinstance(msg.get("content"), list) for msg in primary):
            info = _catalog.model_metadata(self.config.litellm_model())
            if info.get("supports_vision") is False:
                raise ChatModelError(
                    llm_error_message("llm_unsupported_input"), code="llm_unsupported_input"
                )
        # 千问 Max 在普通追问时也需要之前助手消息中的思考内容。
        if not tools and not self.config.uses_qianwen_api:
            source = ""
        if on_delta is None and on_reasoning is None:
            response = complete(self.config, primary, tools=tools or None)
            choice = response.choices[0]
            message = choice.message
            reasoning, metadata = _reasoning_fields(message)
            calls = _tool_calls(message)
            if calls and _field(choice, "finish_reason") in {"length", "content_filter"}:
                raise ChatModelError(
                    llm_error_message("llm_output_limit"), code="llm_output_limit"
                )
            return AssistantTurn(
                content=_field(message, "content") or "",
                tool_calls=calls,
                usage=_usage(response, litellm),
                reasoning_content=reasoning,
                reasoning_fragments=[metadata] if metadata else [],
                reasoning_source=source if reasoning else "",
            )
        parser = _StreamAccumulator(on_delta, litellm, on_reasoning, source)
        return self._chat_stream(primary, tools or None, parser, litellm, cancel)

    def _chat_stream(self, messages, tools, parser, litellm, cancel) -> AssistantTurn:
        """流式：文本 delta 实时回调，tool_calls 增量累积，结束时返回聚合结果。"""
        kwargs: dict = {
            "model": self.config.litellm_model(),
            "messages": messages,
            "api_key": request_api_key(self.config),
            "timeout": self.config.timeout,
            "num_retries": self.config.num_retries,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.config.temperature is not None:
            kwargs["temperature"] = self.config.temperature
        if self.config.base_url:
            kwargs["api_base"] = self.config.base_url
        if self.config.reasoning_effort:
            kwargs["reasoning_effort"] = self.config.reasoning_effort
        if tools:
            kwargs["tools"] = tools
        _adapt_spark_params(self.config, kwargs)

        if cancel is not None:
            return asyncio.run(self._cancellable_stream(kwargs, parser, litellm, cancel))
        mark_model("request")
        stream = litellm.completion(**kwargs)
        mark_model("stream_open")
        try:
            for chunk in stream:
                parser.feed(chunk)
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()
        return parser.finish()

    async def _cancellable_stream(self, request, parser, litellm, cancel: Event) -> AssistantTurn:
        # 取消异步传输也能打断等待首个词元的过程。
        async def consume() -> AssistantTurn:
            async with AsyncExitStack() as resources:
                kwargs = request
                if (
                    getattr(litellm, "aclient_session", None) is None
                    and self.config.litellm_model().startswith("openai/")
                    and request.get("api_key")
                ):
                    from litellm.llms.openai.common_utils import BaseOpenAILLM
                    from openai import AsyncOpenAI

                    http_client = BaseOpenAILLM.get_async_http_client()
                    resources.push_async_callback(http_client.aclose)
                    client = AsyncOpenAI(
                        api_key=request["api_key"],
                        base_url=request.get("api_base"),
                        timeout=request["timeout"],
                        max_retries=request["num_retries"],
                        http_client=http_client,
                    )
                    kwargs = {**request, "client": client}
                mark_model("request")
                stream = await litellm.acompletion(**kwargs)
                mark_model("stream_open")
                try:
                    async for chunk in stream:
                        if cancel.is_set():
                            raise GenerationCancelled("Stopped by user")
                        parser.feed(chunk)
                    return parser.finish()
                finally:
                    await stream.aclose()

        if cancel.is_set():
            raise GenerationCancelled("Stopped by user")
        task = asyncio.create_task(consume())
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=0.05)
                if cancel.is_set():
                    raise GenerationCancelled("Stopped by user")
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
