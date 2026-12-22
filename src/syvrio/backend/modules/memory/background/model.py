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
from syvrio.backend.modules.memory.models import (
    Assessment,
    ProfileSummaryResponse,
    ReflectionResponse,
    Result,
    Shortlist,
    Title,
)
from syvrio.backend.modules.search import (
    SEARCH_DESCRIPTION,
    SEARCH_OBJECTIVE_DESCRIPTION,
    SEARCH_PROVIDERS_DESCRIPTION,
    SEARCH_QUERY_DESCRIPTION,
    SEARCH_QUOTA_GUIDANCE,
    SEARCH_STRATEGY_DESCRIPTION,
    build_search_router,
    provider_selection_guidance,
    run_tool_search,
)

from ..service.temporal import resolve_relative

TITLE_CONTEXT_WINDOW = 8_192
MAX_BACKGROUND_SEARCH_ROUNDS = 2
_SEARCH_ELIGIBLE_SCHEMAS = (Result, Assessment, ProfileSummaryResponse, ReflectionResponse)
_VERIFICATION_PATHS: ContextVar[SyvrioPaths | None] = ContextVar(
    "syvrio_background_verification_paths", default=None
)

__all__ = [
    "BackgroundOutputTruncated",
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
            "只读联网核实工具：仅在涉及外部时效信息或难以辨别真伪的客观事实时按需调用。",
            SEARCH_DESCRIPTION + SEARCH_QUOTA_GUIDANCE,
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
                            "description": SEARCH_QUERY_DESCRIPTION,
                        },
                        "objective": {
                            "type": "string",
                            "description": SEARCH_OBJECTIVE_DESCRIPTION,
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
                        "max_results": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": settings.search.max_results,
                            "description": "最多返回的搜索结果条数。",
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
    )
