"""搜索模块门面：对外只暴露此处注册的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "warm_search_daemon": ".service.daemon",
    "supports_fetch": ".service.fetch_router",
    "run_tool_search": ".service.tool_request",
    "normalize_base_url": ".service.providers.searxng",
    "SEARCH_STRATEGY_DESCRIPTION": ".service.tool_request",
    "SEARCH_QUOTA_GUIDANCE": ".service.tool_request",
    "SEARCH_PROVIDERS_DESCRIPTION": ".service.tool_request",
    "SEARCH_ENGINE_DESCRIPTION": ".service.tool_request",
    "SEARCH_DESCRIPTION": ".service.tool_request",
    "PROVIDERS": ".service.fetch_router",
    "ProviderPauses": ".service.pauses",
    "SEARCH_CONTEXT_DESCRIPTION": ".service.tool_request",
    "CachedSearch": ".models",
    "FetchProvider": ".protocols",
    "FetchQuery": ".models",
    "FetchResult": ".models",
    "FetchRouter": ".service.fetch_router",
    "OpenWebSearchProvider": ".service.providers.open_websearch",
    "ProviderError": ".models",
    "ProviderErrorKind": ".models",
    "ProviderPause": ".models",
    "ProviderSpec": ".models",
    "SEARCH_ENGINES": ".service.providers.open_websearch",
    "SearchAttempt": ".models",
    "SearchFailure": ".models",
    "SearchOutcome": ".models",
    "SearchProvider": ".protocols",
    "SearchQuery": ".models",
    "SearchResult": ".models",
    "SearchRouter": ".service.router",
    "build_fetch_router": ".service.fetch_router",
    "build_search_router": ".service.router",
    "normalize_search_engines": ".service.base",
    "normalize_search_providers": ".service.base",
    "provider_selection_guidance": ".service.providers.catalog",
    "register_search_routes": ".api",
}
__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
