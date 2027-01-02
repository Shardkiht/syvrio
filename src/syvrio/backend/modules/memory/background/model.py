"""常驻记忆任务使用的结构化模型调用适配：底层引擎位于 infra.llm.structured。"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date

from pydantic import BaseModel

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.config import Config
from syvrio.backend.infra.llm.catalog import effective_context_window
from syvrio.backend.infra.llm.client import complete
from syvrio.backend.infra.llm.stream import classify_llm_error
from syvrio.backend.infra.llm.structured import (
    FAST_REASONING_LEVELS,
    MESSAGE_OVERHEAD,
    BackgroundOutputTruncated,
    DreamOutputTruncated,
    RequestBudget,
    ask_structured,
    encode_payload,
    fitting_parts,
)
from syvrio.backend.infra.persistence.llm_usage import record_llm_usage
from syvrio.backend.modules.memory.models import (
    Assessment,
    MemoryContext,
    ProfileSummaryResponse,
    ReflectionResponse,
    Result,
    Review,
    Shortlist,
    Title,
)
from syvrio.backend.modules.search import (
    SEARCH_DESCRIPTION,
    SEARCH_PROVIDERS_DESCRIPTION,
    SEARCH_STRATEGY_DESCRIPTION,
    build_search_router,
    provider_selection_guidance,
    run_tool_search,
)

from ..service.temporal import resolve_relative

TITLE_CONTEXT_WINDOW = 8_192
MAX_BACKGROUND_SEARCH_ROUNDS = 2
# 后台记忆任务（蒸馏 / 维护 / Dream）默认暂不挂载联网核实工具；
# 保留完整只读搜索能力，仅在显式传入 allow_search=True 时启用。
_SEARCH_ELIGIBLE_SCHEMAS: tuple[type[BaseModel], ...] = ()
_VERIFICATION_PATHS: ContextVar[SyvrioPaths | None] = ContextVar(
    "syvrio_background_verification_paths", default=None
)


def failure_message(error: BaseException, stage: str) -> str:
    """把后台任务失败归约为脱敏的「阶段 + 解法」文案，原文只进诊断事件。"""
    if (
        isinstance(error, (BackgroundOutputTruncated, DreamOutputTruncated))
        or "truncated" in type(error).__name__.lower()
    ):
        return (
            f"{stage} stopped because the model reached its output limit. "
            "Retry to continue, or reduce the batch size in settings."
        )
    code, _ = classify_llm_error(error)
    if code == "llm_missing_key":
        return (
            f"{stage} needs an API key for the model provider. "
            "Add it in Settings -> Providers and retry."
        )
    if code == "llm_output_limit":
        return (
            f"{stage} stopped because the model reached its output limit. "
            "Retry to continue, or reduce the batch size in settings."
        )
    if code == "llm_unsupported_input":
        return (
            f"{stage} could not run because this model cannot handle the input. "
            "Select a different model and retry."
        )
    if code == "llm_timeout":
        return f"{stage} timed out waiting for the model. Check the provider connection and retry."
    if code == "llm_rate_limit":
        return f"{stage} was rate limited by the model provider. Wait a moment and retry."
    if code == "llm_auth":
        return (
            f"{stage} could not authenticate with the model provider. "
            "Check the API key in Settings -> Providers and retry."
        )
    if code == "llm_context_length":
        return (
            f"{stage} exceeded the model's context limit. "
            "Lower the context window or reduce the batch size in settings."
        )
    if code == "llm_connection":
        return f"{stage} could not reach the model provider. Check the network and retry."
    if code == "llm_bad_request":
        return (
            f"{stage} was rejected by the model provider. "
            "Check the model name and provider settings."
        )
    if isinstance(error, ValueError) or "validation" in type(error).__name__.lower():
        return (
            f"{stage} received an unusable model response. "
            "Retry; if it keeps failing, switch to another model."
        )
    return f"{stage} failed unexpectedly. Check the provider settings and diagnostics, then retry."


__all__ = [
    "BackgroundOutputTruncated",
    "failure_message",
    "DreamOutputTruncated",
    "FAST_REASONING_LEVELS",
    "MAX_BACKGROUND_SEARCH_ROUNDS",
    "MESSAGE_OVERHEAD",
    "TITLE_CONTEXT_WINDOW",
    "_RequestBudget",
    "ask",
    "build_verification_search",
    "encode_payload",
    "fitting_parts",
    "source_calendar",
    "verification_scope",
]


@contextmanager
def verification_scope(paths: SyvrioPaths | None) -> Iterator[None]:
    """为当前后台任务绑定 Vault/Runtime 路径，供按需构造只读搜索路由使用。"""
    token = _VERIFICATION_PATHS.set(paths)
    try:
        yield
    finally:
        _VERIFICATION_PATHS.reset(token)


def build_verification_search(
    settings: Config, paths: SyvrioPaths | None
) -> tuple[list[dict], Callable[[str, dict], str]] | tuple[None, None]:
    """为后台记忆任务按需提供只读 web_search 工具，用于核实时效信息或难辨真伪的外部事实。

    严格只读：绝不向后台结构化模型暴露任何写入工具；搜索未启用或无可用供应商时返回 (None, None)。
    """
    if not settings.search.enabled or not settings.search.providers:
        return None, None
    resolved_paths = paths or _VERIFICATION_PATHS.get() or settings.paths(None)
    router = build_search_router(settings.search, resolved_paths)
    providers = [name for name in router.order if name in router.registry]
    if not providers:
        return None, None

    description = "\n".join(
        (
            "只读公共常识核实工具（默认不调用）：仅在脱离特定个人后仍有明确公开答案的客观常识、公共概念、产品/机构/政策或时效信息不确定时按需使用。",
            "严禁用于检索任何特定个人（含具体人名、用户本人或亲友）的经历、动机、情绪、心理状态、健康、偏好或选择，禁止将私人记忆发往外部搜索。",
            SEARCH_DESCRIPTION,
            f"providers：{SEARCH_PROVIDERS_DESCRIPTION}{provider_selection_guidance(providers)}",
            f"strategy：{SEARCH_STRATEGY_DESCRIPTION}",
        )
    )
    tool_schema = [
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "精炼的纯公共搜索关键词；严禁包含普通人名、个人经历细节或“用户/本人/他/她/我”等个人指代。",
                        },
                        "objective": {
                            "type": "string",
                            "description": "可选，脱离任何个人背景的独立公共问题；无法改写成纯公共问题时不要调用本工具。",
                        },
                        "strategy": {
                            "type": "string",
                            "enum": ["auto", "compare", "strict"],
                            "description": "auto 为常规核实，compare 为跨信源交叉核实，strict 为仅查指定供应商。",
                        },
                        "providers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选，指定优先使用的搜索供应商。",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": min(5, settings.search.max_results),
                            "description": "最多返回的搜索结果条数（后台核实上限 5 条）。",
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
        }
    ]

    def execute(name: str, arguments: dict) -> str:
        if name != "web_search":
            return json.dumps(
                {"ok": False, "error": f"Unknown background tool: {name}"},
                ensure_ascii=False,
            )
        payload = run_tool_search(router, settings.search, arguments)
        return json.dumps(payload, ensure_ascii=False)

    return tool_schema, execute


def _task_window(settings: Config, schema: type[BaseModel]) -> int:
    if schema in (ProfileSummaryResponse, ReflectionResponse):
        return settings.dream.context_window
    if schema in (Assessment, Shortlist):
        return settings.maintenance.context_window
    if schema is Title:
        return min(TITLE_CONTEXT_WINDOW, settings.maintenance.context_window)
    return settings.distillation.context_window


class _RequestBudget(RequestBudget):
    @classmethod
    def for_task(cls, settings: Config, schema: type[BaseModel]) -> RequestBudget:
        return cls.for_window(
            settings, _task_window(settings, schema), window_fn=effective_context_window
        )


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


def _usage_source(schema: type[BaseModel]) -> str:
    if schema in (Result, Review):
        return "distillation"
    if schema in (Assessment, Shortlist):
        return "maintenance"
    if schema in (ProfileSummaryResponse, ReflectionResponse):
        return "dream"
    if schema is Title:
        return "title"
    if schema is MemoryContext:
        return "context_fill"
    return "background"


def ask(
    settings: Config,
    prompt: str,
    payload: dict,
    schema: type[BaseModel],
    *,
    api_key: str | None = None,
    fast: bool = False,
    allow_search: bool | None = None,
    paths: SyvrioPaths | None = None,
):
    use_search = (
        (not fast and schema in _SEARCH_ELIGIBLE_SCHEMAS) if allow_search is None else allow_search
    )
    tools: list[dict] | None = None
    executor: Callable[[str, dict], str] | None = None
    if use_search and not fast:
        tools, executor = build_verification_search(settings, paths)

    resolved_paths = paths or _VERIFICATION_PATHS.get() or settings.paths(None)
    source = _usage_source(schema)

    def _on_usage(prompt_tokens: int, completion_tokens: int) -> None:
        record_llm_usage(
            resolved_paths,
            provider=settings.llm.provider,
            model=settings.llm.model,
            source=source,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    return ask_structured(
        settings,
        prompt,
        payload,
        schema,
        task_window=_task_window(settings, schema),
        api_key=api_key,
        fast=fast,
        dream=schema in (ProfileSummaryResponse, ReflectionResponse),
        tools=tools,
        tool_executor=executor,
        max_tool_rounds=MAX_BACKGROUND_SEARCH_ROUNDS,
        complete_fn=complete,
        window_fn=effective_context_window,
        on_usage=_on_usage,
    )
