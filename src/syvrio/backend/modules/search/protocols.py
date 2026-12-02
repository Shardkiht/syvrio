"""网页搜索与抓取契约：供应商需提供的能力。"""

from __future__ import annotations

from typing import Protocol

from syvrio.backend.modules.search.models import FetchQuery, FetchResult, SearchQuery, SearchResult

__all__ = [
    "FetchProvider",
    "SearchProvider",
]


class SearchProvider(Protocol):
    name: str
    capabilities: set[str]

    def search(self, query: SearchQuery) -> list[SearchResult]: ...


class FetchProvider(Protocol):
    name: str
    capabilities: set[str]

    def fetch(self, query: FetchQuery) -> FetchResult: ...
