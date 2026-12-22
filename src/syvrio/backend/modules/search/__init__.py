"""搜索模块门面：对外只暴露此处注册的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "CLOUD_PROVIDERS": ".service.providers.catalog",
    "FetchProvider": ".protocols",
    "FetchQuery": ".models",
    "FetchResult": ".models",
    "FetchRouter": ".service.fetch_router",
    "OpenWebSearchProvider": ".service.providers.open_websearch",
    "PROVIDERS": ".service.fetch_router",
    "ProviderError": ".models",
    "ProviderErrorKind": ".models",
    "ProviderPause": ".models",
    "ProviderPauses": ".repo.pauses",
    "ProviderUsage": ".repo.usage",
    "ProviderUsageView": ".models",
    "QuotaQueryable": ".protocols",
    "QuotaSnapshot": ".models",
    "QuotaSnapshots": ".service.quota",
    "SEARCH_CONTEXT_DESCRIPTION": ".service.tool_request",
    "SEARCH_DESCRIPTION": ".service.tool_request",
    "SEARCH_ENGINES": ".service.providers.open_websearch",
    "SEARCH_ENGINE_DESCRIPTION": ".service.tool_request",
    "SEARCH_OBJECTIVE_DESCRIPTION": ".service.tool_request",
    "SEARCH_PROVIDERS_DESCRIPTION": ".service.tool_request",
    "SEARCH_QUERY_DESCRIPTION": ".service.tool_request",
    "SEARCH_QUOTA_GUIDANCE": ".service.tool_request",
    "SEARCH_STRATEGY_DESCRIPTION": ".service.tool_request",
    "SearchFailure": ".models",
    "SearchProviderView": ".models",
    "SearchQuery": ".models",
    "SearchResult": ".models",
    "SearchRouter": ".service.router",
    "SearchSettingsError": ".models",
    "SearchSettingsService": ".service.settings",
    "SearchSettingsView": ".models",
    "SettingsUpdate": ".models",
    "build_fetch_router": ".service.fetch_router",
    "build_search_router": ".service.router",
    "fetch_block_reason": ".service.settings",
    "key_check": ".service.settings",
    "missing_setup": ".service.settings",
    "normalize_base_url": ".service.providers.searxng",
    "normalize_search_engines": ".service.base",
    "normalize_search_providers": ".service.base",
    "official_quota_sources": ".service.quota",
    "provider_selection_guidance": ".service.providers.catalog",
    "quota_snapshots": ".service.quota",
    "register_search_routes": ".api",
    "run_tool_search": ".service.tool_request",
    "supports_fetch": ".service.fetch_router",
    "validate_routing": ".service.settings",
    "warm_search_daemon": ".service.daemon",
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
