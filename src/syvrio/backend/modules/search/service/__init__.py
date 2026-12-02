from syvrio.backend.modules.search.models import (
    FetchQuery,
    FetchResult,
    ProviderError,
    ProviderErrorKind,
    SearchFailure,
    SearchOutcome,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.protocols import FetchProvider, SearchProvider
from syvrio.backend.modules.search.service.base import (
    normalize_search_engines,
    normalize_search_providers,
)
from syvrio.backend.modules.search.service.fetch_router import FetchRouter, build_fetch_router

from .providers.catalog import provider_selection_guidance
from .providers.open_websearch import SEARCH_ENGINES, OpenWebSearchProvider
from .router import SearchRouter, build_search_router

__all__ = [
    "FetchProvider",
    "FetchQuery",
    "FetchResult",
    "FetchRouter",
    "OpenWebSearchProvider",
    "ProviderError",
    "ProviderErrorKind",
    "SEARCH_ENGINES",
    "SearchFailure",
    "SearchOutcome",
    "SearchProvider",
    "SearchQuery",
    "SearchResult",
    "SearchRouter",
    "build_fetch_router",
    "build_search_router",
    "normalize_search_engines",
    "normalize_search_providers",
    "provider_selection_guidance",
]
